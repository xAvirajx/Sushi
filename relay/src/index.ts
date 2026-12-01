import {
  ORIGIN_SIGNATURE_HEADER,
  ORIGIN_TIMESTAMP_HEADER,
  SESSION_COOKIE_NAME,
  buildLogoutCookie,
  buildSessionCookie,
  checkEdgeRateLimit,
  extractClientIp,
  getCookie,
  isHttpsRequest,
  recordEdgeAuthFailure,
  resetEdgeRateLimit,
  signSessionToken,
  verifyAppSecret,
  verifyOriginHeaders,
  verifySessionToken,
} from "./auth";
import { BannedModelError, sleepChatReply, transcribeSleepVoice } from "./llm";
import { probeLaptopHealth, proxyToLaptop } from "./proxy";
import { ackQueueItems, countPendingQueue, enqueueOfflineItem, listPendingQueue } from "./queue";
import type { Env, WorkerDeps } from "./types";

const MAX_VOICE_BYTES = 10 * 1024 * 1024;
const MAX_VOICE_MULTIPART_OVERHEAD = 65_536;
const encoder = new TextEncoder();

function sleepShellHtml(): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
  <title>Sushi — Laptop Sleeping</title>
</head>
<body style="background:#0b0f17;color:#eef2ff;font-family:system-ui,sans-serif;padding:2rem;">
  <h1>Sushi Relay</h1>
  <p id="relay-status">Laptop Sleeping (Queued)</p>
  <p>Authenticated edge chat (/api/chat) and voice (/api/voice) remain active while your laptop sleeps.</p>
