import type { QueueKind, QueuedItem } from "./types";

export const MAX_QUEUE_ITEMS = 100;
export const QUEUE_TTL_SECONDS = 24 * 60 * 60; // 24 hours
const MAX_D1_IN_PARAMS = 90; // Cloudflare D1 hard cap is 100 bound parameters per query

interface RawQueueRow {
  id: number;
  idempotency_key: string;
  session_id: string;
  kind: string;
  payload_json: string;
  status?: string;
  created_at: number;
  expires_at: number;
}

function parseRow(row: RawQueueRow): QueuedItem {
  let payload: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(row.payload_json);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      payload = parsed as Record<string, unknown>;
    }
  } catch {
    payload = { raw: row.payload_json };
  }
  return {
    id: row.id,
    idempotency_key: row.idempotency_key,
    session_id: row.session_id,
    kind: row.kind as QueueKind,
    payload,
    created_at: row.created_at,
    expires_at: row.expires_at,
  };
}

export async function pruneExpiredQueue(db: D1Database, nowSeconds: number): Promise<void> {
  await db.prepare("DELETE FROM offline_queue WHERE expires_at <= ?").bind(nowSeconds).run();
}

export async function countPendingQueue(db: D1Database, nowSeconds: number): Promise<number> {
  const row = await db
    .prepare("SELECT COUNT(*) AS cnt FROM offline_queue WHERE status = 'pending' AND expires_at > ?")
    .bind(nowSeconds)
    .first<{ cnt: number }>();
  return Number(row?.cnt ?? 0);
}

export type EnqueueResult =
  | { status: "queued"; item: QueuedItem }
  | { status: "duplicate"; item: QueuedItem }
  | { status: "queue_full" };

export async function enqueueOfflineItem(
  db: D1Database,
  params: {
    idempotencyKey: string;
    sessionId: string;
    kind: QueueKind;
    payload: Record<string, unknown>;
    nowSeconds: number;
  }
): Promise<EnqueueResult> {
  const { idempotencyKey, sessionId, kind, payload, nowSeconds } = params;
  await pruneExpiredQueue(db, nowSeconds);

  const existing = await db
    .prepare(
      "SELECT id, idempotency_key, session_id, kind, payload_json, status, created_at, expires_at FROM offline_queue WHERE idempotency_key = ?"
    )
    .bind(idempotencyKey)
    .first<RawQueueRow>();
  if (existing) {
    return { status: "duplicate", item: parseRow(existing) };
  }

  const pendingCount = await countPendingQueue(db, nowSeconds);
  if (pendingCount >= MAX_QUEUE_ITEMS) {
    return { status: "queue_full" };
  }

  const expiresAt = nowSeconds + QUEUE_TTL_SECONDS;
  const payloadJson = JSON.stringify(payload);
  await db
    .prepare(
      `INSERT INTO offline_queue (idempotency_key, session_id, kind, payload_json, status, created_at, expires_at)
       VALUES (?, ?, ?, ?, 'pending', ?, ?)`
    )
    .bind(idempotencyKey, sessionId, kind, payloadJson, nowSeconds, expiresAt)
    .run();

  const inserted = await db
    .prepare(
      "SELECT id, idempotency_key, session_id, kind, payload_json, status, created_at, expires_at FROM offline_queue WHERE idempotency_key = ?"
    )
    .bind(idempotencyKey)
    .first<RawQueueRow>();
  if (!inserted) {
    throw new Error("D1 insert succeeded but queued row could not be read back.");
  }
  return { status: "queued", item: parseRow(inserted) };
}

export async function listPendingQueue(
  db: D1Database,
  nowSeconds: number,
  limit: number = 50
): Promise<QueuedItem[]> {
  await pruneExpiredQueue(db, nowSeconds);
  const clamped = Math.max(1, Math.min(MAX_QUEUE_ITEMS, Math.floor(limit)));
  const res = await db
    .prepare(
      "SELECT id, idempotency_key, session_id, kind, payload_json, created_at, expires_at FROM offline_queue WHERE status = 'pending' AND expires_at > ? ORDER BY id ASC LIMIT ?"
    )
    .bind(nowSeconds, clamped)
    .all<RawQueueRow>();
  return res.results.map(parseRow);
}

export async function ackQueueItems(db: D1Database, ids: number[]): Promise<number> {
  const cleanIds = Array.from(new Set(ids.filter((id) => Number.isInteger(id) && id > 0)));
  if (cleanIds.length === 0) {
    return 0;
  }
  let totalChanges = 0;
  for (let i = 0; i < cleanIds.length; i += MAX_D1_IN_PARAMS) {
    const chunk = cleanIds.slice(i, i + MAX_D1_IN_PARAMS);
    const placeholders = chunk.map(() => "?").join(", ");
    const res = await db
      .prepare(`UPDATE offline_queue SET status = 'acked' WHERE id IN (${placeholders})`)
      .bind(...chunk)
      .run();
    totalChanges += Number(res.meta.changes ?? 0);
  }
  return totalChanges;
}
