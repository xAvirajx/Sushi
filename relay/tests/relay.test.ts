import { beforeEach, describe, expect, it, vi } from "vitest";
import worker, { type WorkerDeps } from "../src/index";
import {
  ORIGIN_SIGNATURE_HEADER,
  ORIGIN_TIMESTAMP_HEADER,
  signOriginHeaders,
  signSessionToken,
  verifySessionToken,
} from "../src/auth";
import { BannedModelError, validateModelAllowed } from "../src/llm";
import type { Env } from "../src/types";

interface QueueRow {
  id: number;
  idempotency_key: string;
  session_id: string;
  kind: "chat" | "voice_transcript" | "approval_decision" | "action";
  payload_json: string;
  status: "pending" | "acked";
  created_at: number;
  expires_at: number;
}

interface RateLimitRow {
  ip: string;
  failures: number;
  locked_until: number;
  updated_at: number;
}

/**
 * Stateful in-memory D1 mock faithfully executing Sushi relay SQL statements.
 */
class MockD1Database {
  public queue: QueueRow[] = [];
  public rateLimits = new Map<string, RateLimitRow>();
  private nextId = 1;

  prepare(query: string): D1PreparedStatement {
    return new MockD1PreparedStatement(this, query, []);
  }

  async batch<T = unknown>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]> {
    const results: D1Result<T>[] = [];
    for (const stmt of statements) {
      results.push(await stmt.run());
    }
    return results;
  }

  async exec(): Promise<D1ExecResult> {
    return { count: 0, duration: 0 };
  }

  withSession(): D1DatabaseSession {
    throw new Error("D1DatabaseSession not implemented in mock");
  }

  async dump(): Promise<ArrayBuffer> {
    return new ArrayBuffer(0);
  }

  _execute(sql: string, bindings: unknown[]): { results: Record<string, unknown>[]; changes: number } {
    if (bindings.length > 100) {
      throw new Error(`D1_ERROR: too many SQL variables (${bindings.length} > 100)`);
    }
    const norm = sql.replace(/\s+/g, " ").trim();

    if (
      norm.startsWith(
        "SELECT failures, locked_until, updated_at FROM edge_rate_limits WHERE ip = ?"
      )
    ) {
      const ip = String(bindings[0] ?? "");
      const row = this.rateLimits.get(ip);
      return { results: row ? [{ ...row }] : [], changes: 0 };
    }

    if (norm.startsWith("DELETE FROM edge_rate_limits WHERE (locked_until > 0")) {
      const now = Number(bindings[0] ?? 0);
      const staleThreshold = Number(bindings[1] ?? 0);
      let removed = 0;
      for (const [k, row] of this.rateLimits.entries()) {
        if (
          (row.locked_until > 0 && row.locked_until <= now) ||
          (row.locked_until === 0 && row.updated_at <= staleThreshold)
        ) {
          this.rateLimits.delete(k);
          removed++;
        }
      }
      return { results: [], changes: removed };
    }

    if (norm.startsWith("INSERT INTO edge_rate_limits")) {
      const ip = String(bindings[0] ?? "");
      const nowSeconds = Number(bindings[1] ?? 0);
      const lockoutWindow = Number(bindings[2] ?? 300);
      const maxFailures = Number(bindings[4] ?? 5);
      const lockoutDuration = Number(bindings[5] ?? 300);
      const existing = this.rateLimits.get(ip);
      let nextRow: RateLimitRow;
      if (!existing) {
        nextRow = { ip, failures: 1, locked_until: 0, updated_at: nowSeconds };
      } else if (existing.locked_until > nowSeconds) {
        nextRow = {
          ip,
          failures: existing.failures + 1,
          locked_until: existing.locked_until,
          updated_at: nowSeconds,
        };
      } else if (
        existing.locked_until > 0 ||
        nowSeconds - existing.updated_at >= lockoutWindow
      ) {
        nextRow = { ip, failures: 1, locked_until: 0, updated_at: nowSeconds };
      } else {
        const nextFailures = existing.failures + 1;
        nextRow = {
          ip,
          failures: nextFailures,
          locked_until: nextFailures >= maxFailures ? nowSeconds + lockoutDuration : 0,
          updated_at: nowSeconds,
        };
      }
      this.rateLimits.set(ip, nextRow);
      return {
        results: [{ failures: nextRow.failures, locked_until: nextRow.locked_until }],
        changes: 1,
      };
    }

    if (norm.startsWith("DELETE FROM edge_rate_limits WHERE ip = ?")) {
      const ip = String(bindings[0] ?? "");
      const existed = this.rateLimits.delete(ip);
      return { results: [], changes: existed ? 1 : 0 };
    }

    if (norm.startsWith("DELETE FROM offline_queue WHERE expires_at <= ?")) {
      const now = Number(bindings[0] ?? 0);
      const before = this.queue.length;
      this.queue = this.queue.filter((r) => r.expires_at > now);
      return { results: [], changes: before - this.queue.length };
    }

    if (
      norm.startsWith(
        "SELECT id, idempotency_key, session_id, kind, payload_json, status, created_at, expires_at FROM offline_queue WHERE idempotency_key = ?"
      )
    ) {
      const key = String(bindings[0] ?? "");
      const row = this.queue.find((r) => r.idempotency_key === key);
      return { results: row ? [{ ...row }] : [], changes: 0 };
    }

    if (
      norm.startsWith(
        "SELECT COUNT(*) AS cnt FROM offline_queue WHERE status = 'pending' AND expires_at > ?"
      )
    ) {
      const now = Number(bindings[0] ?? 0);
      const cnt = this.queue.filter((r) => r.status === "pending" && r.expires_at > now).length;
      return { results: [{ cnt }], changes: 0 };
    }

    if (norm.startsWith("INSERT INTO offline_queue")) {
      const idempotencyKey = String(bindings[0] ?? "");
      if (this.queue.some((r) => r.idempotency_key === idempotencyKey)) {
        throw new Error("UNIQUE constraint failed: offline_queue.idempotency_key");
      }
      const row: QueueRow = {
        id: this.nextId++,
        idempotency_key: idempotencyKey,
        session_id: String(bindings[1] ?? "default"),
        kind: String(bindings[2] ?? "chat") as QueueRow["kind"],
        payload_json: String(bindings[3] ?? "{}"),
        status: "pending",
        created_at: Number(bindings[4] ?? 0),
        expires_at: Number(bindings[5] ?? 0),
      };
      this.queue.push(row);
      return { results: [{ ...row }], changes: 1 };
    }

    if (
      norm.startsWith(
        "SELECT id, idempotency_key, session_id, kind, payload_json, created_at, expires_at FROM offline_queue WHERE status = 'pending' AND expires_at > ? ORDER BY id ASC LIMIT ?"
      )
    ) {
      const now = Number(bindings[0] ?? 0);
      const limit = Number(bindings[1] ?? 50);
      const rows = this.queue
        .filter((r) => r.status === "pending" && r.expires_at > now)
        .sort((a, b) => a.id - b.id)
        .slice(0, limit)
        .map((r) => ({ ...r }));
      return { results: rows, changes: 0 };
    }

    if (norm.startsWith("UPDATE offline_queue SET status = 'acked' WHERE id IN (")) {
      const ids = new Set(bindings.map((v) => Number(v)));
      let changed = 0;
      for (const row of this.queue) {
        if (ids.has(row.id) && row.status !== "acked") {
          row.status = "acked";
          changed++;
        }
      }
      return { results: [], changes: changed };
    }

    throw new Error(`Unhandled SQL in MockD1Database: ${norm}`);
  }
}

