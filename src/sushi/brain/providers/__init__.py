"""Pluggable multi-provider adapters and role-based factory for Project Sushi."""

from __future__ import annotations

from typing import Literal

import httpx

from sushi.brain.providers.anthropic import AnthropicProvider
from sushi.brain.providers.base import (
    JsonCompletionResult,
    ModelProvider,
    ProviderAuthError,
    ProviderError,
    ProviderImage,
    ProviderMessage,
    ProviderOutputError,
    ProviderRateLimitError,
    ProviderStreamChunk,
    ProviderTelemetry,
)
from sushi.brain.providers.demo import DemoProvider
from sushi.brain.providers.gemini import AgyAccountSlot, GeminiProvider
from sushi.brain.providers.openai_compat import OpenAICompatProvider
from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import SushiConfig

BrainRole = Literal["voice", "planner", "decision"]


def build_provider_for_role(
    config: SushiConfig,
    role: BrainRole,
    *,
    keyring_store: CredentialKeyringStore | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> ModelProvider | None:
    """Instantiate the configured `ModelProvider` for `role` (`None` for local decision)."""
    store = keyring_store or CredentialKeyringStore()

    if role == "voice":
        provider_name = config.voice_provider.strip().lower()
        model_name = config.voice_model.strip()
    elif role == "planner":
        provider_name = config.planner_provider.strip().lower()
        model_name = config.planner_model.strip()
    elif role == "decision":
        provider_name = config.decision_provider.strip().lower()
        model_name = config.decision_model.strip()
    else:
        raise ValueError(f"Unsupported brain role '{role}'.")

    if provider_name == "local":
        if role != "decision":
            raise ValueError("Provider 'local' heuristic is only valid for decision role.")
        return None

    if provider_name == "demo":
        return DemoProvider(model=model_name)

    if provider_name in {"gemini", "agy"}:
        is_agy = provider_name == "agy"
        env_keys: tuple[str, ...] = (
            ()
            if is_agy
            else tuple(
                k.strip()
                for k in (config.gemini_api_key, config.gemini_api_key_2, config.gemini_api_key_3)
                if k and k.strip()
            )
        )
        return GeminiProvider(
            model=model_name,
            api_keys=env_keys,
            account_names=config.agy_accounts,
            keyring_store=None if is_agy else store,
            http_client=http_client,
            use_agy_cli=is_agy,
            use_agy_profiles=is_agy,
            agy_bin=config.agy_bin,
        )

    if provider_name == "anthropic":
        api_key = store.resolve_api_key("anthropic", env_value=config.anthropic_api_key)
        return AnthropicProvider(
            model=model_name or config.anthropic_model,
            api_key=api_key,
            base_url=config.anthropic_base_url,
            http_client=http_client,
        )

    if provider_name in {"openai", "openrouter", "ollama", "lmstudio", "openai_compat"}:
        env_key = (
            config.openrouter_api_key
            if provider_name == "openrouter"
            else config.openai_api_key
        )
        api_key = store.resolve_api_key(provider_name, env_value=env_key)
        if not api_key and provider_name == "openai_compat":
            api_key = store.resolve_api_key("openai", env_value=config.openai_api_key)
        return OpenAICompatProvider(
            flavor=provider_name,
            model=model_name or config.openai_compat_model,
            base_url=config.openai_compat_base_url,
            api_key=api_key,
            http_client=http_client,
        )

    raise ValueError(f"Unsupported brain provider '{provider_name}' for role '{role}'.")


__all__ = [
    "AgyAccountSlot",
    "AnthropicProvider",
    "BrainRole",
    "DemoProvider",
    "GeminiProvider",
    "JsonCompletionResult",
    "ModelProvider",
    "OpenAICompatProvider",
    "ProviderAuthError",
    "ProviderError",
    "ProviderImage",
    "ProviderMessage",
    "ProviderOutputError",
    "ProviderRateLimitError",
    "ProviderStreamChunk",
    "ProviderTelemetry",
    "build_provider_for_role",
]
