import type { Env, Fetcher } from "./types";

const GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions";
const GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions";
const GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models";

const BANNED_PROVIDERS: readonly string[] = [
  "github",
  "github_models",
  "github-models",
  "cerebras",
  "mistral",
  "mistral_free",
  "mistral-free",
];

const BANNED_MODEL_PATTERNS: readonly string[] = [
  "github_models",
  "github-models",
  "github/",
  "github:",
  "models.github.ai",
  "models.inference.ai.azure.com",
  "llama-3.3-70b",
  "llama3.3-70b",
  "gemini-2.0-flash",
  "gemini-2-flash",
  "cerebras",
  "mistral",
  "codestral",
  "ministral",
  "pixtral",
];

export class BannedModelError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BannedModelError";
  }
}

export class SleepLLMError extends Error {
  public readonly failures: string[];

  constructor(failures: string[]) {
    super(`Sleep fallback providers exhausted: ${failures.join(" | ")}`);
    this.name = "SleepLLMError";
    this.failures = failures;
  }
}

export function validateModelAllowed(model: string, provider?: string): void {
  const normProvider = (provider ?? "").trim().toLowerCase();
  if (
    normProvider &&
    BANNED_PROVIDERS.some((banned) => banned === normProvider || normProvider.includes(banned))
  ) {
    throw new BannedModelError(`Provider '${provider}' is permanently banned by Project Sushi policy.`);
  }
  const normModel = model.trim().toLowerCase();
  if (normModel === "github") {
    throw new BannedModelError(`Model '${model}' matches banned provider 'github'.`);
  }
  for (const pattern of BANNED_MODEL_PATTERNS) {
    if (normModel.includes(pattern)) {
      throw new BannedModelError(`Model '${model}' matches banned pattern '${pattern}'.`);
    }
  }
}

async function fetchWithTimeout(
  fetcher: Fetcher,
  input: RequestInfo | URL,
  init: RequestInit,
  timeoutMs: number
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetcher(input, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

function extractGeminiText(payload: unknown): string {
  if (typeof payload !== "object" || payload === null) {
    return "";
  }
  const candidates = (payload as { candidates?: unknown }).candidates;
  if (!Array.isArray(candidates) || candidates.length === 0) {
    return "";
  }
  const first = candidates[0];
  if (typeof first !== "object" || first === null) {
    return "";
  }
  const content = (first as { content?: unknown }).content;
  if (typeof content !== "object" || content === null) {
    return "";
  }
  const parts = (content as { parts?: unknown }).parts;
  if (!Array.isArray(parts)) {
    return "";
  }
  const chunks: string[] = [];
  for (const part of parts) {
    if (typeof part === "object" && part !== null) {
      const text = (part as { text?: unknown }).text;
      if (typeof text === "string") {
        chunks.push(text);
      }
    }
  }
  return chunks.join("");
}

function extractOpenAIText(payload: unknown): string {
  if (typeof payload !== "object" || payload === null) {
    return "";
  }
  const choices = (payload as { choices?: unknown }).choices;
  if (!Array.isArray(choices) || choices.length === 0) {
    return "";
  }
  const first = choices[0];
  if (typeof first !== "object" || first === null) {
    return "";
  }
  const message = (first as { message?: unknown }).message;
  if (typeof message !== "object" || message === null) {
    return "";
  }
  const content = (message as { content?: unknown }).content;
  return typeof content === "string" ? content : "";
}

export async function sleepChatReply(params: {
  env: Env;
  text: string;
  profile: string;
  fetcher: Fetcher;
}): Promise<{ text: string; provider: string }> {
  const { env, text, profile, fetcher } = params;
  const geminiModel =
    profile === "reasoning" ? "gemini-2.5-pro" : env.SUSHI_PRIMARY_MODEL || "gemini-3.8-flash";
  const groqModel = env.SUSHI_GROQ_FAST_MODEL || "openai/gpt-oss-120b";

  validateModelAllowed(geminiModel, "gemini");
  validateModelAllowed(groqModel, "groq");

  const failures: string[] = [];
  const systemPrompt =
    "You are Sushi (edge sleep-relay mode). The user's laptop is currently sleeping, so local desktop tools are unavailable. Answer concisely and acknowledge their request is queued for laptop wake when action is needed.";

  if (env.GEMINI_API_KEY) {
    try {
      const url = `${GEMINI_BASE_URL}/${encodeURIComponent(geminiModel)}:generateContent`;
      const res = await fetchWithTimeout(
        fetcher,
        url,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "x-goog-api-key": env.GEMINI_API_KEY,
          },
          body: JSON.stringify({
            systemInstruction: { parts: [{ text: systemPrompt }] },
            contents: [{ role: "user", parts: [{ text }] }],
          }),
        },
        20_000
      );
      if (!res.ok) {
        failures.push(`gemini:${res.status}`);
      } else {
        const body: unknown = await res.json();
        const reply = extractGeminiText(body).trim();
        if (reply) {
          return { text: reply, provider: geminiModel };
        }
        failures.push("gemini:empty_response");
      }
    } catch (err) {
      const tag = err instanceof Error && err.name === "AbortError" ? "timeout" : "transport_error";
      console.error("sleepChatReply.gemini_error", { tag });
      failures.push(`gemini:${tag}`);
    }
  } else {
    failures.push("gemini:missing_key");
  }

  if (env.GROQ_API_KEY) {
    try {
      const res = await fetchWithTimeout(
        fetcher,
        GROQ_CHAT_URL,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${env.GROQ_API_KEY}`,
          },
          body: JSON.stringify({
            model: groqModel,
            messages: [
              { role: "system", content: systemPrompt },
              { role: "user", content: text },
            ],
          }),
        },
        20_000
      );
      if (!res.ok) {
        failures.push(`groq:${res.status}`);
      } else {
        const body: unknown = await res.json();
        const reply = extractOpenAIText(body).trim();
        if (reply) {
          return { text: reply, provider: groqModel };
        }
        failures.push("groq:empty_response");
      }
    } catch (err) {
      const tag = err instanceof Error && err.name === "AbortError" ? "timeout" : "transport_error";
      console.error("sleepChatReply.groq_error", { tag });
      failures.push(`groq:${tag}`);
    }
  } else {
    failures.push("groq:missing_key");
  }

  throw new SleepLLMError(failures);
}

export async function transcribeSleepVoice(params: {
  env: Env;
  file: File;
  fetcher: Fetcher;
}): Promise<{ text: string }> {
  const { env, file, fetcher } = params;
  const sttModel = env.SUSHI_GROQ_STT_MODEL || "whisper-large-v3";
  validateModelAllowed(sttModel, "groq");

  if (!env.GROQ_API_KEY) {
    throw new Error("GROQ_API_KEY is not configured on the relay Worker.");
  }

  const form = new FormData();
  form.append("model", sttModel);
  form.append("file", file, file.name || "voice.webm");

  const res = await fetchWithTimeout(
    fetcher,
    GROQ_STT_URL,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${env.GROQ_API_KEY}` },
      body: form,
    },
    25_000
  );

  if (!res.ok) {
    console.error("transcribeSleepVoice.groq_error", { status: res.status });
    throw new Error(`Groq STT upstream error (${res.status}).`);
  }

  const data: unknown = await res.json();
  if (typeof data !== "object" || data === null) {
    throw new Error("Groq STT returned non-object JSON.");
  }
  const text = (data as { text?: unknown }).text;
  return { text: typeof text === "string" ? text.trim() : "" };
}
