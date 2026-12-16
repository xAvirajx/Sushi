"""Tests for typed configuration loading, security invariants, banned models, and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from sushi import main
from sushi.core.config import (
    BANNED_MODEL_PATTERNS,
    BannedModelError,
    ConfigError,
    SecurityPolicyError,
    SushiConfig,
    SushiMode,
    load_config,
    validate_model_allowed,
)


def test_default_config_values(tmp_path: Path) -> None:
    """Defaults match Constitution and ADR-004 when minimal env is provided."""
    cfg = load_config(env_file=tmp_path / "missing.env", environ={})
    assert isinstance(cfg, SushiConfig)
    assert cfg.mode == SushiMode.LOCAL
    assert cfg.target_ram_mb == 1024
    assert cfg.max_ram_mb == 1536
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8090
    assert cfg.primary_model == "gemini-3.8-flash"
    assert cfg.reasoning_model == "gemini-2.5-pro"
    assert cfg.groq_fast_model == "openai/gpt-oss-120b"
    assert cfg.groq_critic_model == "qwen/qwen3.8-27b"
    assert cfg.groq_stt_model == "whisper-large-v3"
    assert cfg.openrouter_model == "openrouter/free"
    assert cfg.skills_write_approval is True
    assert cfg.memory_write_approval is True
    assert cfg.max_verification_attempts == 3


@pytest.mark.parametrize("mode", ["local", "hybrid", "split"])
def test_valid_sushi_modes(tmp_path: Path, mode: str) -> None:
    """All three architectural SUSHI_MODE values parse cleanly."""
    env = {"SUSHI_MODE": mode}
    if mode == "hybrid":
        env["SUSHI_RELAY_SECRET"] = "test-relay-secret"
    cfg = load_config(env_file=tmp_path / "missing.env", environ=env)
    assert cfg.mode == SushiMode(mode)


def test_invalid_sushi_mode_raises(tmp_path: Path) -> None:
    """Unsupported SUSHI_MODE raises ConfigError."""
    with pytest.raises(ConfigError, match="SUSHI_MODE"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_MODE": "cloud_only"})


def test_ram_ceiling_enforcement(tmp_path: Path) -> None:
    """Exceeding the 1536 MiB (1.5 GiB) constitutional ceiling raises ConfigError."""
    with pytest.raises(ConfigError, match="1536"):
        load_config(env_file=tmp_path / "missing.env", environ={"SUSHI_MAX_RAM_MB": "6144"})

    with pytest.raises(ConfigError, match="SUSHI_TARGET_RAM_MB"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_TARGET_RAM_MB": "1200", "SUSHI_MAX_RAM_MB": "1100"},
        )


def test_cli_status_prints_summary(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`sushi status` prints active mode, bind address, and RAM bounds."""
    env_path = tmp_path / ".env"
    env_path.write_text("SUSHI_MODE=split\n", encoding="utf-8")
    exit_code = main(["status", "--env-file", str(env_path)])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "mode=split" in out
    assert "127.0.0.1:8090" in out


@pytest.mark.parametrize(
    "flag",
    ["SUSHI_SKILLS_WRITE_APPROVAL", "SUSHI_MEMORY_WRITE_APPROVAL"],
)
def test_locked_security_flags_cannot_be_disabled(tmp_path: Path, flag: str) -> None:
    """Hermes approval gates are permanently locked and reject false overrides."""
    with pytest.raises(SecurityPolicyError):
        load_config(env_file=tmp_path / "missing.env", environ={flag: "false"})


@pytest.mark.parametrize(
    "banned_value",
    [
        "github_models",
        "github-models/gpt-4o",
        "llama-3.3-70b-versatile",
        "groq/llama-3.3-70b-versatile",
        "gemini-2.0-flash",
        "models/gemini-2.0-flash-exp",
        "cerebras",
        "cerebras/llama3.1-70b",
        "mistral_free",
        "mistral-large-latest",
        "mistral-saba-24b",
        "codestral-latest",
        "ministral-8b-latest",
        "pixtral-12b-2409",
        "mistralai/mistral-7b-instruct:free",
        "github",
        "github/gpt-4o",
        "models.github.ai",
        "llama3.3-70b-versatile",
        "meta-llama/llama-3.3-70b-instruct",
        "gemini-2-flash",
    ],
)
def test_banned_models_rejected_at_runtime_and_startup(tmp_path: Path, banned_value: str) -> None:
    """Banned late-2026 models/providers raise BannedModelError on direct check and config load."""
    assert len(BANNED_MODEL_PATTERNS) >= 5
    with pytest.raises(BannedModelError):
        validate_model_allowed(banned_value)

    with pytest.raises(BannedModelError):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_PRIMARY_MODEL": banned_value},
        )


