"""Bi-temporal knowledge graph models, float32 vector utilities, and embedding provider."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from sushi.core.redaction import redact_secrets

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

VECTOR_DIM = 384
DEFAULT_EMBEDDING_MODEL = "text-embedding-004"
FALLBACK_EMBEDDING_MODEL = "gemini-embedding-001"
_CANONICAL_RE = re.compile(r"[^a-z0-9]+")
_TRIVIAL_TURN_RE = re.compile(
    r"^(?:"
    r"(?:hey|hi|hello|yo|ok|okay|yes|no|nope|yep|thanks|thank you|thx|cool|nice|great|bye)"
    r"|(?:play\b.+)"
    r"|(?:(?:pause|resume|next|previous|prev|skip|stop)\b"
    r"(?:\s+(?:song|track|music|playback|spotify))?)"
    r"|(?:(?:set|change)\s+(?:the\s+)?volume\b.*|volume\s+(?:up|down)|mute|unmute)"
    r"|(?:(?:what(?:'s| is)\s+(?:the\s+|my\s+)?)?"
    r"(?:battery|system status|status report)(?:\s+now|\s+level|\s+status)?)"
    r"|(?:check\s+system\s+status|cpu\s+and\s+ram)"
    r"|(?:(?:what\s+is\s+)?-?\d+(?:\.\d+)?\s*[+\-*/x]\s*-?\d+(?:\.\d+)?(?:\s*equals)?)"
    r"|(?:what\s+time\s+is\s+it|"
    r"(?:what(?:'s| is)\s+(?:the\s+|current\s+)?)?time(?:\s+now)?|current\s+time)"
    r"|(?:(?:what(?:'s| is)\s+(?:today'?s\s+|the\s+(?:current\s+)?)?)?date|"
    r"today'?s\s+date|current\s+date)"
    r"|(?:lock\s+(?:the\s+|my\s+)?(?:screen|pc|computer|workstation))"
    r"|(?:(?:set|cancel|stop|clear)\s+(?:a\s+|all\s+)?timers?\b.*)"
    r"|(?:(?:open|launch|start|focus|switch to|bring up)\s+[a-z0-9_. -]{1,40})"
    r")$",
    re.IGNORECASE,
)
_META_QUERY_RE = re.compile(
    r"^(?:explain|summarize|define|translate|describe|what\s+is|what\s+are|"
    r"how\s+do|how\s+does|how\s+to|why\s+is|why\s+does)\b",
    re.IGNORECASE,
)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def is_trivial_turn(text: str, *, fast_path_matched: bool = False) -> bool:
    """Return True for Tier-0 commands, redacted text, and meta-queries needing no extraction."""
    if fast_path_matched:
        return True
    cleaned = text.strip().rstrip(".!?")
    if not cleaned:
        return True
    if "[REDACTED" in cleaned:
        return True
    if _TRIVIAL_TURN_RE.match(cleaned):
        return True
    if _META_QUERY_RE.match(cleaned) and len(cleaned) < 120:
        return True
    return len(cleaned) < 12 and len(cleaned.split()) < 3


@dataclass(frozen=True, slots=True)
class EntityRecord:
    """Bi-temporal knowledge graph entity node stored in `memory_entities`."""

    entity_id: int
    name: str
    canonical_key: str
    entity_type: str
    summary: str
    created_at: str
    updated_at: str
    last_accessed_at: str


@dataclass(frozen=True, slots=True)
class EdgeRecord:
    """Bi-temporal knowledge graph edge stored in `memory_edges`."""

    edge_id: int
    source_entity_id: int
    target_entity_id: int
    source_name: str
    target_name: str
    relation: str
    fact_text: str
    confidence: float
    episode_id: int | None
    valid_at: str
    invalid_at: str | None
    expired_at: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class EpisodeRecord:
    """Episodic ingestion provenance row stored in `memory_episodes`."""

    episode_id: int
    source_type: str
    summary: str
    raw_message_ids: tuple[int, ...]
    created_at: str


@dataclass(frozen=True, slots=True)
class VectorHit:
    """Semantic nearest-neighbor hit returned by `sqlite-vec` `memory_vectors`."""

    item_id: str
    source_type: str
    distance: float


@dataclass(frozen=True, slots=True)
class HybridRecallHit:
    """Unified Reciprocal Rank Fusion hit across FTS5, sqlite-vec, and bi-temporal graph."""

    item_id: str
    source: str
    title: str
    snippet: str
    rrf_score: float
    created_at: str
    metadata: dict[str, Any]


def normalize_canonical_key(name: str, entity_type: str = "concept") -> str:
    """Build deterministic lowercase canonical key for entity deduplication."""
    clean_type = _CANONICAL_RE.sub("_", entity_type.strip().lower()).strip("_") or "concept"
    clean_name = _CANONICAL_RE.sub("_", name.strip().lower()).strip("_") or "unknown"
    return f"{clean_type}:{clean_name[:120]}"


def normalize_relation_name(relation: str) -> str:
    """Normalize a graph relation label to uppercase snake case."""
    cleaned = _CANONICAL_RE.sub("_", relation.strip().upper()).strip("_")
    return cleaned[:80] or "RELATED_TO"


def l2_normalize(vector: Sequence[float], *, dim: int = VECTOR_DIM) -> list[float]:
    """Validate finite floats, enforce dimension, and L2-normalize to unit length."""
    if len(vector) != dim:
        raise ValueError(f"Expected embedding of dimension {dim}, got {len(vector)}.")
    vals = [float(x) for x in vector]
    if not all(math.isfinite(x) for x in vals):
        raise ValueError("Embedding vector contains non-finite values.")
    norm = math.sqrt(sum(x * x for x in vals))
    if norm <= 1e-12:
        return [0.0] * dim
    return [x / norm for x in vals]


def pack_float32_vector(vector: Sequence[float], *, dim: int = VECTOR_DIM) -> bytes:
    """Normalize and serialize a float32 embedding for `sqlite-vec` `vec0`."""
    normed = l2_normalize(vector, dim=dim)
    return struct.pack(f"{dim}f", *normed)


def compute_rrf_scores(
    ranked_lists: Sequence[Sequence[str]],
    *,
    rrf_k: int = 60,
    weights: Sequence[float] | None = None,
) -> dict[str, float]:
    """Compute Reciprocal Rank Fusion scores across multiple ranked ID lists."""
    k = max(1, int(rrf_k))
    scores: dict[str, float] = {}
    for idx, items in enumerate(ranked_lists):
        weight = weights[idx] if weights is not None and idx < len(weights) else 1.0
        seen_in_list: set[str] = set()
        rank = 0
        for item_id in items:
            if item_id in seen_in_list:
                continue
            seen_in_list.add(item_id)
            rank += 1
            scores[item_id] = scores.get(item_id, 0.0) + (weight / (k + rank))
    return scores


class EmbeddingProvider:
    """Zero-torch embedding client: Gemini text-embedding-004 -> ONNX fallback -> None."""

    def __init__(
        self,
        *,
        gemini_api_key: str = "",
        model: str = DEFAULT_EMBEDDING_MODEL,
        onnx_model_path: Path | str | None = None,
        dim: int = VECTOR_DIM,
        timeout_s: float = 4.0,
        http_client: httpx.AsyncClient | None = None,
        onnx_session: Any | None = None,
    ) -> None:
        self._api_key = gemini_api_key.strip()
        self._model = model.strip() or DEFAULT_EMBEDDING_MODEL
        self._onnx_path = Path(onnx_model_path) if onnx_model_path is not None else None
        self._dim = dim
        self._timeout_s = max(0.5, float(timeout_s))
        self._http_client = http_client
        self._onnx_session = onnx_session
        self._onnx_load_attempted = onnx_session is not None
        self._last_backend: str = self._initial_backend()

    def _initial_backend(self) -> str:
        if self._api_key:
            return "gemini_cloud"
        if self._onnx_session is not None or (self._onnx_path and self._onnx_path.is_file()):
            return "onnx_local"
        return "fts_graph_fallback"

    @property
    def health_label(self) -> str:
        """Return compact embedding backend status label."""
        return self._last_backend

    def _ensure_onnx_session(self) -> Any | None:
        if self._onnx_session is not None:
            return self._onnx_session
        if self._onnx_load_attempted or self._onnx_path is None or not self._onnx_path.is_file():
            self._onnx_load_attempted = True
            return None
        self._onnx_load_attempted = True
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._onnx_session = ort.InferenceSession(
                str(self._onnx_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            return self._onnx_session
        except Exception as exc:
            logger.debug("memory.onnx_embed_load_failed err=%s", exc)
            return None

    def _embed_via_onnx(self, text: str) -> list[float] | None:
        sess = self._ensure_onnx_session()
        if sess is None:
            return None
        try:
            import numpy as np

            tokens = [ord(ch) % 30000 for ch in text[:256]] or [0]
            input_ids = np.asarray([tokens], dtype=np.int64)
            attn_mask = np.ones_like(input_ids, dtype=np.int64)
            inputs = {inp.name: input_ids for inp in sess.get_inputs()[:1]}
            for inp in sess.get_inputs()[1:]:
                if "mask" in inp.name.lower():
                    inputs[inp.name] = attn_mask
                elif "type" in inp.name.lower():
                    inputs[inp.name] = np.zeros_like(input_ids, dtype=np.int64)
            outputs = sess.run(None, inputs)
            raw = np.asarray(outputs[0], dtype=np.float32)
            if raw.ndim == 3:
                vec = raw[0].mean(axis=0)
            elif raw.ndim == 2:
                vec = raw[0]
            else:
                vec = raw.reshape(-1)
            if vec.shape[0] < self._dim:
                padded = np.zeros((self._dim,), dtype=np.float32)
                padded[: vec.shape[0]] = vec
                vec = padded
            elif vec.shape[0] > self._dim:
                vec = vec[: self._dim]
            self._last_backend = "onnx_local"
            return l2_normalize([float(x) for x in vec.tolist()], dim=self._dim)
        except Exception as exc:
            logger.debug("memory.onnx_embed_failed err=%s", exc)
            return None

    def _parse_gemini_embedding_json(self, payload: Any) -> list[float] | None:
        if not isinstance(payload, dict):
            return None
        emb = payload.get("embedding")
        if not isinstance(emb, dict):
            return None
        values = emb.get("values")
        if not isinstance(values, list) or not values:
            return None
        floats = [float(v) for v in values[: self._dim]]
        if len(floats) < self._dim:
            floats.extend([0.0] * (self._dim - len(floats)))
        return l2_normalize(floats, dim=self._dim)

    def embed_sync(self, text: str) -> list[float] | None:
        """Synchronously embed text via Gemini API or ONNX fallback; return None if offline."""
        cleaned = text.strip()
        if not cleaned:
            return None
        if self._api_key:
            models = (self._model, FALLBACK_EMBEDDING_MODEL)
            for model_name in dict.fromkeys(models):
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:embedContent"
                )
                body = {
                    "model": f"models/{model_name}",
                    "content": {"parts": [{"text": cleaned[:2000]}]},
                    "outputDimensionality": self._dim,
                }
                try:
                    resp = httpx.post(
                        url,
                        headers={
                            "x-goog-api-key": self._api_key,
                            "content-type": "application/json",
                        },
                        json=body,
                        timeout=self._timeout_s,
                    )
                    if resp.status_code == 200:
                        parsed = self._parse_gemini_embedding_json(resp.json())
                        if parsed is not None:
                            self._last_backend = "gemini_cloud"
                            return parsed
                except Exception as exc:
                    logger.debug(
                        "memory.gemini_embed_sync_offline model=%s err=%s", model_name, exc
                    )
        onnx_vec = self._embed_via_onnx(cleaned)
        if onnx_vec is not None:
            return onnx_vec
        self._last_backend = "fts_graph_fallback"
        return None

    async def embed_async(self, text: str) -> list[float] | None:
        """Asynchronously embed text via Gemini API or ONNX fallback; return None if offline."""
        cleaned = text.strip()
        if not cleaned:
            return None
        if self._api_key:
            models = (self._model, FALLBACK_EMBEDDING_MODEL)
            client = self._http_client
            owns_client = client is None
            if client is None:
                client = httpx.AsyncClient(timeout=self._timeout_s)
            try:
                for model_name in dict.fromkeys(models):
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{model_name}:embedContent"
                    )
                    body = {
                        "model": f"models/{model_name}",
                        "content": {"parts": [{"text": cleaned[:2000]}]},
                        "outputDimensionality": self._dim,
                    }
                    try:
                        resp = await client.post(
                            url,
                            headers={
                                "x-goog-api-key": self._api_key,
                                "content-type": "application/json",
                            },
                            json=body,
                            timeout=self._timeout_s,
                        )
                        if resp.status_code == 200:
                            parsed = self._parse_gemini_embedding_json(resp.json())
                            if parsed is not None:
                                self._last_backend = "gemini_cloud"
                                return parsed
                    except Exception as exc:
                        logger.debug(
                            "memory.gemini_embed_async_offline model=%s err=%s", model_name, exc
                        )
            finally:
                if owns_client:
                    await client.aclose()
        onnx_vec = self._embed_via_onnx(cleaned)
        if onnx_vec is not None:
            return onnx_vec
        self._last_backend = "fts_graph_fallback"
        return None


@dataclass(frozen=True, slots=True)
class ExtractionJob:
    """Queued substantive conversational turn awaiting background graph extraction."""

    session_id: str
    user_text: str
    assistant_text: str
    raw_message_ids: tuple[int, ...]


_EXTRACTION_SYSTEM_PROMPT = (
    "Extract durable personal/world facts from this conversation turn as strict JSON ONLY.\n"
    "Output schema:\n"
    '{"episode_summary":"short 1-line summary","facts":[{"source":"entity",'
    '"source_type":"person|service|event|project|place|concept",'
    '"relation":"UPPER_SNAKE_RELATION","target":"entity",'
    '"target_type":"concept|service|date|place|person",'
    '"fact_text":"concise factual statement","supersedes":true}]}\n'
    'Set "supersedes":true only when updating/replacing an exclusive state or schedule; '
    'use false when adding a non-conflicting fact. '
    'If there are no durable facts, return {"episode_summary":"","facts":[]}. '
    "Never invent facts or include secrets."
)


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
        return None


class MemoryExtractionWorker:
    """Quota-safe async background queue extracting bi-temporal facts in 1 JSON LLM call/turn."""

    def __init__(
        self,
        *,
        memory: MemoryStore,
        router: Any,
        embeddings: EmbeddingProvider | None = None,
        max_queue: int = 64,
    ) -> None:
        self._memory = memory
        self._router = router
        self._embeddings = embeddings or EmbeddingProvider()
        self._queue: asyncio.Queue[ExtractionJob] = asyncio.Queue(maxsize=max(1, int(max_queue)))
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._skipped_trivial = 0
        self._queued = 0
        self._processed = 0
        self._llm_calls = 0
        self._edges_written = 0
        self._errors = 0

    def start(self) -> None:
        """Start the background extraction worker task on the active event loop."""
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._run_loop(), name="sushi-memory-extractor")

    async def stop(self) -> None:
        """Cancel and await the background extraction worker task cleanly."""
        self._stopped = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def drain(self, *, timeout_s: float = 5.0) -> None:
        """Wait until all currently queued extraction jobs have finished processing."""
        await asyncio.wait_for(self._queue.join(), timeout=timeout_s)

    def stats(self) -> dict[str, int]:
        """Return extraction queue and quota counters."""
        return {
            "queue_size": self._queue.qsize(),
            "queued": self._queued,
            "processed": self._processed,
            "skipped_trivial": self._skipped_trivial,
            "llm_calls": self._llm_calls,
            "edges_written": self._edges_written,
            "errors": self._errors,
        }

    def enqueue_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str = "",
        raw_message_ids: Sequence[int] = (),
        fast_path_matched: bool = False,
    ) -> bool:
        """Enqueue a substantive turn for async extraction; skip Tier-0/trivial turns."""
        if is_trivial_turn(user_text, fast_path_matched=fast_path_matched):
            self._skipped_trivial += 1
            return False
        complete_fn = getattr(self._router, "complete", None)
        if not callable(complete_fn):
            self._skipped_trivial += 1
            return False
        safe_user = redact_secrets(user_text.strip())[:2000]
        safe_assistant = redact_secrets(assistant_text.strip())[:1500]
        if not safe_user:
            self._skipped_trivial += 1
            return False
        job = ExtractionJob(
            session_id=session_id.strip() or "default",
            user_text=safe_user,
            assistant_text=safe_assistant,
            raw_message_ids=tuple(int(i) for i in raw_message_ids),
        )
        try:
            self._queue.put_nowait(job)
            self._queued += 1
            return True
        except asyncio.QueueFull:
            logger.debug("memory.extraction_queue_full dropped_session=%s", job.session_id)
            return False

    async def process_job(self, job: ExtractionJob) -> None:
        """Run 1 compact structured JSON LLM call and persist extracted bi-temporal edges."""
        from sushi.core.router import ChatMessage, TaskProfile

        turn_payload = f"User: {job.user_text}"
        if job.assistant_text:
            turn_payload += f"\nAssistant: {job.assistant_text}"
        messages = [
            ChatMessage(role="system", content=_EXTRACTION_SYSTEM_PROMPT),
            ChatMessage(role="user", content=turn_payload),
        ]
        self._llm_calls += 1
        response = await self._router.complete(
            messages,
            profile=TaskProfile.FAST,
            temperature=0.0,
            max_tokens=512,
        )
        raw_reply = str(getattr(response, "text", "") or "")
        parsed = _extract_json_object(raw_reply)
        if not parsed:
            return
        facts_raw = parsed.get("facts")
        if not isinstance(facts_raw, list) or not facts_raw:
            return

        ep_summary = str(parsed.get("episode_summary") or job.user_text[:200]).strip()
        ep = self._memory.record_episode(
            source_type=f"chat:{job.session_id}",
            summary=ep_summary or job.user_text[:200],
            raw_message_ids=job.raw_message_ids,
        )

        for item in facts_raw[:12]:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source") or "").strip()
            target = str(item.get("target") or "").strip()
            relation = str(item.get("relation") or "").strip()
            fact_text = str(item.get("fact_text") or "").strip()
            if not source or not target or not relation or not fact_text:
                continue
            source_type = str(item.get("source_type") or "concept").strip() or "concept"
            target_type = str(item.get("target_type") or "concept").strip() or "concept"
            supersedes = bool(item.get("supersedes", True))
            vec = await self._embeddings.embed_async(fact_text)
            self._memory.upsert_bi_temporal_edge(
                source_name=source,
                source_type=source_type,
                target_name=target,
                target_type=target_type,
                relation=relation,
                fact_text=fact_text,
                episode_id=ep.episode_id,
                supersedes=supersedes,
                embedding=vec,
            )
            self._edges_written += 1

    async def _run_loop(self) -> None:
        while not self._stopped:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self.process_job(job)
                self._processed += 1
            except asyncio.CancelledError:
                self._queue.task_done()
                raise
            except Exception as exc:
                self._errors += 1
                logger.warning("memory.extraction_failed err=%s", exc)
            finally:
                with contextlib.suppress(ValueError):
                    self._queue.task_done()
