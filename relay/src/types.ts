export type Fetcher = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export interface Env {
  SUSHI_DB: D1Database;
  TAILSCALE_ORIGIN?: string;
  SUSHI_APP_SECRET?: string;
  SUSHI_RELAY_SECRET?: string;
  GEMINI_API_KEY?: string;
  GROQ_API_KEY?: string;
  SUSHI_PRIMARY_MODEL?: string;
  SUSHI_GROQ_FAST_MODEL?: string;
  SUSHI_GROQ_STT_MODEL?: string;
}

export interface WorkerDeps {
  fetcher?: Fetcher;
  nowSeconds?: () => number;
}

export type QueueKind = "chat" | "voice_transcript" | "approval_decision" | "action";

export interface QueuedItem {
  id: number;
  idempotency_key: string;
  session_id: string;
  kind: QueueKind;
  payload: Record<string, unknown>;
  created_at: number;
  expires_at: number;
}
