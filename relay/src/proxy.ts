import { signOriginHeaders } from "./auth";
import type { Env, Fetcher } from "./types";

const HEALTH_TIMEOUT_MS = 1500;
const PROXY_TIMEOUT_MS = 30_000;
const FORWARDED_HTTP_HEADERS = ["Content-Type", "Cookie", "Accept", "Origin"] as const;
const FORWARDED_WS_HEADERS = [
  "Cookie",
  "Origin",
  "Upgrade",
  "Connection",
  "Sec-WebSocket-Key",
  "Sec-WebSocket-Version",
  "Sec-WebSocket-Protocol",
  "Sec-WebSocket-Extensions",
] as const;

export function getNormalizedTailscaleOrigin(env: Env): string | null {
  const raw = env.TAILSCALE_ORIGIN?.trim().replace(/\/+$/g, "") ?? "";
  if (!raw || raw.includes("replace-with-your-node")) {
    return null;
  }
  try {
    const parsed = new URL(raw);
    const isLoopback =
      parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" || parsed.hostname === "::1";
    if (parsed.protocol !== "https:" && !(parsed.protocol === "http:" && isLoopback)) {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

export async function probeLaptopHealth(
  env: Env,
  fetcher: Fetcher,
  nowSeconds: number = Math.floor(Date.now() / 1000)
): Promise<{ online: boolean; reason?: string }> {
  const origin = getNormalizedTailscaleOrigin(env);
  if (!origin) {
    return { online: false, reason: "TAILSCALE_ORIGIN unset" };
  }
  if (!env.SUSHI_RELAY_SECRET) {
    return { online: false, reason: "SUSHI_RELAY_SECRET unset" };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const originHeaders = await signOriginHeaders(
      env.SUSHI_RELAY_SECRET,
      "GET",
      "/api/health",
      new Uint8Array(0),
      nowSeconds
    );
    const res = await fetcher(`${origin}/api/health`, {
      method: "GET",
      headers: originHeaders,
      signal: controller.signal,
    });
    if (!res.ok) {
      return { online: false, reason: `HTTP ${res.status}` };
    }
    const payload: unknown = await res.json();
    if (typeof payload === "object" && payload !== null && (payload as { status?: unknown }).status === "ok") {
      return { online: true };
    }
    return { online: false, reason: "Unexpected health payload" };
  } catch (err) {
    const isTimeout = err instanceof Error && err.name === "AbortError";
    return { online: false, reason: isTimeout ? "timeout" : "unreachable" };
  } finally {
    clearTimeout(timer);
  }
}

function buildUpstreamHeaders(
  request: Request,
  allowList: readonly string[],
  incomingHost: string,
  originHeaders: Record<string, string>
): Headers {
  const headers = new Headers();
  for (const key of allowList) {
    const val = request.headers.get(key);
    if (val) {
      headers.set(key, val);
    }
  }
  headers.set("X-Forwarded-Proto", "https");
  headers.set("X-Forwarded-Host", incomingHost);
  for (const [k, v] of Object.entries(originHeaders)) {
    headers.set(k, v);
  }
  return headers;
}

export async function proxyToLaptop(params: {
  request: Request;
  env: Env;
  fetcher: Fetcher;
  bodyBytes: Uint8Array;
  nowSeconds: number;
}): Promise<Response> {
  const { request, env, fetcher, bodyBytes, nowSeconds } = params;
  const origin = getNormalizedTailscaleOrigin(env);
  if (!origin) {
    return Response.json(
      { error: "laptop_offline", detail: "Laptop origin is not configured." },
      { status: 502 }
    );
  }
  if (!env.SUSHI_RELAY_SECRET) {
    return Response.json(
      { error: "relay_misconfigured", detail: "SUSHI_RELAY_SECRET is not configured." },
      { status: 500 }
    );
  }

  const incomingUrl = new URL(request.url);
  const pathAndQuery = `${incomingUrl.pathname}${incomingUrl.search}`;
  const targetUrl = `${origin}${pathAndQuery}`;

  const originHeaders = await signOriginHeaders(
    env.SUSHI_RELAY_SECRET,
    request.method,
    pathAndQuery,
    bodyBytes,
    nowSeconds
  );
  const headers = buildUpstreamHeaders(
    request,
    FORWARDED_HTTP_HEADERS,
    incomingUrl.host,
    originHeaders
  );

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PROXY_TIMEOUT_MS);
  try {
    const hasBody = request.method !== "GET" && request.method !== "HEAD";
    const init: RequestInit = {
      method: request.method,
      headers,
      signal: controller.signal,
    };
    if (hasBody) {
      init.body = new Uint8Array(bodyBytes).buffer;
    }
    return await fetcher(targetUrl, init);
  } catch (err) {
    const isTimeout = err instanceof Error && err.name === "AbortError";
    return Response.json(
      {
        error: isTimeout ? "upstream_timeout" : "upstream_unreachable",
        detail: isTimeout ? "Laptop origin timed out." : "Laptop origin unreachable.",
      },
      { status: isTimeout ? 504 : 502 }
    );
  } finally {
    clearTimeout(timer);
  }
}

export async function proxyWebSocketToLaptop(params: {
  request: Request;
  env: Env;
  fetcher: Fetcher;
  nowSeconds: number;
}): Promise<Response> {
  const { request, env, fetcher, nowSeconds } = params;
  const origin = getNormalizedTailscaleOrigin(env);
  if (!origin) {
    return Response.json(
      { error: "laptop_offline", detail: "Laptop origin is not configured." },
      { status: 502 }
    );
  }
  if (!env.SUSHI_RELAY_SECRET) {
    return Response.json(
      { error: "relay_misconfigured", detail: "SUSHI_RELAY_SECRET is not configured." },
      { status: 500 }
    );
  }

  const incomingUrl = new URL(request.url);
  const pathAndQuery = `${incomingUrl.pathname}${incomingUrl.search}`;
  const targetUrl = `${origin}${pathAndQuery}`;

  const originHeaders = await signOriginHeaders(
    env.SUSHI_RELAY_SECRET,
    "GET",
    pathAndQuery,
    new Uint8Array(0),
    nowSeconds
  );
  const headers = buildUpstreamHeaders(
    request,
    FORWARDED_WS_HEADERS,
    incomingUrl.host,
    originHeaders
  );

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PROXY_TIMEOUT_MS);
  let upstreamRes: Response;
  try {
    upstreamRes = await fetcher(targetUrl, {
      method: "GET",
      headers,
      signal: controller.signal,
    });
  } catch (err) {
    const isTimeout = err instanceof Error && err.name === "AbortError";
    return Response.json(
      {
        error: isTimeout ? "upstream_timeout" : "upstream_unreachable",
        detail: isTimeout ? "Laptop WebSocket timed out." : "Laptop WebSocket unreachable.",
      },
      { status: isTimeout ? 504 : 502 }
    );
  } finally {
    clearTimeout(timer);
  }

  const upstreamWs = (upstreamRes as Response & { webSocket?: WebSocket }).webSocket;
  if (upstreamWs && typeof WebSocketPair !== "undefined") {
    upstreamWs.accept();
    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();

    server.addEventListener("message", (evt) => {
      try {
        upstreamWs.send(evt.data);
      } catch {
        server.close(1011, "Upstream send failed");
      }
    });
    upstreamWs.addEventListener("message", (evt) => {
      try {
        server.send(evt.data);
      } catch {
        upstreamWs.close(1011, "Client send failed");
      }
    });
    server.addEventListener("close", (evt) => {
      try {
        upstreamWs.close(evt.code, evt.reason);
      } catch {
        // Already closed
      }
    });
    upstreamWs.addEventListener("close", (evt) => {
      try {
        server.close(evt.code, evt.reason);
      } catch {
        // Already closed
      }
    });
    server.addEventListener("error", () => {
      try {
        upstreamWs.close(1011, "Client socket error");
      } catch {
        // Already closed
      }
    });
    upstreamWs.addEventListener("error", () => {
      try {
        server.close(1011, "Upstream socket error");
      } catch {
        // Already closed
      }
    });

    return new Response(null, { status: 101, webSocket: client });
  }

  if (typeof WebSocketPair !== "undefined") {
    return Response.json(
      { error: "ws_upgrade_failed", detail: "Upstream did not upgrade to WebSocket." },
      { status: upstreamRes.status === 401 || upstreamRes.status === 403 ? upstreamRes.status : 502 }
    );
  }
  return upstreamRes;
}
