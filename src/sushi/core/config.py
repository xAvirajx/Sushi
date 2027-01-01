"""Typed configuration loader, security invariants, and banned-model guards for Sushi."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from dotenv import dotenv_values

if TYPE_CHECKING:
    from sushi.config.keyring_store import CredentialKeyringStore


class SushiMode(StrEnum):
    """Supported portable runtime modes."""

    LOCAL = "local"
    HYBRID = "hybrid"
    SPLIT = "split"


class AiMode(StrEnum):
    """Supported Phase 4 'Your AI' backend selection modes."""

    FREE_ROUTER = "free_router"
    API_KEY = "api_key"
    OAUTH = "oauth"
    LOCAL = "local"
    OWN_SERVER = "own_server"


DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_LMSTUDIO_BASE_URL = "http://127.0.0.1:1234/v1"
SUPPORTED_LOCAL_LLM_BACKENDS: frozenset[str] = frozenset({"ollama", "lmstudio"})
SUPPORTED_AI_MODES: frozenset[str] = frozenset(m.value for m in AiMode)
SUPPORTED_API_KEY_PROVIDERS: frozenset[str] = frozenset(
    {"gemini", "groq", "openrouter", "nvidia_nim", "openai", "anthropic"}
)


class ConfigError(ValueError):
    """Raised when configuration values violate schema or operational bounds."""


class SecurityPolicyError(ConfigError):
    """Raised when a locked constitutional security flag is tampered with."""


class BannedModelError(ValueError):
    """Raised when a retired/banned late-2026 model or provider is referenced."""


HARD_MAX_RAM_MB = 1536
DEFAULT_TARGET_RAM_MB = 1024
DEFAULT_MAX_RAM_MB = 1536
DEFAULT_PROTECTED_PREFIXES: tuple[str, ...] = (r"D:\sushi-v1-archive",)
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8090
DEFAULT_MCP_HOST = "127.0.0.1"
DEFAULT_MCP_PORT = 8766
PINNED_SIDEPANEL_EXTENSION_ID = "gnpgmfhdlkepjppdkkjiieabkoibnhdb"

ERGO_DEFAULT_MODEL = "global.amazon.ergo-1.0"
ERGO_DEFAULT_REGION = "us-west-2"
ERGO_MIN_OUTPUT_TOKENS = 8192
ERGO_MAX_OUTPUT_TOKENS_CAP = 32_768
ERGO_DEFAULT_REASONING_EFFORT = "low"
_AWS_REGION_RE = re.compile(r"^[a-z0-9-]+$")
DEFAULT_EXCLUDE_APPS: tuple[str, ...] = (
    "KeePass.exe",
    "Bitwarden.exe",
    "1Password.exe",
    "KeePassXC.exe",
)
IMMUTABLE_EXCLUDE_APPS: frozenset[str] = frozenset(
    app.strip().casefold() for app in DEFAULT_EXCLUDE_APPS if app.strip()
)
_IMMUTABLE_EXCLUDE_STEMS: frozenset[str] = frozenset(
    app[:-4] if app.endswith(".exe") else app for app in IMMUTABLE_EXCLUDE_APPS
)
_IMMUTABLE_EXCLUDE_TITLE_RE = re.compile(
    r"\b(?:keepassxc|keepass|bitwarden|1password)(?:\.exe)?\b",
    re.IGNORECASE,
)
SUPPORTED_STT_MODELS: frozenset[str] = frozenset(
    {"tiny.en", "base.en", "small.en", "medium", "tiny", "base", "small", "medium.en"}
)
SUPPORTED_UI_LANGUAGES: tuple[str, ...] = ("en", "hi", "hinglish")

BANNED_PROVIDERS: tuple[str, ...] = (
    "github",
    "github_models",
    "github-models",
    "cerebras",
    "mistral",
    "mistral_free",
    "mistral-free",
)

BANNED_MODEL_PATTERNS: tuple[str, ...] = (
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
)


def validate_model_allowed(model: str, provider: str | None = None) -> None:
    """Reject any retired or banned late-2026 LLM model or provider."""
    normalized_provider = (provider or "").strip().lower()
    if normalized_provider and any(
        banned == normalized_provider or banned in normalized_provider
        for banned in BANNED_PROVIDERS
    ):
        raise BannedModelError(
            f"Provider '{provider}' is permanently banned by Project Sushi policy."
        )

    normalized_model = model.strip().lower()
    if normalized_model == "github":
        raise BannedModelError(
            f"Model '{model}' matches banned provider 'github' and is hard-rejected."
        )
    for pattern in BANNED_MODEL_PATTERNS:
        if pattern in normalized_model:
            raise BannedModelError(
                f"Model '{model}' matches banned pattern '{pattern}' and is hard-rejected."
            )


def _parse_bool(raw: str, *, field_name: str) -> bool:
    """Parse strict boolean env values."""
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"Invalid boolean value '{raw}' for {field_name}.")


def _parse_int(raw: str, *, field_name: str) -> int:
    """Parse integer env values with contextual error reporting."""
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer value '{raw}' for {field_name}.") from exc


def _parse_float(raw: str, *, field_name: str) -> float:
    """Parse finite float env values with contextual error reporting."""
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid float value '{raw}' for {field_name}.") from exc
    if not math.isfinite(val):
        raise ConfigError(f"Non-finite float value '{raw}' for {field_name}.")
    return val


def is_indian_sender_number(raw: str) -> bool:
    """Return True if `raw` normalizes to a Twilio India (+91 / 0091 / 91...) caller ID."""
    digits = re.sub(r"[\s().-]", "", raw.strip())
    if not digits:
        return False
    if digits.startswith("+91") or digits.startswith("0091"):
        return True
    return digits.startswith("91") and len(digits) == 12 and digits.isdigit()


@dataclass(frozen=True, slots=True)
class OverflowProviderConfig:
    """Configurable ₹0 OpenAI-compatible overflow provider triggered only on Gemini 429."""

    name: str
    base_url: str
    model: str
    api_key: str = ""
    enabled: bool = True
    supports_vision: bool = False
    extra_headers: tuple[tuple[str, str], ...] = ()


def normalize_app_process_name(raw: str) -> str:
    """Return normalized lowercase executable basename."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    basename = cleaned.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return basename.casefold()


def is_immutable_exclude_app(process_name: str = "", window_title: str = "") -> bool:
    """Return True if process_name or window_title matches the built-in password manager floor."""
    proc = normalize_app_process_name(process_name)
    if proc in IMMUTABLE_EXCLUDE_APPS or proc in _IMMUTABLE_EXCLUDE_STEMS:
        return True
    return bool(window_title and _IMMUTABLE_EXCLUDE_TITLE_RE.search(window_title))


def merge_exclude_apps(raw_csv: str | Sequence[str] = "") -> tuple[str, ...]:
    """Merge `DEFAULT_EXCLUDE_APPS` with user-configured apps (case-insensitive unique)."""
    items: list[str] = list(DEFAULT_EXCLUDE_APPS)
    seen = {a.casefold() for a in items}
    raw_iter = raw_csv.split(",") if isinstance(raw_csv, str) else raw_csv
    for raw in raw_iter:
        for token in str(raw).split(","):
            clean = token.strip()
            if clean and clean.casefold() not in seen:
                seen.add(clean.casefold())
                items.append(clean)
    return tuple(items)