</body>
</html>`;
}

async function requireSessionCookie(
  request: Request,
  env: Env,
  nowSeconds: number
): Promise<boolean> {
  const token = getCookie(request, SESSION_COOKIE_NAME);
  return verifySessionToken(token, env.SUSHI_APP_SECRET, nowSeconds);
}

async function handleAuthLogin(
  request: Request,
  env: Env,
  nowSeconds: number
): Promise<Response> {
  if (!env.SUSHI_APP_SECRET) {
    return Response.json(
      { detail: "SUSHI_APP_SECRET is not configured on the relay Worker." },
      { status: 503 }
    );
  }
  const ip = extractClientIp(request);
  const limitStatus = await checkEdgeRateLimit(env.SUSHI_DB, ip, nowSeconds);
  if (limitStatus.locked) {
    return Response.json(
      { detail: `Too many failed attempts. Retry in ${limitStatus.retryAfter}s.` },
      { status: 429, headers: { "Retry-After": String(limitStatus.retryAfter) } }
    );
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return Response.json({ detail: "Invalid JSON body." }, { status: 400 });
  }
  const candidate =
    typeof body === "object" && body !== null && typeof (body as { secret?: unknown }).secret === "string"
      ? (body as { secret: string }).secret
      : "";

  const valid = await verifyAppSecret(candidate, env.SUSHI_APP_SECRET);
  if (!valid) {
    const failed = await recordEdgeAuthFailure(env.SUSHI_DB, ip, nowSeconds);
    if (failed.locked) {
      return Response.json(
        { detail: `Too many failed attempts. Locked for ${failed.retryAfter}s.` },
        { status: 429, headers: { "Retry-After": String(failed.retryAfter) } }
      );
    }
    return Response.json({ detail: "Invalid secret." }, { status: 401 });
  }

  await resetEdgeRateLimit(env.SUSHI_DB, ip);
  const token = await signSessionToken(env.SUSHI_APP_SECRET, nowSeconds);
  const cookie = buildSessionCookie(token, isHttpsRequest(request));
  return Response.json(
    { authenticated: true },
    { status: 200, headers: { "Set-Cookie": cookie } }
  );
}

async function handleRelayQueue(
  request: Request,
  env: Env,
  url: URL,
  nowSeconds: number
): Promise<Response> {
  const pathAndQuery = `${url.pathname}${url.search}`;
  const auth = await verifyOriginHeaders(
    env.SUSHI_RELAY_SECRET,
    request.method,
    pathAndQuery,
    new Uint8Array(0),
    request.headers.get(ORIGIN_TIMESTAMP_HEADER),
    request.headers.get(ORIGIN_SIGNATURE_HEADER),
    nowSeconds
  );
  if (!auth.ok) {
    return Response.json({ detail: auth.reason }, { status: 401 });
  }
  const rawLimit = Number(url.searchParams.get("limit") ?? "50");
  const limit = Number.isFinite(rawLimit) ? rawLimit : 50;
  const items = await listPendingQueue(env.SUSHI_DB, nowSeconds, limit);
  return Response.json({ items });
}

async function handleRelayAck(
  request: Request,
  env: Env,
  url: URL,
  nowSeconds: number
): Promise<Response> {
  const bodyBytes = new Uint8Array(await request.arrayBuffer());
  const pathAndQuery = `${url.pathname}${url.search}`;
  const auth = await verifyOriginHeaders(
    env.SUSHI_RELAY_SECRET,
    request.method,
    pathAndQuery,
    bodyBytes,
    request.headers.get(ORIGIN_TIMESTAMP_HEADER),
    request.headers.get(ORIGIN_SIGNATURE_HEADER),
    nowSeconds
  );
  if (!auth.ok) {
    return Response.json({ detail: auth.reason }, { status: 401 });
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(bodyBytes));
  } catch {
    return Response.json({ detail: "Invalid JSON body." }, { status: 400 });
  }
  const rawIds =
    typeof parsed === "object" && parsed !== null ? (parsed as { ids?: unknown }).ids : undefined;
  if (!Array.isArray(rawIds)) {
    return Response.json({ detail: "Field 'ids' must be an array of integers." }, { status: 400 });
  }
  const ids = rawIds.filter((v): v is number => typeof v === "number" && Number.isInteger(v));
  const acked = await ackQueueItems(env.SUSHI_DB, ids);
  return Response.json({ acked });
}

async function handleChat(
  request: Request,
  env: Env,
  deps: Required<WorkerDeps>
): Promise<Response> {
  const nowSeconds = deps.nowSeconds();
  if (!(await requireSessionCookie(request, env, nowSeconds))) {
    return Response.json({ detail: "Authentication required." }, { status: 401 });
  }

  const bodyBytes = new Uint8Array(await request.arrayBuffer());
  let payload: unknown;
  try {
    payload = JSON.parse(new TextDecoder().decode(bodyBytes));
  } catch {
    return Response.json({ detail: "Invalid JSON body." }, { status: 400 });
  }
  if (typeof payload !== "object" || payload === null) {
    return Response.json({ detail: "Invalid chat payload." }, { status: 400 });
  }

  const obj = payload as Record<string, unknown>;
  const text = typeof obj.text === "string" ? obj.text.trim() : "";
  if (!text) {
    return Response.json({ detail: "Message text cannot be empty." }, { status: 400 });
  }
  const sessionId =
    typeof obj.session_id === "string" && obj.session_id.trim() ? obj.session_id.trim() : "default";
  const profile = typeof obj.profile === "string" && obj.profile.trim() ? obj.profile.trim() : "fast";
  const idempotencyKey =
    typeof obj.idempotency_key === "string" && obj.idempotency_key.trim()
      ? obj.idempotency_key.trim()
      : crypto.randomUUID();

  const probe = await probeLaptopHealth(env, deps.fetcher);
  if (probe.online) {
    return proxyToLaptop({
      request,
      env,
      fetcher: deps.fetcher,
      bodyBytes,
      nowSeconds,
    });
  }

  // Laptop asleep: queue task in D1 and reply via edge free LLM SSE
  const queued = await enqueueOfflineItem(env.SUSHI_DB, {
    idempotencyKey,
    sessionId,
    kind: "chat",
    payload: { text, profile },
    nowSeconds,
  });
  if (queued.status === "queue_full") {
    return Response.json({ error: "queue_full" }, { status: 429 });
  }

  const messageId = crypto.randomUUID();
  let sse = "";
  try {
    const reply = await sleepChatReply({ env, text, profile, fetcher: deps.fetcher });
    sse += `event: chunk\ndata: ${JSON.stringify({
      message_id: messageId,
      delta: reply.text,
      provider: reply.provider,
    })}\n\n`;
    sse += `event: queued\ndata: ${JSON.stringify({
      queue_id: queued.item.id,
      idempotency_key: queued.item.idempotency_key,
      laptop_online: false,
      status: queued.status,
    })}\n\n`;
    sse += `event: done\ndata: ${JSON.stringify({
      message_id: messageId,
      full_text: reply.text,
      provider: reply.provider,
      queued: true,
      laptop_online: false,
    })}\n\n`;
  } catch (err) {
    const status = err instanceof BannedModelError ? 400 : 502;
    if (err instanceof BannedModelError) {
      return Response.json({ detail: err.message }, { status });
    }
    sse += `event: queued\ndata: ${JSON.stringify({
      queue_id: queued.item.id,
      idempotency_key: queued.item.idempotency_key,
      laptop_online: false,
      status: queued.status,
    })}\n\n`;
    sse += `event: error\ndata: ${JSON.stringify({
      code: "sleep_llm_error",
      message: err instanceof Error ? err.message : String(err),
      queued: true,
    })}\n\n`;
  }

  return new Response(encoder.encode(sse), {
    status: 200,
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache",
    },
  });
}

async function handleVoice(
  request: Request,
  env: Env,
  deps: Required<WorkerDeps>
): Promise<Response> {
  const nowSeconds = deps.nowSeconds();
  if (!(await requireSessionCookie(request, env, nowSeconds))) {
    return Response.json({ detail: "Authentication required." }, { status: 401 });
  }

  const rawCl = request.headers.get("Content-Length");
  if (rawCl !== null) {
    const parsedCl = Number(rawCl);
    if (!Number.isFinite(parsedCl) || parsedCl < 0) {
      return Response.json({ detail: "Invalid Content-Length header." }, { status: 400 });
    }
    if (parsedCl > MAX_VOICE_BYTES + MAX_VOICE_MULTIPART_OVERHEAD) {
      return Response.json({ detail: "Audio upload exceeds 10 MB limit." }, { status: 413 });
    }
  }

  const probe = await probeLaptopHealth(env, deps.fetcher);
  if (probe.online) {
    const bodyBytes = new Uint8Array(await request.arrayBuffer());
    if (bodyBytes.byteLength > MAX_VOICE_BYTES + MAX_VOICE_MULTIPART_OVERHEAD) {
      return Response.json({ detail: "Audio upload exceeds 10 MB limit." }, { status: 413 });
    }
    return proxyToLaptop({
      request,
      env,
      fetcher: deps.fetcher,
      bodyBytes,
      nowSeconds,
    });
  }

  const form = await request.formData();
  const uploaded = form.get("file");
  if (!(uploaded instanceof File)) {
    return Response.json({ detail: "Missing audio file part." }, { status: 400 });
  }
  if (uploaded.size === 0) {
    return Response.json({ detail: "Empty audio upload." }, { status: 400 });
  }
  if (uploaded.size > MAX_VOICE_BYTES) {
    return Response.json({ detail: "Audio upload exceeds 10 MB limit." }, { status: 413 });
  }

  let transcript: { text: string };
  try {
    transcript = await transcribeSleepVoice({ env, file: uploaded, fetcher: deps.fetcher });
  } catch (err) {
    return Response.json(
      { detail: err instanceof Error ? err.message : String(err) },
      { status: 502 }
    );
  }

  const sessionId =
    typeof form.get("session_id") === "string" && String(form.get("session_id")).trim()
      ? String(form.get("session_id")).trim()
      : "default";
  const idempotencyKey =
    typeof form.get("idempotency_key") === "string" && String(form.get("idempotency_key")).trim()
      ? String(form.get("idempotency_key")).trim()
      : crypto.randomUUID();

  // Never store raw audio bytes in D1; store only the transcribed text
  const queued = await enqueueOfflineItem(env.SUSHI_DB, {
    idempotencyKey,
    sessionId,
    kind: "voice_transcript",
    payload: { text: transcript.text },
    nowSeconds,
  });
  if (queued.status === "queue_full") {
    return Response.json({ error: "queue_full" }, { status: 429 });
  }

  return Response.json({
    text: transcript.text,
    queued: true,
    laptop_online: false,
  });
}

async function handleWebSocket(
  request: Request,
  env: Env,
  url: URL,
  deps: Required<WorkerDeps>
): Promise<Response> {
  const nowSeconds = deps.nowSeconds();
  if (url.searchParams.has("secret") || url.searchParams.has("token")) {
    return Response.json({ detail: "Query-string secrets forbidden." }, { status: 401 });
  }
  if (!(await requireSessionCookie(request, env, nowSeconds))) {
    return Response.json({ detail: "Authentication required." }, { status: 401 });
  }

  const probe = await probeLaptopHealth(env, deps.fetcher);
  if (probe.online) {
    return proxyToLaptop({
      request,
      env,
      fetcher: deps.fetcher,
      bodyBytes: new Uint8Array(0),
      nowSeconds,
    });
  }

  if (typeof WebSocketPair !== "undefined") {
    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();
    server.send(
      JSON.stringify({
        type: "relay_status",
        laptop_online: false,
        message: "Laptop Sleeping (Queued)",
      })
    );
    server.close(4000, "Laptop Sleeping (Queued)");
    return new Response(null, { status: 101, webSocket: client });
  }

  return Response.json(
    {
      type: "relay_status",
      laptop_online: false,
      message: "Laptop Sleeping (Queued)",
    },
    { status: 503 }
  );
}

export async function handleRequest(
  request: Request,
  env: Env,
  overrides: WorkerDeps = {}
): Promise<Response> {
  const deps: Required<WorkerDeps> = {
    fetcher: overrides.fetcher ?? fetch,
    nowSeconds: overrides.nowSeconds ?? (() => Math.floor(Date.now() / 1000)),
  };
  const nowSeconds = deps.nowSeconds();
  const url = new URL(request.url);
  const path = url.pathname;

  if (request.method === "GET" && path === "/api/health") {
    const [probe, queuedCount] = await Promise.all([
      probeLaptopHealth(env, deps.fetcher),
      countPendingQueue(env.SUSHI_DB, nowSeconds),
    ]);
    return Response.json({
      status: "ok",
      relay: true,
      laptop_online: probe.online,
      queued_count: queuedCount,
    });
  }

  if (request.method === "POST" && path === "/api/auth/login") {
    return handleAuthLogin(request, env, nowSeconds);
  }

  if (request.method === "POST" && path === "/api/auth/logout") {
    return Response.json(
      { authenticated: false },
      { status: 200, headers: { "Set-Cookie": buildLogoutCookie(isHttpsRequest(request)) } }
    );
  }

  if (request.method === "GET" && path === "/api/auth/me") {
    const ok = await requireSessionCookie(request, env, nowSeconds);
    return ok
      ? Response.json({ authenticated: true })
      : Response.json({ detail: "Authentication required." }, { status: 401 });
  }

  if (request.method === "GET" && path === "/api/relay/queue") {
    return handleRelayQueue(request, env, url, nowSeconds);
  }

  if (request.method === "POST" && path === "/api/relay/ack") {
    return handleRelayAck(request, env, url, nowSeconds);
  }

  if (path === "/ws") {
    return handleWebSocket(request, env, url, deps);
  }

  if (request.method === "POST" && path === "/api/chat") {
    return handleChat(request, env, deps);
  }

  if (request.method === "POST" && path === "/api/voice") {
    return handleVoice(request, env, deps);
  }

  // Remaining routes (static PWA shell, approvals) proxy to laptop when online
  const probe = await probeLaptopHealth(env, deps.fetcher);
  if (probe.online) {
    const bodyBytes =
      request.method === "GET" || request.method === "HEAD"
        ? new Uint8Array(0)
        : new Uint8Array(await request.arrayBuffer());
    return proxyToLaptop({
      request,
      env,
      fetcher: deps.fetcher,
      bodyBytes,
      nowSeconds,
    });
  }

  if (request.method === "GET" && (path === "/" || path === "/index.html")) {
    return new Response(sleepShellHtml(), {
      status: 200,
      headers: { "Content-Type": "text/html; charset=utf-8" },
    });
  }

  return Response.json(
    {
      error: "laptop_sleeping",
      laptop_online: false,
      message: "Laptop Sleeping (Queued)",
    },
    { status: 503 }
  );
}

const worker = {
  handle: handleRequest,
  async fetch(request: Request, env: Env): Promise<Response> {
    return handleRequest(request, env);
  },
};

export default worker;
export type { WorkerDeps };
