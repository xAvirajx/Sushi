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
    const norm = sql.replace(/\s+/g, " ").trim();

    if (norm.startsWith("SELECT failures, locked_until FROM edge_rate_limits WHERE ip = ?")) {
      const ip = String(bindings[0] ?? "");
      const row = this.rateLimits.get(ip);
      return { results: row ? [{ ...row }] : [], changes: 0 };
    }

    if (norm.startsWith("INSERT INTO edge_rate_limits")) {
      const ip = String(bindings[0] ?? "");
      const failures = Number(bindings[1] ?? 0);
      const lockedUntil = Number(bindings[2] ?? 0);
      const updatedAt = Number(bindings[3] ?? 0);
      this.rateLimits.set(ip, {
        ip,
        failures,
        locked_until: lockedUntil,
        updated_at: updatedAt,
      });
      return { results: [], changes: 1 };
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

    // Health check reports laptop_online: true
    const healthRes = await worker.handle(new Request("https://relay.workers.dev/api/health"), env, deps);
    expect(healthRes.status).toBe(200);
    expect(await healthRes.json()).toMatchObject({
      status: "ok",
      relay: true,
      laptop_online: true,
      queued_count: 0,
    });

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

    // 3. Health reports laptop_online: false & queued_count: 2
    const healthRes = await worker.handle(new Request("https://relay.workers.dev/api/health"), env, deps);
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
});