def _parse_overflow_providers(raw: str) -> tuple[OverflowProviderConfig, ...]:
    cleaned = raw.strip()
    if not cleaned:
        return ()
    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise ConfigError(f"Invalid SUSHI_OVERFLOW_PROVIDERS JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise ConfigError("SUSHI_OVERFLOW_PROVIDERS must be a JSON array.")
    specs: list[OverflowProviderConfig] = []
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ConfigError(f"SUSHI_OVERFLOW_PROVIDERS[{idx}] must be an object.")
        raw_headers = item.get("extra_headers") or {}
        if not isinstance(raw_headers, dict):
            raise ConfigError(f"SUSHI_OVERFLOW_PROVIDERS[{idx}].extra_headers must be an object.")
        headers_tuple = tuple(
            (str(k), str(v)) for k, v in raw_headers.items() if str(k).strip()
        )
        specs.append(
            OverflowProviderConfig(
                name=str(item.get("name", "")).strip(),
                base_url=str(item.get("base_url", "")).strip(),
                model=str(item.get("model", "")).strip(),
                api_key=str(item.get("api_key", "")).strip(),
                enabled=bool(item.get("enabled", True)),
                supports_vision=bool(item.get("supports_vision", False)),
                extra_headers=headers_tuple,
            )
        )
    return tuple(specs)


@dataclass(frozen=True, slots=True)
class SushiConfig:
    """Immutable, validated runtime configuration for Project Sushi."""

    mode: SushiMode = SushiMode.LOCAL
    target_ram_mb: int = DEFAULT_TARGET_RAM_MB
    max_ram_mb: int = DEFAULT_MAX_RAM_MB
    log_level: str = "INFO"

    # Server & PWA Auth
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    app_secret: str = ""
    local_auto_auth: bool = True

    # Verified Late-2026 Free LLM Stack
    gemini_api_key: str = ""
    gemini_api_key_2: str = ""
    gemini_api_key_3: str = ""
    primary_model: str = "gemini-3.8-flash"
    reasoning_model: str = "gemini-2.5-pro"

    # Stage 16: Two-Brain Multi-Provider Router & Per-Role Configuration
    voice_provider: str = "gemini"
    voice_model: str = "gemini-3.8-live"
    planner_provider: str = "agy"
    planner_model: str = "gemini-4-hydrogen"
    decision_provider: str = "local"
    decision_model: str = "heuristic"
    agy_accounts: tuple[str, ...] = ("acct1", "acct2", "acct3")
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-5"
    anthropic_base_url: str = "https://api.anthropic.com"
    openai_api_key: str = ""
    openai_compat_base_url: str = ""
    openai_compat_model: str = "gpt-4.1-mini"
    stt_model: str = "tiny.en"
    ui_language: str = "en"
    voice_language: str = "en"

    groq_api_key: str = ""
    groq_fast_model: str = "openai/gpt-oss-120b"
    groq_critic_model: str = "qwen/qwen3.8-27b"
    groq_stt_model: str = "whisper-large-v3"

    openrouter_api_key: str = ""
    openrouter_model: str = "openrouter/free"

    nvidia_nim_api_key: str = ""
    nvidia_nim_model: str = "qwen/qwen2.5-72b-instruct"

    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    cloudflare_model: str = "@cf/meta/llama-3.1-8b-instruct"

    # Optional Opt-In Amazon Bedrock Ergo Tier (disabled by default for ₹0 mode)
    bedrock_enabled: bool = False
    aws_bearer_token_bedrock: str = ""
    bedrock_region: str = ERGO_DEFAULT_REGION
    ergo_model: str = ERGO_DEFAULT_MODEL
    ergo_reasoning_effort: str = ERGO_DEFAULT_REASONING_EFFORT
    ergo_max_tokens: int = 8192
    bedrock_daily_usd_cap: float = 1.0

    # Urgent Alerts (ntfy Priority 5)
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""

    # Storage paths
    data_dir: Path = Path("data")
    config_dir: Path = Path("config")
    env_file: str | None = None

    # Hybrid Cloudflare Relay (`SUSHI_MODE=hybrid` only)
    relay_url: str = ""
    relay_secret: str = ""
    tailscale_hostname: str = ""
    tailscale_allowed_users: tuple[str, ...] = ()
    relay_drain_interval_s: int = 30

    # Locked constitutional security defaults
    protected_prefixes: tuple[str, ...] = DEFAULT_PROTECTED_PREFIXES
    skills_write_approval: bool = True
    memory_write_approval: bool = True
    max_verification_attempts: int = 3
    approval_ttl_s: float = 120.0
    max_tool_iterations: int = 30
    max_tool_calls_per_turn: int = 60
    max_consecutive_tool_failures: int = 4

    # Phase 2 Local Windows Body & Voice Wake
    wake_enabled: bool = False
    voice_backend: str = "wispr"
    wispr_hotkey: str = "ctrl+win+space"
    handy_path: str = ""
    mic_device: str = ""
    clap_peak_min: float = 0.08
    clap_rms_ratio: float = 5.0
    clap_max_duration_ms: float = 140.0
    clap_min_gap_ms: float = 150.0
    clap_max_gap_ms: float = 750.0
    clap_cooldown_s: float = 2.0
    browser_cdp_url: str = "http://127.0.0.1:9222"
    bridge_idle_ttl_s: int = 60

    # Phase 3 Antigravity CLI Bridge & Phase 5 Opt-In SDK / Batch
    agy_backend: str = "cli"
    agy_bin: str = "agy"
    agy_timeout_s: int = 120
    agy_min_free_mb: int = 150
    agy_auth_mode: str = "api_key"
    agy_model: str = ""
    agy_sandbox: bool = True

    # Phase 5 Headless Batch Pipeline
    batch_timeout_s: float = 900.0

    # Phase 6 Vision Grounding, Live UX & Night Watch
    vision_max_steps: int = 5
    amber_countdown_s: float = 3.0
    night_watch_lock_on_exit: bool = True
    clipboard_watch_enabled: bool = False
    disk_low_mb: int = 1024

    # Phase 7 MCP Hub, Personal Cron, Urgent Calls & Privacy Guard
    mcp_servers_path: str = ""
    google_oauth_client_id: str = ""
    canva_mcp_url: str = ""
    render_api_key: str = ""
    cron_enabled: bool = True
    morning_brief_cron: str = "30 8 * * *"
    trigger_poll_interval_s: int = 180
    reply_buffer_minutes: int = 7
    local_trigger_secret: str = ""
    alert_escalation_s: float = 60.0
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    twilio_to_number: str = ""
    twilio_max_per_hour: int = 3
    twilio_max_per_day: int = 10
    callmebot_telegram_user: str = ""
    public_base_url: str = ""
    privacy_guard_enabled: bool = True
    privacy_allow_cf: bool = False
    azure_foundry_endpoint: str = ""
    azure_foundry_api_key: str = ""
    azure_foundry_model: str = "gpt-4o-mini"

    # Phase 4: 'Your AI' Multi-Backend Selection & Local Privacy Lock (₹0 free router default)
    ai_mode: str = AiMode.FREE_ROUTER.value
    ai_provider: str = "free_router"
    ai_model: str = ""
    local_llm_backend: str = "ollama"
    local_llm_base_url: str = DEFAULT_OLLAMA_BASE_URL
    local_llm_model: str = ""
    own_server_base_url: str = ""
    own_server_model: str = ""
    own_server_api_key: str = ""
    oauth_provider: str = "chatgpt"
    oauth_access_token: str = ""
    private_lock_local: bool = False
    allow_cloud_fallback_from_local: bool = False

    # Phase 8 Native Windows Presence, Voice Stack & Side-Panel (ADR-012)
    tray_enabled: bool = False
    pill_hotkey: str = "ctrl+alt+s"
    pill_focus_hotkey: str = "ctrl+alt+shift+p"
    skydive_hotkey: str = "ctrl+alt+v"
    extension_id: str = ""
    extension_origins: str = ""
    wakeword_model: str = "data/models/hey_sushi.onnx"
    wakeword_threshold: float = 0.5
    wakeword_cooldown_s: float = 2.0
    speech_idle_ttl_s: float = 75.0
    tts_backend: str = "piper"
    piper_voice: str = "en_US-lessac-low"
    phonon_quant: str = "q8_0"
    phonon_voice: str = "default"
    tts_cloud_provider: str = ""
    tts_cloud_api_key: str = ""
    tts_voice_id: str = ""
    speak_text_replies: bool = True
    style_profile_path: str = ""
    live_model: str = "gemini-3.8-live"
    live_duplex: bool = False
    live_screen_fps: float = 1.0
    action_speed: str = "normal"
    response_speed: str = "balanced"
    custom_instructions: str = ""

    # Phase 9 Cross-App Orchestra, Roster, Inbox & Opt-In Add-Ons (ADR-012)
    orchestra_max_attempts: int = 3
    orchestra_research_backend: str = "auto"
    inbox_enabled: bool = False
    inbox_email: str = ""
    inbox_transport: str = "auto"
    inbox_allowed_senders: str = ""
    inbox_poll_interval_s: int = 180
    mailgun_api_key: str = ""
    mailgun_domain: str = ""
    mailgun_webhook_signing_key: str = ""
    split_body_url: str = ""
    split_secret: str = ""
    split_sqlite_retention_days: int = 30
    whatsapp_enabled: bool = False
    whatsapp_route: str = "cloud_api"
    whatsapp_agent_platform_url: str = ""
    whatsapp_agent_platform_token: str = ""
    whatsapp_cloud_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_business_account_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_allowed_numbers: str = ""
    gestures_enabled: bool = False
    gestures_camera_index: int = 0
    gestures_fps: float = 9.0
    gestures_max_duration_s: float = 180.0

    # Tier-0 Instant Spotify Playback (AUTO = supports both Free & Premium)
    spotify_tier: str = "auto"
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_refresh_token: str = ""

    # Stage 12: ₹0 Free-Tier Overflow Registry & Bounded Overnight Digest
    overflow_providers: tuple[OverflowProviderConfig, ...] = ()
    overnight_digest_enabled: bool = False
    overnight_max_todos: int = 5

    # Stage 17: Rust Private Mode & App Exclusion Masking
    exclude_apps: tuple[str, ...] = DEFAULT_EXCLUDE_APPS

    # Stage 18: `sushi mcp` Desktop Control Server
    mcp_host: str = DEFAULT_MCP_HOST
    mcp_port: int = DEFAULT_MCP_PORT
    mcp_token: str = ""
    mcp_allow_drive: bool = False

    @property
    def local_webhook_secret(self) -> str:
        """Alias for `local_trigger_secret` (`SUSHI_LOCAL_WEBHOOK_SECRET`)."""
        return self.local_trigger_secret

    @property
    def watchdog_soft_mb(self) -> int:
        """Canonical Phase 2 alias for target_ram_mb."""
        return self.target_ram_mb

    @property
    def watchdog_hard_mb(self) -> int:
        """Canonical Phase 2 alias for max_ram_mb."""
        return self.max_ram_mb

    @property
    def allowed_extension_origins(self) -> tuple[str, ...]:
        """Return pinned Chrome/Edge extension origins (`chrome-extension://` / `extension://`)."""
        origins: list[str] = []
        ext_id = self.extension_id.strip().lower() or PINNED_SIDEPANEL_EXTENSION_ID
        for prefix in ("chrome-extension://", "extension://"):
            val = f"{prefix}{ext_id}"
            if val not in origins:
                origins.append(val)
        for raw in self.extension_origins.split(","):
            item = raw.strip().lower().rstrip("/")
            if not item:
                continue
            if "://" not in item:
                item = f"chrome-extension://{item}"
            if (item.startswith("chrome-extension://") or item.startswith("extension://")) and (
                item not in origins
            ):
                origins.append(item)
        return tuple(origins)

    @property
    def resolved_mic_device(self) -> int | str | None:
        """Return parsed sounddevice selector (`int` index, `str` substring, or `None`)."""
        raw = self.mic_device.strip()
        if not raw:
            return None
        return int(raw) if raw.isdigit() else raw

    @property
    def parsed_inbox_allowed_senders(self) -> tuple[str, ...]:
        """Return normalized lowercase allowlisted sender emails for Agent Inbox."""
        return tuple(
            item.strip().lower()
            for item in self.inbox_allowed_senders.split(",")
            if item.strip()
        )

    @property
    def parsed_whatsapp_allowed_numbers(self) -> tuple[str, ...]:
        """Return normalized allowlisted E.164 WhatsApp sender phone numbers."""
        return tuple(
            item.strip()
            for item in self.whatsapp_allowed_numbers.split(",")
            if item.strip()
        )

    def validate(self) -> None:
        """Enforce constitutional invariants and banned-model guards."""
        if self.target_ram_mb <= 0:
            raise ConfigError("SUSHI_TARGET_RAM_MB must be positive.")
        if self.max_ram_mb > HARD_MAX_RAM_MB:
            raise ConfigError(
                f"SUSHI_MAX_RAM_MB={self.max_ram_mb} exceeds constitutional hard cap "
                f"of {HARD_MAX_RAM_MB} MB."
            )
        if self.target_ram_mb > self.max_ram_mb:
            raise ConfigError(
                f"SUSHI_TARGET_RAM_MB ({self.target_ram_mb}) cannot exceed "
                f"SUSHI_MAX_RAM_MB ({self.max_ram_mb})."
            )
        if not (1 <= self.port <= 65535):
            raise ConfigError(f"SUSHI_PORT={self.port} must be between 1 and 65535.")
        if not (1 <= self.mcp_port <= 65535):
            raise ConfigError(f"SUSHI_MCP_PORT={self.mcp_port} must be between 1 and 65535.")
        if self.relay_drain_interval_s < 1:
            raise ConfigError("SUSHI_RELAY_DRAIN_INTERVAL_S must be >= 1.")
        if self.max_tool_iterations < 1:
            raise ConfigError("SUSHI_MAX_TOOL_ITERATIONS must be >= 1.")
        if self.max_tool_calls_per_turn < 1:
            raise ConfigError("SUSHI_MAX_TOOL_CALLS_PER_TURN must be >= 1.")
        if self.max_consecutive_tool_failures < 1:
            raise ConfigError("SUSHI_MAX_CONSECUTIVE_TOOL_FAILURES must be >= 1.")
        if self.mode == SushiMode.HYBRID:
            if not self.relay_secret:
                raise ConfigError(
                    "SUSHI_RELAY_SECRET is required when SUSHI_MODE=hybrid."
                )
            if self.relay_url:
                parsed = urlparse(self.relay_url)
                host = (parsed.hostname or "").lower()
                is_loopback = host in {"127.0.0.1", "localhost", "::1"}
                if not parsed.netloc or (
                    parsed.scheme != "https" and not (parsed.scheme == "http" and is_loopback)
                ):
                    raise ConfigError(
                        "SUSHI_RELAY_URL must use https:// (or loopback http:// for tests)."
                    )
        if not self.skills_write_approval:
            raise SecurityPolicyError(
                "SUSHI_SKILLS_WRITE_APPROVAL is permanently locked to true."
            )
        if not self.memory_write_approval:
            raise SecurityPolicyError(
                "SUSHI_MEMORY_WRITE_APPROVAL is permanently locked to true."
            )
        if self.max_verification_attempts < 1 or self.max_verification_attempts > 3:
            raise ConfigError("SUSHI_MAX_VERIFICATION_ATTEMPTS must be between 1 and 3.")
        if not math.isfinite(self.approval_ttl_s) or self.approval_ttl_s <= 0.0:
            raise ConfigError("SUSHI_APPROVAL_TTL_S must be a finite positive number.")
        if self.agy_backend.strip().lower() not in {"cli", "sdk"}:
            raise ConfigError(
                f"Invalid SUSHI_AGY_BACKEND='{self.agy_backend}'. "
                "Expected one of: cli, sdk."
            )
        if not self.agy_bin.strip():
            raise ConfigError("SUSHI_AGY_BIN cannot be empty.")
        if self.agy_timeout_s < 1:
            raise ConfigError("SUSHI_AGY_TIMEOUT_S must be >= 1.")
        if self.agy_min_free_mb < 1:
            raise ConfigError("SUSHI_AGY_MIN_FREE_MB must be >= 1.")
        if self.agy_auth_mode.strip().lower() not in {"api_key", "consumer_override"}:
            raise ConfigError(
                f"Invalid SUSHI_AGY_AUTH_MODE='{self.agy_auth_mode}'. "
                "Expected one of: api_key, consumer_override."
            )
        if self.agy_model.strip():
            validate_model_allowed(self.agy_model)
        if not math.isfinite(self.batch_timeout_s) or self.batch_timeout_s <= 0.0:
            raise ConfigError("SUSHI_BATCH_TIMEOUT_S must be a finite positive number.")
        if self.vision_max_steps < 1 or self.vision_max_steps > 50:
            raise ConfigError("SUSHI_VISION_MAX_STEPS must be between 1 and 50.")
        if not math.isfinite(self.amber_countdown_s) or self.amber_countdown_s < 0.0:
            raise ConfigError("SUSHI_AMBER_COUNTDOWN_S must be a finite number >= 0.0.")
        if self.disk_low_mb < 1:
            raise ConfigError("SUSHI_DISK_LOW_MB must be >= 1.")
        if self.voice_backend.strip().lower() not in {"wispr", "groq", "handy", "local_whisper"}:
            raise ConfigError(
                f"Invalid VOICE_BACKEND='{self.voice_backend}'. "
                "Expected one of: wispr, groq, handy, local_whisper."
            )
        if not math.isfinite(self.clap_peak_min) or not (0.0 < self.clap_peak_min <= 1.0):
            raise ConfigError("SUSHI_CLAP_PEAK_MIN must be in (0.0, 1.0].")
        if not math.isfinite(self.clap_rms_ratio) or self.clap_rms_ratio < 1.0:
            raise ConfigError("SUSHI_CLAP_RMS_RATIO must be >= 1.0.")
        if not math.isfinite(self.clap_max_duration_ms) or self.clap_max_duration_ms <= 0.0:
            raise ConfigError("SUSHI_CLAP_MAX_DURATION_MS must be > 0.0.")
        if not math.isfinite(self.clap_min_gap_ms) or self.clap_min_gap_ms <= 0.0:
            raise ConfigError("SUSHI_CLAP_MIN_GAP_MS must be > 0.0.")
        if (
            not math.isfinite(self.clap_max_gap_ms)
            or self.clap_max_gap_ms <= self.clap_min_gap_ms
        ):
            raise ConfigError("SUSHI_CLAP_MAX_GAP_MS must be > SUSHI_CLAP_MIN_GAP_MS.")
        if not math.isfinite(self.clap_cooldown_s) or self.clap_cooldown_s < 0.0:
            raise ConfigError("SUSHI_CLAP_COOLDOWN_S must be >= 0.0.")
        if self.bridge_idle_ttl_s < 1:
            raise ConfigError("SUSHI_BRIDGE_IDLE_TTL_S must be >= 1.")
        parsed_cdp = urlparse(self.browser_cdp_url)
        cdp_host = (parsed_cdp.hostname or "").lower()
        if parsed_cdp.scheme not in {"http", "https"} or cdp_host not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ConfigError(
                "BROWSER_CDP_URL must be a loopback http(s) endpoint "
                "(127.0.0.1, localhost, or ::1)."
            )

        for field_name, model_value in (
            ("primary_model", self.primary_model),
            ("reasoning_model", self.reasoning_model),
            ("voice_model", self.voice_model),
            ("planner_model", self.planner_model),
            ("decision_model", self.decision_model),
            ("anthropic_model", self.anthropic_model),
            ("openai_compat_model", self.openai_compat_model),
            ("groq_fast_model", self.groq_fast_model),
            ("groq_critic_model", self.groq_critic_model),
            ("groq_stt_model", self.groq_stt_model),
            ("openrouter_model", self.openrouter_model),
            ("nvidia_nim_model", self.nvidia_nim_model),
            ("cloudflare_model", self.cloudflare_model),
            ("ergo_model", self.ergo_model),
        ):
            if not model_value.strip():
                raise ConfigError(f"Configured {field_name} cannot be empty.")
            validate_model_allowed(model_value)

        allowed_role_providers = {
            "agy",
            "gemini",
            "anthropic",
            "openai",
            "openrouter",
            "ollama",
            "lmstudio",
            "openai_compat",
            "demo",
        }
        for role_field, prov_val, allow_local in (
            ("voice_provider", self.voice_provider, False),
            ("planner_provider", self.planner_provider, False),
            ("decision_provider", self.decision_provider, True),
        ):
            norm_prov = prov_val.strip().lower()
            validate_model_allowed("", provider=norm_prov)
            valid_set = allowed_role_providers | ({"local"} if allow_local else set())
            if norm_prov not in valid_set:
                raise ConfigError(
                    f"Invalid {role_field}='{prov_val}'. "
                    f"Expected one of: {', '.join(sorted(valid_set))}."
                )

        if self.anthropic_base_url.strip():
            parsed_anth = urlparse(self.anthropic_base_url.strip())
            if parsed_anth.scheme.lower() not in {"http", "https"} or not parsed_anth.netloc:
                raise ConfigError("SUSHI_ANTHROPIC_BASE_URL must be a valid http/https URL.")
        if self.openai_compat_base_url.strip():
            parsed_oai = urlparse(self.openai_compat_base_url.strip())
            if parsed_oai.scheme.lower() not in {"http", "https"} or not parsed_oai.netloc:
                raise ConfigError("SUSHI_OPENAI_COMPAT_BASE_URL must be a valid http/https URL.")
        if not self.stt_model.strip():
            raise ConfigError("SUSHI_STT_MODEL cannot be empty.")
        if self.stt_model.strip() not in SUPPORTED_STT_MODELS:
            supported = ", ".join(sorted(SUPPORTED_STT_MODELS))
            raise ConfigError(
                f"Unsupported SUSHI_STT_MODEL='{self.stt_model}'. Expected one of: {supported}."
            )
        if self.ui_language.strip().lower() not in SUPPORTED_UI_LANGUAGES:
            raise ConfigError(
                f"Unsupported SUSHI_UI_LANGUAGE='{self.ui_language}'. "
                f"Expected one of: {', '.join(SUPPORTED_UI_LANGUAGES)}."
            )
        if self.voice_language.strip().lower() not in SUPPORTED_UI_LANGUAGES:
            raise ConfigError(
                f"Unsupported SUSHI_VOICE_LANGUAGE='{self.voice_language}'. "
                f"Expected one of: {', '.join(SUPPORTED_UI_LANGUAGES)}."
            )

        region_norm = self.bedrock_region.strip().lower()
        if not region_norm or not _AWS_REGION_RE.fullmatch(region_norm):
            raise ConfigError(
                f"Invalid SUSHI_BEDROCK_REGION='{self.bedrock_region}'. Expected AWS region slug."
            )
        if self.ergo_reasoning_effort.strip().lower() not in {"low", "medium", "high"}:
            raise ConfigError(
                f"Invalid SUSHI_ERGO_REASONING_EFFORT='{self.ergo_reasoning_effort}'. "
                "Expected one of: low, medium, high."
            )
        if not (ERGO_MIN_OUTPUT_TOKENS <= self.ergo_max_tokens <= ERGO_MAX_OUTPUT_TOKENS_CAP):
            raise ConfigError(
                f"SUSHI_ERGO_MAX_TOKENS={self.ergo_max_tokens} must be between "
                f"{ERGO_MIN_OUTPUT_TOKENS} and {ERGO_MAX_OUTPUT_TOKENS_CAP}."
            )
        if not math.isfinite(self.bedrock_daily_usd_cap) or self.bedrock_daily_usd_cap < 0.0:
            raise ConfigError(
                f"SUSHI_BEDROCK_DAILY_USD_CAP={self.bedrock_daily_usd_cap} must be >= 0.0."
            )
        if self.trigger_poll_interval_s < 1:
            raise ConfigError("SUSHI_TRIGGER_POLL_INTERVAL_S must be >= 1.")
        if self.reply_buffer_minutes < 0:
            raise ConfigError("SUSHI_REPLY_BUFFER_MINUTES must be >= 0.")
        if not math.isfinite(self.alert_escalation_s) or self.alert_escalation_s <= 0.0:
            raise ConfigError("SUSHI_ALERT_ESCALATION_S must be a finite positive number.")
        if self.twilio_max_per_hour < 1:
            raise ConfigError("SUSHI_TWILIO_MAX_PER_HOUR must be >= 1.")
        if self.twilio_max_per_day < 1:
            raise ConfigError("SUSHI_TWILIO_MAX_PER_DAY must be >= 1.")
        if is_indian_sender_number(self.twilio_from_number):
            raise ConfigError(
                "TWILIO_FROM_NUMBER cannot start with +91 (Twilio India sender block; "
                "use a US +1 caller ID or leave empty to disable Tier 2)."
            )
        if self.azure_foundry_model.strip():
            validate_model_allowed(self.azure_foundry_model)
        ai_mode_norm = self.ai_mode.strip().lower()
        if ai_mode_norm not in SUPPORTED_AI_MODES:
            raise ConfigError(
                f"Invalid SUSHI_AI_MODE='{self.ai_mode}'. "
                f"Expected one of: {', '.join(sorted(SUPPORTED_AI_MODES))}."
            )
        if self.ai_model.strip():
            validate_model_allowed(self.ai_model, provider=self.ai_provider or None)
        local_backend_norm = self.local_llm_backend.strip().lower()
        if local_backend_norm not in SUPPORTED_LOCAL_LLM_BACKENDS:
            raise ConfigError(
                f"Invalid SUSHI_LOCAL_LLM_BACKEND='{self.local_llm_backend}'. "
                "Expected one of: ollama, lmstudio."
            )
        if self.local_llm_model.strip():
            validate_model_allowed(self.local_llm_model, provider=local_backend_norm)
        if self.local_llm_base_url.strip():
            parsed_local = urlparse(self.local_llm_base_url.strip())
            local_host = (parsed_local.hostname or "").lower()
            if (
                parsed_local.scheme.lower() not in {"http", "https"}
                or local_host not in {"127.0.0.1", "localhost", "::1"}
                or parsed_local.username is not None
                or parsed_local.password is not None
            ):
                raise ConfigError(
                    "SUSHI_LOCAL_LLM_BASE_URL must be a loopback http(s) URL "
                    "(127.0.0.1, localhost, or ::1)."
                )
        if self.own_server_model.strip():
            validate_model_allowed(self.own_server_model, provider="own_server")
        if self.own_server_base_url.strip():
            parsed_own = urlparse(self.own_server_base_url.strip())
            own_host = (parsed_own.hostname or "").lower()
            is_own_loopback = own_host in {"127.0.0.1", "localhost", "::1"}
            if (
                not parsed_own.netloc
                or parsed_own.username is not None
                or parsed_own.password is not None
                or (
                    parsed_own.scheme.lower() != "https"
                    and not (parsed_own.scheme.lower() == "http" and is_own_loopback)
                )
            ):
                raise ConfigError(
                    "SUSHI_OWN_SERVER_BASE_URL must use https:// (or loopback http://)."
                )
        if not self.pill_hotkey.strip():
            raise ConfigError("SUSHI_PILL_HOTKEY cannot be empty.")
        if not self.pill_focus_hotkey.strip():
            raise ConfigError("SUSHI_PILL_FOCUS_HOTKEY cannot be empty.")
        if not self.skydive_hotkey.strip():
            raise ConfigError("SUSHI_SKYDIVE_HOTKEY cannot be empty.")
        if not math.isfinite(self.wakeword_threshold) or not (0.0 < self.wakeword_threshold <= 1.0):
            raise ConfigError("SUSHI_WAKEWORD_THRESHOLD must be in (0.0, 1.0].")
        if not math.isfinite(self.wakeword_cooldown_s) or self.wakeword_cooldown_s < 0.0:
            raise ConfigError("SUSHI_WAKEWORD_COOLDOWN_S must be >= 0.0.")
        if not math.isfinite(self.speech_idle_ttl_s) or self.speech_idle_ttl_s <= 0.0:
            raise ConfigError("SUSHI_SPEECH_IDLE_TTL_S must be a finite positive number.")
        if self.tts_backend.strip().lower() not in {"phonon", "piper", "cloud_clone", "kokoro"}:
            raise ConfigError(
                f"Invalid SUSHI_TTS_BACKEND='{self.tts_backend}'. "
                "Expected one of: phonon, piper, cloud_clone, kokoro."
            )
        cloud_providers = {"", "fish", "cartesia", "elevenlabs", "gradium"}
        if self.tts_cloud_provider.strip().lower() not in cloud_providers:
            raise ConfigError(
                f"Invalid SUSHI_TTS_CLOUD_PROVIDER='{self.tts_cloud_provider}'. "
                "Expected one of: fish, cartesia, elevenlabs, gradium."
            )
        if not self.piper_voice.strip():
            raise ConfigError("SUSHI_PIPER_VOICE cannot be empty.")
        if not self.live_model.strip():
            raise ConfigError("SUSHI_LIVE_MODEL cannot be empty.")
        if self.action_speed.strip().lower() not in {"deliberate", "normal", "instant"}:
            raise ConfigError(
                f"Invalid SUSHI_ACTION_SPEED='{self.action_speed}'. "
                "Expected one of: deliberate, normal, instant."
            )
        if self.response_speed.strip().lower() not in {"balanced", "fastest"}:
            raise ConfigError(
                f"Invalid SUSHI_RESPONSE_SPEED='{self.response_speed}'. "
                "Expected one of: balanced, fastest."
            )
        if len(self.custom_instructions) > 1500:
            raise ConfigError("SUSHI_CUSTOM_INSTRUCTIONS cannot exceed 1500 characters.")
        validate_model_allowed(self.live_model)
        if not math.isfinite(self.live_screen_fps) or not (0.0 < self.live_screen_fps <= 5.0):
            raise ConfigError("SUSHI_LIVE_SCREEN_FPS must be in (0.0, 5.0].")
        if self.orchestra_max_attempts < 1 or self.orchestra_max_attempts > 3:
            raise ConfigError("SUSHI_ORCHESTRA_MAX_ATTEMPTS must be between 1 and 3.")
        if self.orchestra_research_backend.strip().lower() not in {
            "auto",
            "cli",
            "sdk",
            "router",
            "cdp",
        }:
            raise ConfigError(
                f"Invalid SUSHI_ORCHESTRA_RESEARCH_BACKEND='{self.orchestra_research_backend}'. "
                "Expected one of: auto, cli, sdk, router, cdp."
            )
        if self.inbox_transport.strip().lower() not in {"auto", "gmail_api", "imap", "mailgun"}:
            raise ConfigError(
                f"Invalid SUSHI_INBOX_TRANSPORT='{self.inbox_transport}'. "
                "Expected one of: auto, gmail_api, imap, mailgun."
            )
        if self.inbox_poll_interval_s < 1:
            raise ConfigError("SUSHI_INBOX_POLL_INTERVAL_S must be >= 1.")
        if self.split_body_url:
            parsed_split = urlparse(self.split_body_url)
            split_host = (parsed_split.hostname or "").lower()
            is_split_loopback = split_host in {"127.0.0.1", "localhost", "::1"}
            if not parsed_split.netloc or (
                parsed_split.scheme != "https"
                and not (parsed_split.scheme == "http" and is_split_loopback)
            ):
                raise ConfigError(
                    "SUSHI_SPLIT_BODY_URL must use https:// (or loopback http:// for tests)."
                )
        if self.split_sqlite_retention_days < 1:
            raise ConfigError("SUSHI_SPLIT_SQLITE_RETENTION_DAYS must be >= 1.")
        if self.whatsapp_agent_platform_url:
            parsed_wa = urlparse(self.whatsapp_agent_platform_url)
            wa_host = (parsed_wa.hostname or "").lower()
            is_wa_loopback = wa_host in {"127.0.0.1", "localhost", "::1"}
            if not parsed_wa.netloc or (
                parsed_wa.scheme != "https"
                and not (parsed_wa.scheme == "http" and is_wa_loopback)
            ):
                raise ConfigError(
                    "SUSHI_WHATSAPP_AGENT_PLATFORM_URL must use https:// "
                    "(or loopback http:// for tests)."
                )
        if self.whatsapp_route.strip().lower() not in {"cloud_api", "agent_platform", "auto"}:
            raise ConfigError(
                f"Invalid SUSHI_WHATSAPP_ROUTE='{self.whatsapp_route}'. "
                "Expected one of: cloud_api, agent_platform, auto."
            )
        if self.gestures_camera_index < 0:
            raise ConfigError("SUSHI_GESTURES_CAMERA_INDEX must be >= 0.")
        if not math.isfinite(self.gestures_fps) or not (0.0 < self.gestures_fps <= 30.0):
            raise ConfigError("SUSHI_GESTURES_FPS must be in (0.0, 30.0].")
        if (
            not math.isfinite(self.gestures_max_duration_s)
            or not (0.0 < self.gestures_max_duration_s <= 180.0)
        ):
            raise ConfigError("SUSHI_GESTURES_MAX_DURATION_S must be in (0.0, 180.0].")
        if self.spotify_tier.strip().lower() not in {"auto", "free", "premium"}:
            raise ConfigError(
                f"Invalid SPOTIFY_TIER='{self.spotify_tier}'. Expected one of: auto, free, premium."
            )
        if self.overnight_max_todos < 1:
            raise ConfigError("SUSHI_OVERNIGHT_MAX_TODOS must be >= 1.")
        for idx, ov in enumerate(self.overflow_providers):
            if not ov.name.strip():
                raise ConfigError(f"overflow_providers[{idx}].name cannot be empty.")
            if not ov.model.strip():
                raise ConfigError(f"overflow_providers[{idx}].model cannot be empty.")
            validate_model_allowed(ov.model, provider=ov.name)
            parsed_ov = urlparse(ov.base_url.strip())
            if parsed_ov.scheme.lower() not in {"http", "https"} or not parsed_ov.netloc:
                raise ConfigError(
                    f"overflow_providers[{idx}].base_url must be a valid http/https URL."
                )


def ensure_local_device_secret(
    data_dir: Path,
    *,
    keyring_store: CredentialKeyringStore | None = None,
) -> str:
    """Load or mint a random per-device signing secret via Credential Manager or local key file."""
    if keyring_store is not None:
        existing = keyring_store.get_api_key("sushi_device_secret")
        if existing:
            return existing
        minted = secrets.token_urlsafe(32)
        try:
            keyring_store.set_api_key("sushi_device_secret", minted)
            return minted
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "config.device_secret_keyring_fallback err=%s", type(exc).__name__
            )

    key_file = data_dir / ".device_secret"
    if key_file.is_file():
        try:
            stored = key_file.read_text(encoding="utf-8").strip()
            if stored:
                return stored
        except OSError as exc:
            logging.getLogger(__name__).warning(
                "config.device_secret_read_failed err=%s", type(exc).__name__
            )

    minted = secrets.token_urlsafe(32)
    data_dir.mkdir(parents=True, exist_ok=True)
    key_file.write_text(minted, encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(key_file, 0o600)
    return minted


def load_config(
    env_file: Path | str | None = ".env",
    environ: Mapping[str, str] | None = None,
    *,
    keyring_store: CredentialKeyringStore | None = None,
) -> SushiConfig:
    """Load, merge, and validate Project Sushi configuration.

    Precedence: explicit `environ` (or `os.environ` when omitted) overrides `env_file`,
    with optional fallback to Windows Credential Manager (`CredentialKeyringStore`).
    """
    merged: dict[str, str] = {}
    if env_file is not None:
        env_path = Path(env_file)
        if env_path.is_file():
            for key, value in dotenv_values(env_path).items():
                if value is not None:
                    merged[key] = value

    source_env = os.environ if environ is None else environ
    for key, value in source_env.items():
        merged[key] = value

    active_keyring = keyring_store
    if (
        active_keyring is None
        and environ is None
        and not os.environ.get("PYTEST_CURRENT_TEST")
        and merged.get("SUSHI_DISABLE_KEYRING", "").strip() != "1"
    ):
        from sushi.config.keyring_store import CredentialKeyringStore

        active_keyring = CredentialKeyringStore()

    def get(key: str, default: str = "") -> str:
        raw = merged.get(key)
        return default if raw is None or raw == "" else raw.strip()

    def get_secret(key: str, provider_slug: str, default: str = "") -> str:
        val = get(key, "")
        if val:
            return val
        if active_keyring is not None:
            stored = active_keyring.get_api_key(provider_slug)
            if stored:
                return stored
        return default

    def get_alias(primary: str, alias: str, default: str = "") -> str:
        for src in (source_env, merged):
            for k in (primary, alias):
                raw = src.get(k)
                if raw is not None and raw.strip() != "":
                    return raw.strip()
        return default

    raw_mode = get("SUSHI_MODE", SushiMode.LOCAL.value).lower()
    try:
        mode = SushiMode(raw_mode)
    except ValueError as exc:
        valid = ", ".join(m.value for m in SushiMode)
        raise ConfigError(f"Invalid SUSHI_MODE='{raw_mode}'. Expected one of: {valid}.") from exc

    cfg = SushiConfig(
        mode=mode,
        target_ram_mb=_parse_int(
            get_alias("SUSHI_TARGET_RAM_MB", "WATCHDOG_SOFT_MB", str(DEFAULT_TARGET_RAM_MB)),
            field_name="SUSHI_TARGET_RAM_MB",
        ),
        max_ram_mb=_parse_int(
            get_alias("SUSHI_MAX_RAM_MB", "WATCHDOG_HARD_MB", str(DEFAULT_MAX_RAM_MB)),
            field_name="SUSHI_MAX_RAM_MB",
        ),
        log_level=get("SUSHI_LOG_LEVEL", "INFO").upper(),
        host=get("SUSHI_HOST", DEFAULT_HOST),
        port=_parse_int(get("SUSHI_PORT", str(DEFAULT_PORT)), field_name="SUSHI_PORT"),
        app_secret=get("SUSHI_APP_SECRET", ""),
        local_auto_auth=_parse_bool(
            get("SUSHI_LOCAL_AUTO_AUTH", "true"),
            field_name="SUSHI_LOCAL_AUTO_AUTH",
        ),
        gemini_api_key=get_secret("GEMINI_API_KEY", "gemini", ""),
        gemini_api_key_2=get("GEMINI_API_KEY_2", ""),
        gemini_api_key_3=get("GEMINI_API_KEY_3", ""),
        primary_model=get("SUSHI_PRIMARY_MODEL", "gemini-3.8-flash"),
        reasoning_model=get("SUSHI_REASONING_MODEL", "gemini-2.5-pro"),
        voice_provider=get("SUSHI_VOICE_PROVIDER", "gemini").lower(),
        voice_model=get_alias("SUSHI_VOICE_MODEL", "SUSHI_LIVE_MODEL", "gemini-3.8-live"),
        planner_provider=get("SUSHI_PLANNER_PROVIDER", "agy").lower(),
        planner_model=get("SUSHI_PLANNER_MODEL", "gemini-4-hydrogen"),
        decision_provider=get("SUSHI_DECISION_PROVIDER", "local").lower(),
        decision_model=get("SUSHI_DECISION_MODEL", "heuristic"),
        agy_accounts=tuple(
            a.strip().lower()
            for a in get("SUSHI_AGY_ACCOUNTS", "acct1,acct2,acct3").split(",")
            if a.strip()
        )
        or ("acct1", "acct2", "acct3"),
        anthropic_api_key=get_secret("ANTHROPIC_API_KEY", "anthropic", ""),
        anthropic_model=get("SUSHI_ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        anthropic_base_url=get("SUSHI_ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip(
            "/"
        ),
        openai_api_key=get_secret("OPENAI_API_KEY", "openai", ""),
        openai_compat_base_url=get("SUSHI_OPENAI_COMPAT_BASE_URL", "").rstrip("/"),
        openai_compat_model=get("SUSHI_OPENAI_COMPAT_MODEL", "gpt-4.1-mini"),
        stt_model=get("SUSHI_STT_MODEL", "tiny.en"),
        ui_language=get("SUSHI_UI_LANGUAGE", "en").strip().lower() or "en",
        voice_language=get("SUSHI_VOICE_LANGUAGE", "en").strip().lower() or "en",
        groq_api_key=get_secret("GROQ_API_KEY", "groq", ""),
        groq_fast_model=get("SUSHI_GROQ_FAST_MODEL", "openai/gpt-oss-120b"),
        groq_critic_model=get("SUSHI_GROQ_CRITIC_MODEL", "qwen/qwen3.8-27b"),
        groq_stt_model=get("SUSHI_GROQ_STT_MODEL", "whisper-large-v3"),
        openrouter_api_key=get_secret("OPENROUTER_API_KEY", "openrouter", ""),
        openrouter_model=get("SUSHI_OPENROUTER_MODEL", "openrouter/free"),
        nvidia_nim_api_key=get_secret("NVIDIA_NIM_API_KEY", "nvidia_nim", ""),
        nvidia_nim_model=get("SUSHI_NVIDIA_NIM_MODEL", "qwen/qwen2.5-72b-instruct"),
        cloudflare_account_id=get("CLOUDFLARE_ACCOUNT_ID", ""),
        cloudflare_api_token=get("CLOUDFLARE_API_TOKEN", ""),
        cloudflare_model=get("SUSHI_CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct"),
        bedrock_enabled=_parse_bool(
            get("SUSHI_BEDROCK_ENABLED", "false"),
            field_name="SUSHI_BEDROCK_ENABLED",
        ),
        aws_bearer_token_bedrock=get("AWS_BEARER_TOKEN_BEDROCK", ""),
        bedrock_region=get_alias("SUSHI_BEDROCK_REGION", "AWS_REGION", ERGO_DEFAULT_REGION).lower(),
        ergo_model=get("SUSHI_ERGO_MODEL", ERGO_DEFAULT_MODEL),
        ergo_reasoning_effort=get(
            "SUSHI_ERGO_REASONING_EFFORT", ERGO_DEFAULT_REASONING_EFFORT
        ).lower(),
        ergo_max_tokens=_parse_int(
            get("SUSHI_ERGO_MAX_TOKENS", "8192"),
            field_name="SUSHI_ERGO_MAX_TOKENS",
        ),
        bedrock_daily_usd_cap=_parse_float(
            get("SUSHI_BEDROCK_DAILY_USD_CAP", "1.0"),
            field_name="SUSHI_BEDROCK_DAILY_USD_CAP",
        ),
        ntfy_server=get("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
        ntfy_topic=get("NTFY_TOPIC", ""),
        data_dir=Path(get("SUSHI_DATA_DIR", "data")),
        config_dir=Path(get("SUSHI_CONFIG_DIR", "config")),
        env_file=str(env_file) if env_file is not None else None,
        relay_url=get("SUSHI_RELAY_URL", "").rstrip("/"),
        relay_secret=get("SUSHI_RELAY_SECRET", ""),
        tailscale_hostname=get_alias(
            "SUSHI_TAILSCALE_HOSTNAME", "TAILSCALE_HOSTNAME", ""
        ).rstrip("/"),
        tailscale_allowed_users=tuple(
            u.strip().lower()
            for u in get("SUSHI_TAILSCALE_ALLOWED_USERS", "").split(",")
            if u.strip()
        ),
        relay_drain_interval_s=_parse_int(
            get("SUSHI_RELAY_DRAIN_INTERVAL_S", "30"),
            field_name="SUSHI_RELAY_DRAIN_INTERVAL_S",
        ),
        protected_prefixes=tuple(
            dict.fromkeys(
                [
                    *DEFAULT_PROTECTED_PREFIXES,
                    *(
                        p.strip()
                        for p in re.split(
                            r"[,;]",
                            get("SUSHI_PROTECTED_PREFIXES", ""),
                        )
                        if p.strip()
                    ),
                ]
            )
        ),
        skills_write_approval=_parse_bool(
            get("SUSHI_SKILLS_WRITE_APPROVAL", "true"),
            field_name="SUSHI_SKILLS_WRITE_APPROVAL",
        ),
        memory_write_approval=_parse_bool(
            get("SUSHI_MEMORY_WRITE_APPROVAL", "true"),
            field_name="SUSHI_MEMORY_WRITE_APPROVAL",
        ),
        max_verification_attempts=_parse_int(
            get("SUSHI_MAX_VERIFICATION_ATTEMPTS", "3"),
            field_name="SUSHI_MAX_VERIFICATION_ATTEMPTS",
        ),
        approval_ttl_s=_parse_float(
            get("SUSHI_APPROVAL_TTL_S", "120.0"),
            field_name="SUSHI_APPROVAL_TTL_S",
        ),
        max_tool_iterations=_parse_int(
            get("SUSHI_MAX_TOOL_ITERATIONS", "30"),
            field_name="SUSHI_MAX_TOOL_ITERATIONS",
        ),
        max_tool_calls_per_turn=_parse_int(
            get("SUSHI_MAX_TOOL_CALLS_PER_TURN", "60"),
            field_name="SUSHI_MAX_TOOL_CALLS_PER_TURN",
        ),
        max_consecutive_tool_failures=_parse_int(
            get("SUSHI_MAX_CONSECUTIVE_TOOL_FAILURES", "4"),
            field_name="SUSHI_MAX_CONSECUTIVE_TOOL_FAILURES",
        ),
        wake_enabled=_parse_bool(
            get("SUSHI_WAKE_ENABLED", "true"),
            field_name="SUSHI_WAKE_ENABLED",
        ),
        voice_backend=get_alias("SUSHI_VOICE_BACKEND", "VOICE_BACKEND", "wispr").lower(),
        wispr_hotkey=get_alias("SUSHI_WISPR_HOTKEY", "WISPR_HOTKEY", "ctrl+win+space"),
        handy_path=get("SUSHI_HANDY_PATH", ""),
        mic_device=get("SUSHI_MIC_DEVICE", ""),
        clap_peak_min=_parse_float(
            get("SUSHI_CLAP_PEAK_MIN", "0.08"),
            field_name="SUSHI_CLAP_PEAK_MIN",
        ),
        clap_rms_ratio=_parse_float(
            get("SUSHI_CLAP_RMS_RATIO", "5.0"),
            field_name="SUSHI_CLAP_RMS_RATIO",
        ),
        clap_max_duration_ms=_parse_float(
            get("SUSHI_CLAP_MAX_DURATION_MS", "140.0"),
            field_name="SUSHI_CLAP_MAX_DURATION_MS",
        ),
        clap_min_gap_ms=_parse_float(
            get("SUSHI_CLAP_MIN_GAP_MS", "150.0"),
            field_name="SUSHI_CLAP_MIN_GAP_MS",
        ),
        clap_max_gap_ms=_parse_float(
            get("SUSHI_CLAP_MAX_GAP_MS", "750.0"),
            field_name="SUSHI_CLAP_MAX_GAP_MS",
        ),
        clap_cooldown_s=_parse_float(
            get("SUSHI_CLAP_COOLDOWN_S", "2.0"),
            field_name="SUSHI_CLAP_COOLDOWN_S",
        ),
        browser_cdp_url=get_alias(
            "SUSHI_BROWSER_CDP_URL", "BROWSER_CDP_URL", "http://127.0.0.1:9222"
        ).rstrip("/"),
        bridge_idle_ttl_s=_parse_int(
            get("SUSHI_BRIDGE_IDLE_TTL_S", "60"),
            field_name="SUSHI_BRIDGE_IDLE_TTL_S",
        ),
        agy_backend=get("SUSHI_AGY_BACKEND", "cli").lower(),
        agy_bin=get_alias("SUSHI_AGY_BIN", "ANTIGRAVITY_CLI_PATH", "agy"),
        agy_timeout_s=_parse_int(
            get("SUSHI_AGY_TIMEOUT_S", "120"),
            field_name="SUSHI_AGY_TIMEOUT_S",
        ),
        agy_min_free_mb=_parse_int(
            get("SUSHI_AGY_MIN_FREE_MB", "150"),
            field_name="SUSHI_AGY_MIN_FREE_MB",
        ),
        agy_auth_mode=get("SUSHI_AGY_AUTH_MODE", "api_key").lower(),
        agy_model=get("SUSHI_AGY_MODEL", ""),
        agy_sandbox=_parse_bool(
            get("SUSHI_AGY_SANDBOX", "true"),
            field_name="SUSHI_AGY_SANDBOX",
        ),
        batch_timeout_s=_parse_float(
            get("SUSHI_BATCH_TIMEOUT_S", "900.0"),
            field_name="SUSHI_BATCH_TIMEOUT_S",
        ),
        vision_max_steps=_parse_int(
            get("SUSHI_VISION_MAX_STEPS", "5"),
            field_name="SUSHI_VISION_MAX_STEPS",
        ),
        amber_countdown_s=_parse_float(
            get("SUSHI_AMBER_COUNTDOWN_S", "3.0"),
            field_name="SUSHI_AMBER_COUNTDOWN_S",
        ),
        night_watch_lock_on_exit=_parse_bool(
            get("SUSHI_NIGHT_WATCH_LOCK_ON_EXIT", "true"),
            field_name="SUSHI_NIGHT_WATCH_LOCK_ON_EXIT",
        ),
        clipboard_watch_enabled=_parse_bool(
            get("SUSHI_CLIPBOARD_WATCH_ENABLED", "false"),
            field_name="SUSHI_CLIPBOARD_WATCH_ENABLED",
        ),
        disk_low_mb=_parse_int(
            get("SUSHI_DISK_LOW_MB", "1024"),
            field_name="SUSHI_DISK_LOW_MB",
        ),
        mcp_servers_path=get("SUSHI_MCP_SERVERS_PATH", ""),
        google_oauth_client_id=get("GOOGLE_OAUTH_CLIENT_ID", ""),
        canva_mcp_url=get("CANVA_MCP_URL", "").rstrip("/"),
        render_api_key=get_secret("RENDER_API_KEY", "render", ""),
        cron_enabled=_parse_bool(
            get("SUSHI_CRON_ENABLED", "true"),
            field_name="SUSHI_CRON_ENABLED",
        ),
        morning_brief_cron=get("SUSHI_MORNING_BRIEF_CRON", "30 8 * * *"),
        trigger_poll_interval_s=_parse_int(
            get("SUSHI_TRIGGER_POLL_INTERVAL_S", "180"),
            field_name="SUSHI_TRIGGER_POLL_INTERVAL_S",
        ),
        reply_buffer_minutes=_parse_int(
            get("SUSHI_REPLY_BUFFER_MINUTES", "7"),
            field_name="SUSHI_REPLY_BUFFER_MINUTES",
        ),
        local_trigger_secret=get_alias(
            "SUSHI_LOCAL_TRIGGER_SECRET", "SUSHI_LOCAL_WEBHOOK_SECRET", ""
        ),
        alert_escalation_s=_parse_float(
            get("SUSHI_ALERT_ESCALATION_S", "60.0"),
            field_name="SUSHI_ALERT_ESCALATION_S",
        ),
        twilio_account_sid=get("TWILIO_ACCOUNT_SID", ""),
        twilio_auth_token=get("TWILIO_AUTH_TOKEN", ""),
        twilio_from_number=get("TWILIO_FROM_NUMBER", ""),
        twilio_to_number=get("TWILIO_TO_NUMBER", ""),
        twilio_max_per_hour=_parse_int(
            get("SUSHI_TWILIO_MAX_PER_HOUR", "3"),
            field_name="SUSHI_TWILIO_MAX_PER_HOUR",
        ),
        twilio_max_per_day=_parse_int(
            get("SUSHI_TWILIO_MAX_PER_DAY", "10"),
            field_name="SUSHI_TWILIO_MAX_PER_DAY",
        ),
        callmebot_telegram_user=get("CALLMEBOT_TELEGRAM_USER", ""),
        public_base_url=get("SUSHI_PUBLIC_BASE_URL", "").rstrip("/"),
        privacy_guard_enabled=_parse_bool(
            get("SUSHI_PRIVACY_GUARD_ENABLED", "true"),
            field_name="SUSHI_PRIVACY_GUARD_ENABLED",
        ),
        privacy_allow_cf=_parse_bool(
            get("SUSHI_PRIVACY_ALLOW_CF", "false"),
            field_name="SUSHI_PRIVACY_ALLOW_CF",
        ),
        azure_foundry_endpoint=get("AZURE_FOUNDRY_ENDPOINT", "").rstrip("/"),
        azure_foundry_api_key=get("AZURE_FOUNDRY_API_KEY", ""),
        azure_foundry_model=get("AZURE_FOUNDRY_MODEL", "gpt-4o-mini"),
        ai_mode=get("SUSHI_AI_MODE", AiMode.FREE_ROUTER.value).lower(),
        ai_provider=get("SUSHI_AI_PROVIDER", "free_router").lower(),
        ai_model=get("SUSHI_AI_MODEL", ""),
        local_llm_backend=get("SUSHI_LOCAL_LLM_BACKEND", "ollama").lower(),
        local_llm_base_url=get("SUSHI_LOCAL_LLM_BASE_URL", DEFAULT_OLLAMA_BASE_URL).rstrip("/"),
        local_llm_model=get("SUSHI_LOCAL_LLM_MODEL", ""),
        own_server_base_url=get("SUSHI_OWN_SERVER_BASE_URL", "").rstrip("/"),
        own_server_model=get("SUSHI_OWN_SERVER_MODEL", ""),
        own_server_api_key=get_secret("SUSHI_OWN_SERVER_API_KEY", "own_server", ""),
        oauth_provider=get("SUSHI_OAUTH_PROVIDER", "chatgpt").lower(),
        oauth_access_token=get_secret("SUSHI_OAUTH_ACCESS_TOKEN", "chatgpt_oauth", ""),
        private_lock_local=_parse_bool(
            get("SUSHI_PRIVATE_LOCK_LOCAL", "false"),
            field_name="SUSHI_PRIVATE_LOCK_LOCAL",
        ),
        allow_cloud_fallback_from_local=_parse_bool(
            get("SUSHI_ALLOW_CLOUD_FALLBACK_FROM_LOCAL", "false"),
            field_name="SUSHI_ALLOW_CLOUD_FALLBACK_FROM_LOCAL",
        ),
        tray_enabled=_parse_bool(
            get("SUSHI_TRAY_ENABLED", "true"),
            field_name="SUSHI_TRAY_ENABLED",
        ),
        pill_hotkey=get("SUSHI_PILL_HOTKEY", "ctrl+alt+s"),
        pill_focus_hotkey=get("SUSHI_PILL_FOCUS_HOTKEY", "ctrl+alt+shift+p"),
        skydive_hotkey=get("SUSHI_SKYDIVE_HOTKEY", "ctrl+alt+v"),
        extension_id=get("SUSHI_EXTENSION_ID", ""),
        extension_origins=get("SUSHI_EXTENSION_ORIGINS", ""),
        wakeword_model=get("SUSHI_WAKEWORD_MODEL", "data/models/hey_sushi.onnx"),
        wakeword_threshold=_parse_float(
            get("SUSHI_WAKEWORD_THRESHOLD", "0.5"),
            field_name="SUSHI_WAKEWORD_THRESHOLD",
        ),
        wakeword_cooldown_s=_parse_float(
            get("SUSHI_WAKEWORD_COOLDOWN_S", "2.0"),
            field_name="SUSHI_WAKEWORD_COOLDOWN_S",
        ),
        speech_idle_ttl_s=_parse_float(
            get("SUSHI_SPEECH_IDLE_TTL_S", "75.0"),
            field_name="SUSHI_SPEECH_IDLE_TTL_S",
        ),
        tts_backend=get("SUSHI_TTS_BACKEND", "piper").lower(),
        piper_voice=get("SUSHI_PIPER_VOICE", "en_US-lessac-low"),
        phonon_quant=get("SUSHI_PHONON_QUANT", "q8_0"),
        phonon_voice=get("SUSHI_PHONON_VOICE", "default"),
        tts_cloud_provider=get("SUSHI_TTS_CLOUD_PROVIDER", "").lower(),
        tts_cloud_api_key=get("SUSHI_TTS_CLOUD_API_KEY", ""),
        tts_voice_id=get("SUSHI_VOICE_ID", ""),
        speak_text_replies=_parse_bool(
            get("SUSHI_SPEAK_TEXT_REPLIES", "true"),
            field_name="SUSHI_SPEAK_TEXT_REPLIES",
        ),
        style_profile_path=get("SUSHI_STYLE_PROFILE_PATH", ""),
        live_model=get("SUSHI_LIVE_MODEL", "gemini-3.8-live"),
        live_duplex=_parse_bool(
            get("SUSHI_LIVE_DUPLEX", "false"),
            field_name="SUSHI_LIVE_DUPLEX",
        ),
        live_screen_fps=_parse_float(
            get("SUSHI_LIVE_SCREEN_FPS", "1.0"),
            field_name="SUSHI_LIVE_SCREEN_FPS",
        ),
        action_speed=get("SUSHI_ACTION_SPEED", "normal").strip().lower(),
        response_speed=get("SUSHI_RESPONSE_SPEED", "balanced").strip().lower(),
        custom_instructions=get("SUSHI_CUSTOM_INSTRUCTIONS", "")[:1500],
        orchestra_max_attempts=_parse_int(
            get("SUSHI_ORCHESTRA_MAX_ATTEMPTS", "3"),
            field_name="SUSHI_ORCHESTRA_MAX_ATTEMPTS",
        ),
        orchestra_research_backend=get("SUSHI_ORCHESTRA_RESEARCH_BACKEND", "auto").lower(),
        inbox_enabled=_parse_bool(
            get("SUSHI_INBOX_ENABLED", "false"),
            field_name="SUSHI_INBOX_ENABLED",
        ),
        inbox_email=get("SUSHI_INBOX_EMAIL", ""),
        inbox_transport=get("SUSHI_INBOX_TRANSPORT", "auto").lower(),
        inbox_allowed_senders=get("SUSHI_INBOX_ALLOWED_SENDERS", ""),
        inbox_poll_interval_s=_parse_int(
            get("SUSHI_INBOX_POLL_INTERVAL_S", "180"),
            field_name="SUSHI_INBOX_POLL_INTERVAL_S",
        ),
        mailgun_api_key=get("MAILGUN_API_KEY", ""),
        mailgun_domain=get("MAILGUN_DOMAIN", ""),
        mailgun_webhook_signing_key=get("MAILGUN_WEBHOOK_SIGNING_KEY", ""),
        split_body_url=get("SUSHI_SPLIT_BODY_URL", "").rstrip("/"),
        split_secret=get_alias("SUSHI_SPLIT_SECRET", "SUSHI_SPLIT_SHARED_SECRET", ""),
        split_sqlite_retention_days=_parse_int(
            get("SUSHI_SPLIT_SQLITE_RETENTION_DAYS", "30"),
            field_name="SUSHI_SPLIT_SQLITE_RETENTION_DAYS",
        ),
        whatsapp_enabled=_parse_bool(
            get("SUSHI_WHATSAPP_ENABLED", "false"),
            field_name="SUSHI_WHATSAPP_ENABLED",
        ),
        whatsapp_route=get("SUSHI_WHATSAPP_ROUTE", "cloud_api").lower(),
        whatsapp_agent_platform_url=get("WHATSAPP_AGENT_PLATFORM_URL", "").rstrip("/"),
        whatsapp_agent_platform_token=get("WHATSAPP_AGENT_PLATFORM_TOKEN", ""),
        whatsapp_cloud_access_token=get("WHATSAPP_CLOUD_ACCESS_TOKEN", ""),
        whatsapp_phone_number_id=get("WHATSAPP_PHONE_NUMBER_ID", ""),
        whatsapp_business_account_id=get("WHATSAPP_BUSINESS_ACCOUNT_ID", ""),
        whatsapp_verify_token=get("WHATSAPP_VERIFY_TOKEN", ""),
        whatsapp_app_secret=get("WHATSAPP_APP_SECRET", ""),
        whatsapp_allowed_numbers=get("WHATSAPP_ALLOWED_NUMBERS", ""),
        gestures_enabled=_parse_bool(
            get("SUSHI_GESTURES_ENABLED", "false"),
            field_name="SUSHI_GESTURES_ENABLED",
        ),
        gestures_camera_index=_parse_int(
            get("SUSHI_GESTURES_CAMERA_INDEX", "0"),
            field_name="SUSHI_GESTURES_CAMERA_INDEX",
        ),
        gestures_fps=_parse_float(
            get("SUSHI_GESTURES_FPS", "9.0"),
            field_name="SUSHI_GESTURES_FPS",
        ),
        gestures_max_duration_s=_parse_float(
            get("SUSHI_GESTURES_MAX_DURATION_S", "180.0"),
            field_name="SUSHI_GESTURES_MAX_DURATION_S",
        ),
        spotify_tier=get_alias("SPOTIFY_TIER", "SUSHI_SPOTIFY_TIER", "auto").lower(),
        spotify_client_id=get_alias("SPOTIFY_CLIENT_ID", "SUSHI_SPOTIFY_CLIENT_ID", ""),
        spotify_client_secret=get_alias(
            "SPOTIFY_CLIENT_SECRET", "SUSHI_SPOTIFY_CLIENT_SECRET", ""
        ),
        spotify_refresh_token=get_alias(
            "SPOTIFY_REFRESH_TOKEN", "SUSHI_SPOTIFY_REFRESH_TOKEN", ""
        ),
        overflow_providers=_parse_overflow_providers(get("SUSHI_OVERFLOW_PROVIDERS", "")),
        overnight_digest_enabled=_parse_bool(
            get("SUSHI_OVERNIGHT_DIGEST_ENABLED", "false"),
            field_name="SUSHI_OVERNIGHT_DIGEST_ENABLED",
        ),
        overnight_max_todos=_parse_int(
            get("SUSHI_OVERNIGHT_MAX_TODOS", "5"),
            field_name="SUSHI_OVERNIGHT_MAX_TODOS",
        ),
        exclude_apps=merge_exclude_apps(get("SUSHI_EXCLUDE_APPS", "")),
        mcp_host=get("SUSHI_MCP_HOST", DEFAULT_MCP_HOST).strip() or DEFAULT_MCP_HOST,
        mcp_port=_parse_int(
            get("SUSHI_MCP_PORT", str(DEFAULT_MCP_PORT)),
            field_name="SUSHI_MCP_PORT",
        ),
        mcp_token=get("SUSHI_MCP_TOKEN", ""),
        mcp_allow_drive=_parse_bool(
            get("SUSHI_MCP_ALLOW_DRIVE", "false"),
            field_name="SUSHI_MCP_ALLOW_DRIVE",
        ),
    )
    cfg.validate()
    return cfg
