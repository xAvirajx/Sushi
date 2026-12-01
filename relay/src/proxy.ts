import { signOriginHeaders } from "./auth";
import type { Env, Fetcher } from "./types";

const HEALTH_TIMEOUT_MS = 1500;
const PROXY_TIMEOUT_MS = 30_000;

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
  fetcher: Fetcher
): Promise<{ online: boolean; reason?: string }> {
  const origin = getNormalizedTailscaleOrigin(env);
  if (!origin) {
    return { online: false, reason: "TAILSCALE_ORIGIN unset" };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  try {
    const res = await fetcher(`${origin}/api/health`, {
      method: "GET",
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
    return { online: false, reason: err instanceof Error ? err.message : String(err) };
  } finally {
    clearTimeout(timer);
  }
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
      { error: "laptop_offline", detail: "TAILSCALE_ORIGIN is not configured." },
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

  const headers = new Headers();
  for (const key of ["Content-Type", "Cookie", "Accept", "Origin", "Upgrade", "Connection"]) {
    const val = request.headers.get(key);
    if (val) {
      headers.set(key, val);
    }
  }
  headers.set("X-Forwarded-Proto", "https");
  headers.set("X-Forwarded-Host", incomingUrl.host);
  for (const [k, v] of Object.entries(originHeaders)) {
    headers.set(k, v);
  }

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
        detail: err instanceof Error ? err.message : String(err),
      },
      { status: isTimeout ? 504 : 502 }
    );
  } finally {
    clearTimeout(timer);
  }
}