class MockD1PreparedStatement implements D1PreparedStatement {
  constructor(
    private readonly db: MockD1Database,
    private readonly query: string,
    private readonly bindings: unknown[]
  ) {}

  bind(...values: unknown[]): D1PreparedStatement {
    return new MockD1PreparedStatement(this.db, this.query, values);
  }

  async first<T = unknown>(colName?: string): Promise<T | null> {
    const { results } = this.db._execute(this.query, this.bindings);
    const firstRow = results[0];
    if (!firstRow) return null;
    if (colName) {
      return (firstRow[colName] as T | undefined) ?? null;
    }
    return firstRow as T;
  }

  async run<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    const { results, changes } = this.db._execute(this.query, this.bindings);
    return {
      results: results as T[],
      success: true,
      meta: {
        duration: 0,
        size_after: 0,
        rows_read: results.length,
        rows_written: changes,
        last_row_id: 0,
        changed_db: changes > 0,
        changes,
      },
    };
  }

  async all<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    return this.run<T>();
  }

  async raw<T = unknown[]>(options: { columnNames: true }): Promise<[string[], ...T[]]>;
  async raw<T = unknown[]>(options?: { columnNames?: false }): Promise<T[]>;
  async raw<T = unknown[]>(options?: { columnNames?: boolean }): Promise<[string[], ...T[]] | T[]> {
    const { results } = this.db._execute(this.query, this.bindings);
    const rows = results.map((r) => Object.values(r)) as T[];
    if (options?.columnNames) {
      const cols = results[0] ? Object.keys(results[0]) : [];
      return [cols, ...rows];
    }
    return rows;
  }
}

