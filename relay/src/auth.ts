export const SESSION_COOKIE_NAME = "sushi_session";
export const SESSION_TTL_SECONDS = 7 * 24 * 60 * 60; // 7 days
export const MAX_AUTH_FAILURES = 5;
export const LOCKOUT_SECONDS = 5 * 60; // 5 minutes
export const ORIGIN_TIMESTAMP_HEADER = "X-Sushi-Origin-Timestamp";
export const ORIGIN_SIGNATURE_HEADER = "X-Sushi-Origin-Signature";
export const MAX_ORIGIN_SKEW_SECONDS = 60;

const encoder = new TextEncoder();

function toHex(bytes: Uint8Array): string {
  let out = "";
  for (const b of bytes) {
    out += b.toString(16).padStart(2, "0");
  }
  return out;
}

function toBase64UrlNoPad(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) {
    bin += String.fromCharCode(b);
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

async function sha256Bytes(data: Uint8Array): Promise<Uint8Array> {
  const buf = new Uint8Array(data).buffer;
  const digest = await crypto.subtle.digest("SHA-256", buf);
  return new Uint8Array(digest);
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  return toHex(await sha256Bytes(data));
}

/**
 * Constant-time string comparison via SHA-256 digest XOR + length check.
 */
export async function constantTimeEqual(a: string, b: string): Promise<boolean> {
  const aHash = await sha256Bytes(encoder.encode(a));
  const bHash = await sha256Bytes(encoder.encode(b));
  let diff = a.length ^ b.length;
  for (let i = 0; i < aHash.length; i++) {
    diff |= (aHash[i] ?? 0) ^ (bHash[i] ?? 0);
  }
  return diff === 0;
}

export async function verifyAppSecret(
  candidate: string,
  configuredSecret: string | undefined
): Promise<boolean> {
  if (!configuredSecret || !candidate) {
    return false;
  }
  return constantTimeEqual(candidate, configuredSecret);
}

async function importSessionHmacKey(secret: string): Promise<CryptoKey> {
  const keyMaterial = await sha256Bytes(encoder.encode(`sushi-session-v1:${secret}`));
  return crypto.subtle.importKey(
    "raw",
    new Uint8Array(keyMaterial).buffer,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
}

export async function signSessionToken(
  secret: string,
  nowSeconds: number = Math.floor(Date.now() / 1000),
  ttlSeconds: number = SESSION_TTL_SECONDS
): Promise<string> {
  if (!secret) {
    throw new Error("Cannot sign session token with empty SUSHI_APP_SECRET.");
  }
  const issued = Math.floor(nowSeconds);
  const expires = issued + ttlSeconds;
  const payload = `${issued}.${expires}`;
  const key = await importSessionHmacKey(secret);
  const sig = await crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  return `${payload}.${toBase64UrlNoPad(new Uint8Array(sig))}`;
}

export async function verifySessionToken(
  token: string | null | undefined,
  secret: string | undefined,
  nowSeconds: number = Math.floor(Date.now() / 1000)
): Promise<boolean> {
  if (!token || !secret) {
    return false;
  }
  const parts = token.split(".");
  if (parts.length !== 3) {
    return false;
  }
  const issuedStr = parts[0] ?? "";
  const expiresStr = parts[1] ?? "";
  const providedSig = parts[2] ?? "";
  if (!/^\d+$/.test(issuedStr) || !/^\d+$/.test(expiresStr) || !providedSig) {
    return false;
  }
  const expires = Number(expiresStr);
  if (!Number.isFinite(expires) || nowSeconds >= expires) {
    return false;
  }
  const payload = `${issuedStr}.${expiresStr}`;
  const key = await importSessionHmacKey(secret);
  const expectedDigest = await crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  const expectedSig = toBase64UrlNoPad(new Uint8Array(expectedDigest));
  return constantTimeEqual(providedSig, expectedSig);
}

export function getCookie(request: Request, name: string): string | null {
  const raw = request.headers.get("Cookie");
  if (!raw) {
    return null;
  }
  for (const part of raw.split(";")) {
    const trimmed = part.trim();
    const eqIdx = trimmed.indexOf("=");
    if (eqIdx <= 0) {
      continue;
    }
    const key = trimmed.slice(0, eqIdx).trim();
    if (key === name) {
      return trimmed.slice(eqIdx + 1).trim();
    }
  }
  return null;
}

export function isHttpsRequest(request: Request): boolean {
  const url = new URL(request.url);
  if (url.protocol === "https:") {
    return true;
  }
  const fwd = (request.headers.get("X-Forwarded-Proto") ?? "").split(",")[0]?.trim().toLowerCase();
  return fwd === "https";
}

export function buildSessionCookie(token: string, isHttps: boolean): string {
  const parts = [
    `${SESSION_COOKIE_NAME}=${token}`,
    `Max-Age=${SESSION_TTL_SECONDS}`,
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
  ];
  if (isHttps) {
    parts.push("Secure");
  }
  return parts.join("; ");
}

export function buildLogoutCookie(isHttps: boolean): string {
  const parts = [
    `${SESSION_COOKIE_NAME}=`,
    "Max-Age=0",
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
  ];
  if (isHttps) {
    parts.push("Secure");
  }
  return parts.join("; ");
}

export function extractClientIp(request: Request): string {
  const cfIp = request.headers.get("CF-Connecting-IP")?.trim();
  if (cfIp) {
    return cfIp.slice(0, 64);
  }
  return "0.0.0.0";
}

export interface RateLimitStatus {
  locked: boolean;
  retryAfter: number;
}

interface RateLimitRow {
  failures: number;
  locked_until: number;
  updated_at?: number;
}

export async function pruneExpiredRateLimits(db: D1Database, nowSeconds: number): Promise<void> {
  const staleThreshold = nowSeconds - LOCKOUT_SECONDS;
  await db
    .prepare(
      `DELETE FROM edge_rate_limits
       WHERE (locked_until > 0 AND locked_until <= ?)
          OR (locked_until = 0 AND updated_at <= ?)`
    )
    .bind(nowSeconds, staleThreshold)
    .run();
}

export async function checkEdgeRateLimit(
  db: D1Database,
  ip: string,
  nowSeconds: number
): Promise<RateLimitStatus> {
  const row = await db
    .prepare("SELECT failures, locked_until, updated_at FROM edge_rate_limits WHERE ip = ?")
    .bind(ip)
    .first<RateLimitRow>();
  if (!row) {
    return { locked: false, retryAfter: 0 };
  }
  if (row.locked_until > nowSeconds) {
    return { locked: true, retryAfter: Math.max(1, Math.ceil(row.locked_until - nowSeconds)) };
  }
  const stale =
    row.locked_until > 0 ||
    (typeof row.updated_at === "number" && nowSeconds - row.updated_at >= LOCKOUT_SECONDS);
  if (stale) {
    await db.prepare("DELETE FROM edge_rate_limits WHERE ip = ?").bind(ip).run();
  }
  return { locked: false, retryAfter: 0 };
}

export async function recordEdgeAuthFailure(
  db: D1Database,
  ip: string,
  nowSeconds: number
): Promise<RateLimitStatus> {
  await pruneExpiredRateLimits(db, nowSeconds);
  const row = await db
    .prepare(
      `INSERT INTO edge_rate_limits (ip, failures, locked_until, updated_at)
       VALUES (?, 1, 0, ?)
       ON CONFLICT(ip) DO UPDATE SET
         failures = CASE
           WHEN edge_rate_limits.locked_until > excluded.updated_at THEN edge_rate_limits.failures + 1
           WHEN edge_rate_limits.locked_until > 0 THEN 1
           WHEN (excluded.updated_at - edge_rate_limits.updated_at) >= ? THEN 1
           ELSE edge_rate_limits.failures + 1
         END,
         locked_until = CASE
           WHEN edge_rate_limits.locked_until > excluded.updated_at THEN edge_rate_limits.locked_until
           WHEN edge_rate_limits.locked_until = 0
             AND (excluded.updated_at - edge_rate_limits.updated_at) < ?
             AND (edge_rate_limits.failures + 1) >= ?
             THEN excluded.updated_at + ?
           ELSE 0
         END,
         updated_at = excluded.updated_at
       RETURNING failures, locked_until`
    )
    .bind(
      ip,
      nowSeconds,
      LOCKOUT_SECONDS,
      LOCKOUT_SECONDS,
      MAX_AUTH_FAILURES,
      LOCKOUT_SECONDS
    )
    .first<RateLimitRow>();

  const lockedUntil = row?.locked_until ?? 0;
  if (lockedUntil > nowSeconds) {
    return { locked: true, retryAfter: Math.max(1, Math.ceil(lockedUntil - nowSeconds)) };
  }
  return { locked: false, retryAfter: 0 };
}

export async function resetEdgeRateLimit(db: D1Database, ip: string): Promise<void> {
  await db.prepare("DELETE FROM edge_rate_limits WHERE ip = ?").bind(ip).run();
}

export async function signOriginHeaders(
  relaySecret: string,
  method: string,
  pathAndQuery: string,
  body: Uint8Array,
  nowSeconds: number = Math.floor(Date.now() / 1000)
): Promise<Record<string, string>> {
  if (!relaySecret) {
    throw new Error("Cannot sign origin headers with empty SUSHI_RELAY_SECRET.");
  }
  const ts = Math.floor(nowSeconds);
  const bodyHash = await sha256Hex(body);
  const canonical = `${ts}.${method.toUpperCase()}.${pathAndQuery}.${bodyHash}`;
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(relaySecret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, encoder.encode(canonical));
  return {
    [ORIGIN_TIMESTAMP_HEADER]: String(ts),
    [ORIGIN_SIGNATURE_HEADER]: toHex(new Uint8Array(sig)),
  };
}

export async function verifyOriginHeaders(
  relaySecret: string | undefined,
  method: string,
  pathAndQuery: string,
  body: Uint8Array,
  timestampRaw: string | null,
  signatureRaw: string | null,
  nowSeconds: number = Math.floor(Date.now() / 1000)
): Promise<{ ok: boolean; reason: string }> {
  if (!relaySecret) {
    return { ok: false, reason: "SUSHI_RELAY_SECRET not configured." };
  }
  if (!timestampRaw || !signatureRaw) {
    return { ok: false, reason: "Missing origin authentication headers." };
  }
  const trimmedTs = timestampRaw.trim();
  if (!/^-?\d+$/.test(trimmedTs)) {
    return { ok: false, reason: "Invalid origin timestamp." };
  }
  const ts = Number(trimmedTs);
  if (Math.abs(Math.floor(nowSeconds) - ts) > MAX_ORIGIN_SKEW_SECONDS) {
    return { ok: false, reason: "Origin timestamp outside ±60s replay window." };
  }
  const expected = await signOriginHeaders(relaySecret, method, pathAndQuery, body, ts);
  const expectedSig = expected[ORIGIN_SIGNATURE_HEADER] ?? "";
  const valid = await constantTimeEqual(signatureRaw.trim().toLowerCase(), expectedSig);
  if (!valid) {
    return { ok: false, reason: "Invalid origin signature." };
  }
  return { ok: true, reason: "ok" };
}