def test_validate_model_allowed_rejects_banned_provider() -> None:
    """Provider-level ban catches banned provider even with benign model name."""
    with pytest.raises(BannedModelError):
        validate_model_allowed("some-model", provider="cerebras")

    with pytest.raises(BannedModelError):
        validate_model_allowed("some-model", provider="github_models")

    with pytest.raises(BannedModelError):
        validate_model_allowed("open-mistral-7b", provider="mistral")


def test_loads_from_env_file_with_environ_override(tmp_path: Path) -> None:
    """Values load from .env file and explicit environ overrides file values."""
    env_path = tmp_path / ".env"
    env_path.write_text(
        "SUSHI_MODE=hybrid\n"
        "SUSHI_RELAY_SECRET=relay-from-file\n"
        "SUSHI_APP_SECRET=file-secret\n"
        "NTFY_TOPIC=topic-from-file\n",
        encoding="utf-8",
    )
    cfg = load_config(
        env_file=env_path,
        environ={"NTFY_TOPIC": "topic-from-env"},
    )
    assert cfg.mode == SushiMode.HYBRID
    assert cfg.relay_secret == "relay-from-file"
    assert cfg.app_secret == "file-secret"
    assert cfg.ntfy_topic == "topic-from-env"


def test_cli_start_invokes_server_runner_on_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`sushi start` parses args and invokes server runner bound to 127.0.0.1:8090."""
    captured: dict[str, object] = {}

    def fake_run_server(cfg: SushiConfig, *, host: str, port: int) -> int:
        captured["cfg"] = cfg
        captured["host"] = host
        captured["port"] = port
        return 0

    monkeypatch.setattr("sushi._run_server", fake_run_server)
    env_path = tmp_path / ".env"
    env_path.write_text("SUSHI_APP_SECRET=test-secret\n", encoding="utf-8")

    exit_code = main(["start", "--env-file", str(env_path)])
    assert exit_code == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8090
    assert isinstance(captured["cfg"], SushiConfig)
    assert captured["cfg"].app_secret == "test-secret"


def test_cli_rejects_non_loopback_bind_without_explicit_flag(tmp_path: Path) -> None:
    """Binding to 0.0.0.0 is blocked unless --allow-lan is explicitly passed."""
    env_path = tmp_path / ".env"
    env_path.write_text("SUSHI_APP_SECRET=test-secret\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        main(["start", "--host", "0.0.0.0", "--env-file", str(env_path)])
    assert exc_info.value.code != 0


def test_bedrock_ergo_disabled_by_default_and_validates_bounds(tmp_path: Path) -> None:
    """Ergo is opt-in (disabled by default) and enforces region, effort, cap, and token bounds."""
    cfg_default = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg_default.bedrock_enabled is False
    assert cfg_default.aws_bearer_token_bedrock == ""
    assert cfg_default.bedrock_region == "us-west-2"
    assert cfg_default.ergo_model == "global.amazon.ergo-1.0"
    assert cfg_default.ergo_reasoning_effort == "low"
    assert 8192 <= cfg_default.ergo_max_tokens <= 32_768
    assert cfg_default.bedrock_daily_usd_cap >= 0.0

    pyproject_text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert "boto3" not in pyproject_text.lower()

    cfg_india = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "SUSHI_BEDROCK_ENABLED": "true",
            "AWS_BEARER_TOKEN_BEDROCK": "tok-123",
            "SUSHI_BEDROCK_REGION": "ap-south-1",
            "SUSHI_ERGO_REASONING_EFFORT": "low",
            "SUSHI_ERGO_MAX_TOKENS": "16384",
            "SUSHI_BEDROCK_DAILY_USD_CAP": "0.50",
        },
    )
    assert cfg_india.bedrock_enabled is True
    assert cfg_india.bedrock_region == "ap-south-1"
    assert cfg_india.ergo_max_tokens == 16_384
    assert cfg_india.bedrock_daily_usd_cap == pytest.approx(0.50)

    with pytest.raises(ConfigError, match="32768"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_ERGO_MAX_TOKENS": "131072"},
        )

    with pytest.raises(ConfigError, match="8192"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_ERGO_MAX_TOKENS": "4096"},
        )

    with pytest.raises(ConfigError, match="SUSHI_BEDROCK_DAILY_USD_CAP"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"SUSHI_BEDROCK_DAILY_USD_CAP": "-0.1"},
        )

    for bad_effort in ("extreme", "none"):
        with pytest.raises(ConfigError, match="SUSHI_ERGO_REASONING_EFFORT"):
            load_config(
                env_file=tmp_path / "missing.env",
                environ={"SUSHI_ERGO_REASONING_EFFORT": bad_effort},
            )

    with pytest.raises(ConfigError, match="ergo_model"):
        SushiConfig(ergo_model="   ").validate()