function makeEnv(db: MockD1Database, overrides: Partial<Env> = {}): Env {
  return {
    SUSHI_DB: db as unknown as D1Database,
    TAILSCALE_ORIGIN: "https://laptop.tailnet.ts.net",
    SUSHI_APP_SECRET: "app-secret-123",
    SUSHI_RELAY_SECRET: "relay-secret-456",
    GEMINI_API_KEY: "gemini-key",
    GROQ_API_KEY: "groq-key",
    SUSHI_PRIMARY_MODEL: "gemini-3.8-flash",
    SUSHI_GROQ_FAST_MODEL: "openai/gpt-oss-120b",
    SUSHI_GROQ_STT_MODEL: "whisper-large-v3",
    ...overrides,
  };
}

describe("Sushi Hybrid Relay Worker", () => {
  let db: MockD1Database;
  let nowSec: number;

  beforeEach(() => {
    db = new MockD1Database();
    nowSec = 1_700_000_000;
  });

  it("issues 7-day HMAC cookies and enforces D1 5-failure edge IP lockout", async () => {
    const env = makeEnv(db);
    const deps: WorkerDeps = {
      nowSeconds: () => nowSec,
      fetcher: vi.fn(async () => new Response("offline", { status: 502 })),
    };

    // 4 wrong attempts -> 401; 5th -> 429 with Retry-After
    for (let i = 0; i < 4; i++) {
      const res = await worker.handle(
        new Request("https://relay.workers.dev/api/auth/login", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "CF-Connecting-IP": "203.0.113.10",
          },
          body: JSON.stringify({ secret: "wrong" }),
        }),
        env,
        deps
      );
      expect(res.status).toBe(401);
    }

    const lockedRes = await worker.handle(
      new Request("https://relay.workers.dev/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "CF-Connecting-IP": "203.0.113.10",
        },
        body: JSON.stringify({ secret: "wrong" }),
      }),
      env,
      deps
    );
    expect(lockedRes.status).toBe(429);
    expect(Number(lockedRes.headers.get("Retry-After"))).toBeGreaterThan(0);

    // Correct secret still blocked during 5-minute window
    const blockedValid = await worker.handle(
      new Request("https://relay.workers.dev/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "CF-Connecting-IP": "203.0.113.10",
        },
        body: JSON.stringify({ secret: "app-secret-123" }),
      }),
      env,
      deps
    );
    expect(blockedValid.status).toBe(429);

    // Advance past 5m lockout -> succeeds with HttpOnly; SameSite=Lax; Secure cookie
    nowSec += 301;
    const okRes = await worker.handle(
      new Request("https://relay.workers.dev/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "CF-Connecting-IP": "203.0.113.10",
        },
        body: JSON.stringify({ secret: "app-secret-123" }),
      }),
      env,
      deps
    );
    expect(okRes.status).toBe(200);
    const setCookie = okRes.headers.get("Set-Cookie") ?? "";
    expect(setCookie).toContain("sushi_session=");
    expect(setCookie).toContain("HttpOnly");
    expect(setCookie).toContain("SameSite=Lax");
    expect(setCookie).toContain("Secure");
    expect(setCookie).toContain("Max-Age=604800");

    const cookiePair = setCookie.split(";")[0] ?? "";
    const token = cookiePair.replace("sushi_session=", "");
    expect(await verifySessionToken(token, "app-secret-123", nowSec)).toBe(true);
    expect(await verifySessionToken(token, "wrong-secret", nowSec)).toBe(false);
    expect(await verifySessionToken(token, "app-secret-123", nowSec + 604801)).toBe(false);
  });

  it("proxies HTTP, POST /api/chat, POST /api/voice, and GET /ws with Origin Auth when laptop is awake", async () => {
    const env = makeEnv(db);
    const token = await signSessionToken("app-secret-123", nowSec);
    const seenRequests: Array<{ url: string; method: string; ts: string | null; sig: string | null }> = [];

    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(input, init);
      const url = req.url;
      seenRequests.push({
        url,
        method: req.method,
        ts: req.headers.get(ORIGIN_TIMESTAMP_HEADER),
        sig: req.headers.get(ORIGIN_SIGNATURE_HEADER),
      });

      if (url === "https://laptop.tailnet.ts.net/api/health") {
        return new Response(JSON.stringify({ status: "ok", mode: "hybrid", laptop_online: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "https://laptop.tailnet.ts.net/api/chat") {
        return new Response("event: done\ndata: {\"full_text\":\"From laptop\"}\n\n", {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      if (url === "https://laptop.tailnet.ts.net/api/voice") {
        return new Response(JSON.stringify({ text: "laptop transcript" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "https://laptop.tailnet.ts.net/ws") {
        return new Response("ws-proxied-ok", { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });

    const deps: WorkerDeps = { nowSeconds: () => nowSec, fetcher: mockFetch };

    // Unauthenticated health probe stays minimal without leaking presence or calling upstream
    const publicHealthRes = await worker.handle(
      new Request("https://relay.workers.dev/api/health"),
      env,
      deps
    );
    expect(publicHealthRes.status).toBe(200);
    expect(await publicHealthRes.json()).toEqual({ status: "ok", relay: true });
    expect(seenRequests).toHaveLength(0);

    // Authenticated health check probes laptop with Origin Auth and reports laptop_online: true
    const healthRes = await worker.handle(
      new Request("https://relay.workers.dev/api/health", {
        headers: { Cookie: `sushi_session=${token}` },
      }),
      env,
      deps
    );
    expect(healthRes.status).toBe(200);
    expect(await healthRes.json()).toMatchObject({
      status: "ok",
      relay: true,
      laptop_online: true,
      queued_count: 0,
    });
    const healthUpstream = seenRequests.find((r) => r.url.endsWith("/api/health"));
    expect(healthUpstream?.sig).toMatch(/^[a-f0-9]{64}$/);

    // POST /api/chat proxied with Origin Auth headers
    const chatRes = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({ session_id: "default", text: "Hello" }),
      }),
      env,
      deps
    );
    expect(chatRes.status).toBe(200);
    expect(await chatRes.text()).toContain("From laptop");
    const chatUpstream = seenRequests.find((r) => r.url.endsWith("/api/chat"));
    expect(chatUpstream?.ts).toBe(String(nowSec));
    expect(chatUpstream?.sig).toMatch(/^[a-f0-9]{64}$/);
    expect(db.queue).toHaveLength(0);

    // POST /api/voice proxied when awake
    const form = new FormData();
    form.append("file", new File([new Uint8Array([1, 2, 3])], "clip.webm", { type: "audio/webm" }));
    const voiceRes = await worker.handle(
      new Request("https://relay.workers.dev/api/voice", {
        method: "POST",
        headers: { Cookie: `sushi_session=${token}` },
        body: form,
      }),
      env,
      deps
    );
    expect(voiceRes.status).toBe(200);
    expect(await voiceRes.json()).toEqual({ text: "laptop transcript" });

    // GET /ws proxied with Origin Auth headers
    const wsRes = await worker.handle(
      new Request("https://relay.workers.dev/ws", {
        headers: {
          Upgrade: "websocket",
          Origin: "https://relay.workers.dev",
          "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
          "Sec-WebSocket-Version": "13",
          Cookie: `sushi_session=${token}`,
        },
      }),
      env,
      deps
    );
    expect(wsRes.status).toBe(200);
    const wsUpstream = seenRequests.find((r) => r.url.endsWith("/ws"));
    expect(wsUpstream?.sig).toMatch(/^[a-f0-9]{64}$/);
  });

  it("handles sleep fallback: Gemini/Groq SSE chat, Groq STT without audio in D1, 100-item cap, 24h TTL, and idempotency", async () => {
    const env = makeEnv(db);
    const token = await signSessionToken("app-secret-123", nowSec);

    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url.startsWith("https://laptop.tailnet.ts.net")) {
        throw new Error("Connection timed out");
      }
      if (url.includes("generativelanguage.googleapis.com")) {
        return new Response(
          JSON.stringify({
            candidates: [{ content: { parts: [{ text: "Sleep reply from Gemini" }] } }],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url === "https://api.groq.com/openai/v1/audio/transcriptions") {
        return new Response(JSON.stringify({ text: "transcribed while asleep" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "https://api.groq.com/openai/v1/chat/completions") {
        return new Response(
          JSON.stringify({ choices: [{ message: { content: "Groq fallback" } }] }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      void init;
      return new Response("unexpected", { status: 500 });
    });

    const deps: WorkerDeps = { nowSeconds: () => nowSec, fetcher: mockFetch };

    // 1. Sleep SSE chat + D1 queue insert + idempotency dedupe
    const chatRes = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({
          session_id: "s1",
          text: "Remind me tomorrow",
          profile: "fast",
          idempotency_key: "key-chat-1",
        }),
      }),
      env,
      deps
    );
    expect(chatRes.status).toBe(200);
    expect(chatRes.headers.get("Content-Type")).toContain("text/event-stream");
    const sseBody = await chatRes.text();
    expect(sseBody).toContain("event: chunk");
    expect(sseBody).toContain("event: queued");
    expect(sseBody).toContain("event: done");
    expect(sseBody).toContain("Sleep reply from Gemini");
    expect(db.queue).toHaveLength(1);

    // Duplicate idempotency_key does not create a second D1 row
    const dupChat = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({
          session_id: "s1",
          text: "Remind me tomorrow",
          profile: "fast",
          idempotency_key: "key-chat-1",
        }),
      }),
      env,
      deps
    );
    expect(dupChat.status).toBe(200);
    expect(db.queue).toHaveLength(1);

    // 2. Sleep voice STT queues transcript text only (no audio bytes in D1)
    const form = new FormData();
    form.append("file", new File([new Uint8Array([9, 8, 7])], "note.m4a", { type: "audio/mp4" }));
    const voiceRes = await worker.handle(
      new Request("https://relay.workers.dev/api/voice", {
        method: "POST",
        headers: { Cookie: `sushi_session=${token}` },
        body: form,
      }),
      env,
      deps
    );
    expect(voiceRes.status).toBe(200);
    expect(await voiceRes.json()).toEqual({
      text: "transcribed while asleep",
      queued: true,
      laptop_online: false,
    });
    expect(db.queue).toHaveLength(2);
    expect(db.queue[1]?.kind).toBe("voice_transcript");
    expect(db.queue[1]?.payload_json).toContain("transcribed while asleep");
    expect(db.queue[1]?.payload_json).not.toContain("9,8,7");

    // 3. Authenticated health reports laptop_online: false & queued_count: 2
    const healthRes = await worker.handle(
      new Request("https://relay.workers.dev/api/health", {
        headers: { Cookie: `sushi_session=${token}` },
      }),
      env,
      deps
    );
    expect(await healthRes.json()).toMatchObject({
      laptop_online: false,
      queued_count: 2,
    });

    // 4. Fill remaining 98 slots to hit 100-item cap -> 101st returns 429 queue_full
    for (let i = 0; i < 98; i++) {
      const r = await worker.handle(
        new Request("https://relay.workers.dev/api/chat", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Cookie: `sushi_session=${token}`,
          },
          body: JSON.stringify({
            session_id: "s1",
            text: `msg-${i}`,
            idempotency_key: `fill-${i}`,
          }),
        }),
        env,
        deps
      );
      expect(r.status).toBe(200);
    }
    expect(db.queue).toHaveLength(100);

    const overflow = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({
          session_id: "s1",
          text: "overflow",
          idempotency_key: "overflow-key",
        }),
      }),
      env,
      deps
    );
    expect(overflow.status).toBe(429);
    expect(await overflow.json()).toEqual({ error: "queue_full" });

    // 5. Advance >24h -> expired rows are pruned lazily on next enqueue
    nowSec += 86_401;
    const postExpiry = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({
          session_id: "s1",
          text: "fresh after expiry",
          idempotency_key: "fresh-key",
        }),
      }),
      env,
      deps
    );
    expect(postExpiry.status).toBe(200);
    expect(db.queue).toHaveLength(1);
  });

  it("rejects banned models and enforces Origin Auth strictly on /api/relay/queue and /api/relay/ack", async () => {
    expect(() => validateModelAllowed("gemini-2.0-flash")).toThrow(BannedModelError);
    expect(() => validateModelAllowed("llama-3.3-70b-versatile", "groq")).toThrow(BannedModelError);
    expect(() => validateModelAllowed("mistral-large-latest")).toThrow(BannedModelError);

    const env = makeEnv(db);
    const token = await signSessionToken("app-secret-123", nowSec);
    const deps: WorkerDeps = {
      nowSeconds: () => nowSec,
      fetcher: vi.fn(async () => new Response("offline", { status: 502 })),
    };

    // Seed two pending rows
    db.queue.push(
      {
        id: 1,
        idempotency_key: "k1",
        session_id: "default",
        kind: "chat",
        payload_json: JSON.stringify({ text: "first" }),
        status: "pending",
        created_at: nowSec,
        expires_at: nowSec + 86400,
      },
      {
        id: 2,
        idempotency_key: "k2",
        session_id: "default",
        kind: "voice_transcript",
        payload_json: JSON.stringify({ text: "second" }),
        status: "pending",
        created_at: nowSec,
        expires_at: nowSec + 86400,
      }
    );

    // Cookie-only request to /api/relay/queue MUST fail with 401
    const unauthQueue = await worker.handle(
      new Request("https://relay.workers.dev/api/relay/queue?limit=50", {
        headers: { Cookie: `sushi_session=${token}` },
      }),
      env,
      deps
    );
    expect(unauthQueue.status).toBe(401);

    // Valid Origin Auth succeeds and returns items ordered by id ASC
    const qHeaders = await signOriginHeaders(
      "relay-secret-456",
      "GET",
      "/api/relay/queue?limit=50",
      new Uint8Array(0),
      nowSec
    );
    const authQueue = await worker.handle(
      new Request("https://relay.workers.dev/api/relay/queue?limit=50", {
        headers: qHeaders,
      }),
      env,
      deps
    );
    expect(authQueue.status).toBe(200);
    const qBody = (await authQueue.json()) as { items: Array<{ id: number; idempotency_key: string }> };
    expect(qBody.items.map((x) => x.id)).toEqual([1, 2]);

    // Ack item 1 with Origin Auth
    const ackBytes = new TextEncoder().encode(JSON.stringify({ ids: [1] }));
    const ackHeaders = await signOriginHeaders(
      "relay-secret-456",
      "POST",
      "/api/relay/ack",
      ackBytes,
      nowSec
    );
    const ackRes = await worker.handle(
      new Request("https://relay.workers.dev/api/relay/ack", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...ackHeaders },
        body: ackBytes,
      }),
      env,
      deps
    );
    expect(ackRes.status).toBe(200);
    expect(await ackRes.json()).toEqual({ acked: 1 });
    expect(db.queue.find((r) => r.id === 1)?.status).toBe("acked");
    expect(db.queue.find((r) => r.id === 2)?.status).toBe("pending");
  });

  it("enforces Critical/High security guards: header API keys, sanitized errors, catch-all auth, D1 chunking, concurrent lockout, and WS guards", async () => {
    const { ackQueueItems } = await import("../src/queue");
    const env = makeEnv(db, {
      GEMINI_API_KEY: "AIzaSy-SUPER-SECRET-KEY",
      GROQ_API_KEY: "gsk_SUPER_SECRET_GROQ",
      TAILSCALE_ORIGIN: "https://secret-host-99.tailnet.ts.net",
    });
    const token = await signSessionToken("app-secret-123", nowSec);

    const seenUrls: string[] = [];
    const seenGeminiHeaders: Array<string | null> = [];
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(input, init);
      seenUrls.push(req.url);
      if (req.url.includes("generativelanguage.googleapis.com")) {
        seenGeminiHeaders.push(req.headers.get("x-goog-api-key"));
        throw new Error(`Fetch failed for ${req.url}`);
      }
      if (req.url.includes("api.groq.com")) {
        return new Response("upstream secret groq internal detail", { status: 500 });
      }
      if (req.url.startsWith("https://secret-host-99.tailnet.ts.net")) {
        throw new Error(`connect ECONNREFUSED ${req.url}`);
      }
      return new Response("unexpected", { status: 500 });
    });
    const deps: WorkerDeps = { nowSeconds: () => nowSec, fetcher: mockFetch };

    // 1. Gemini key sent in header (never ?key= URL) & errors never leak keys or upstream details
    const sleepErrChat = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({ text: "hello", idempotency_key: "sec-err-1" }),
      }),
      env,
      deps
    );
    expect(sleepErrChat.status).toBe(200);
    const sseErrText = await sleepErrChat.text();
    expect(seenGeminiHeaders).toEqual(["AIzaSy-SUPER-SECRET-KEY"]);
    expect(seenUrls.some((u) => u.includes("?key=") || u.includes("AIzaSy"))).toBe(false);
    expect(sseErrText).toContain("event: error");
    expect(sseErrText).not.toContain("AIzaSy");
    expect(sseErrText).not.toContain("gsk_");

    const voiceForm = new FormData();
    voiceForm.append("file", new File([new Uint8Array([1, 2])], "a.webm", { type: "audio/webm" }));
    const voiceErr = await worker.handle(
      new Request("https://relay.workers.dev/api/voice", {
        method: "POST",
        headers: { Cookie: `sushi_session=${token}` },
        body: voiceForm,
      }),
      env,
      deps
    );
    expect(voiceErr.status).toBe(502);
    const voiceErrText = await voiceErr.text();
    expect(voiceErrText).not.toContain("upstream secret groq internal detail");
    expect(voiceErrText).not.toContain("secret-host-99.tailnet.ts.net");

    // 2. Unauthenticated OpenAPI/docs/catch-all routes blocked without probing laptop
    const fetchCallsBefore = mockFetch.mock.calls.length;
    expect(
      (await worker.handle(new Request("https://relay.workers.dev/openapi.json"), env, deps)).status
    ).toBe(404);
    expect(
      (await worker.handle(new Request("https://relay.workers.dev/docs"), env, deps)).status
    ).toBe(404);
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/api/approvals", { method: "GET" }),
          env,
          deps
        )
      ).status
    ).toBe(401);
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/api/approvals/1", {
            method: "POST",
            body: JSON.stringify({ decision: "approve" }),
          }),
          env,
          deps
        )
      ).status
    ).toBe(401);
    expect(mockFetch.mock.calls.length).toBe(fetchCallsBefore);

    // 3. Concurrent login burst cannot bypass 5-attempt lockout & XFF without CF-Connecting-IP cannot spoof IPs
    const burst = await Promise.all(
      Array.from({ length: 6 }, () =>
        worker.handle(
          new Request("https://relay.workers.dev/api/auth/login", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "CF-Connecting-IP": "198.51.100.44",
            },
            body: JSON.stringify({ secret: "wrong" }),
          }),
          env,
          deps
        )
      )
    );
    expect(burst.some((r) => r.status === 429)).toBe(true);

    // Sub-lockout failures (<5) expire after 5 minutes and get pruned lazily
    for (let i = 0; i < 4; i++) {
      await worker.handle(
        new Request("https://relay.workers.dev/api/auth/login", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "CF-Connecting-IP": "198.51.100.55",
          },
          body: JSON.stringify({ secret: "wrong" }),
        }),
        env,
        deps
      );
    }
    nowSec += 305;
    const afterWindow = await worker.handle(
      new Request("https://relay.workers.dev/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "CF-Connecting-IP": "198.51.100.55",
        },
        body: JSON.stringify({ secret: "wrong" }),
      }),
      env,
      deps
    );
    expect(afterWindow.status).toBe(401); // reset to 1 rather than locking on 5th lifetime attempt
    expect(db.rateLimits.has("198.51.100.44")).toBe(false); // stale locked IP pruned

    // 4. D1 ackQueueItems chunks >100 IDs cleanly & payload caps enforce 413/400
    for (let i = 1; i <= 150; i++) {
      db.queue.push({
        id: 1000 + i,
        idempotency_key: `bulk-${i}`,
        session_id: "default",
        kind: "chat",
        payload_json: "{}",
        status: "pending",
        created_at: nowSec,
        expires_at: nowSec + 3600,
      });
    }
    const bulkAcked = await ackQueueItems(
      db as unknown as D1Database,
      Array.from({ length: 150 }, (_, idx) => 1001 + idx)
    );
    expect(bulkAcked).toBe(150);

    const bigChat = await worker.handle(
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({ text: "x".repeat(70_000) }),
      }),
      env,
      deps
    );
    expect(bigChat.status).toBe(413);

    // Ack enforces missing headers pre-read and >100 ID array limit
    const unauthAck = await worker.handle(
      new Request("https://relay.workers.dev/api/relay/ack", {
        method: "POST",
        body: JSON.stringify({ ids: [1] }),
      }),
      env,
      deps
    );
    expect(unauthAck.status).toBe(401);

    const tooManyIdsBody = new TextEncoder().encode(
      JSON.stringify({ ids: Array.from({ length: 101 }, (_, i) => i + 1) })
    );
    const tooManyIdsHdrs = await signOriginHeaders(
      "relay-secret-456",
      "POST",
      "/api/relay/ack",
      tooManyIdsBody,
      nowSec
    );
    const tooManyAck = await worker.handle(
      new Request("https://relay.workers.dev/api/relay/ack", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...tooManyIdsHdrs },
        body: tooManyIdsBody,
      }),
      env,
      deps
    );
    expect(tooManyAck.status).toBe(400);

    // 5. /ws rejects non-GET, missing Upgrade: websocket, and cross-origin Origin headers
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/ws", {
            method: "POST",
            headers: { Upgrade: "websocket", Cookie: `sushi_session=${token}` },
          }),
          env,
          deps
        )
      ).status
    ).toBe(405);
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/ws", {
            headers: { Cookie: `sushi_session=${token}` },
          }),
          env,
          deps
        )
      ).status
    ).toBe(426);
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/ws", {
            headers: {
              Upgrade: "websocket",
              Origin: "https://evil.example",
              Cookie: `sushi_session=${token}`,
            },
          }),
          env,
          deps
        )
      ).status
    ).toBe(403);

    // 6. Cookie-auth /ws requires matching-scheme non-empty Origin; POST /api/* enforces Origin/Referer CSRF
    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/ws", {
            headers: {
              Upgrade: "websocket",
              Cookie: `sushi_session=${token}`,
            },
          }),
          env,
          deps
        )
      ).status
    ).toBe(403);

    expect(
      (
        await worker.handle(
          new Request("https://relay.workers.dev/ws", {
            headers: {
              Upgrade: "websocket",
              Origin: "http://relay.workers.dev",
              Cookie: `sushi_session=${token}`,
            },
          }),
          env,
          deps
        )
      ).status
    ).toBe(403);

    for (const badPostReq of [
      new Request("https://relay.workers.dev/api/auth/logout", {
        method: "POST",
        headers: { Origin: "https://evil.example", Cookie: `sushi_session=${token}` },
      }),
      new Request("https://relay.workers.dev/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Referer: "https://evil.example/phish.html",
        },
        body: JSON.stringify({ secret: "relay-app-secret-123" }),
      }),
      new Request("https://relay.workers.dev/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          Cookie: `sushi_session=${token}`,
        },
        body: JSON.stringify({ text: "hi" }),
      }),
      new Request("https://relay.workers.dev/api/voice", {
        method: "POST",
        headers: {
          Origin: "https://evil.example",
          Cookie: `sushi_session=${token}`,
        },
        body: new FormData(),
      }),
    ]) {
      const res = await worker.handle(badPostReq, env, deps);
      expect(res.status).toBe(403);
    }
  });
});
