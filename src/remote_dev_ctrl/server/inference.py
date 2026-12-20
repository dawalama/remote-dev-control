"""Route a model id to the client that can actually call it.

Catalog ids from Tinfoil are prefixed ``tinfoil/`` so they never collide with an
OpenRouter id. The prefix is removed before the request is sent. Tinfoil calls
go through the Tinfoil SDK, which checks the enclave attestation before it
sends the prompt. The API key is read from the vault inside the process and is
never placed on a command line.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

TINFOIL_CATALOG_URL = "https://api.tinfoil.sh/api/config/models?paid=true"
_SKIP_TYPES = {"safety", "audio", "tts", "embedding", "decision", "document", "tool"}
_tinfoil_client: Any = None

# Used when Tinfoil is selected but its catalog has not been fetched yet.
TINFOIL_DEFAULT_MODEL = "tinfoil/deepseek-v4-1-flash-1214"


def _secret(name: str) -> str | None:
    try:
        from .vault import get_secret
        value = get_secret(name)
        if value:
            return value
    except Exception:
        logger.debug("Vault lookup failed for %s", name, exc_info=True)
    return os.getenv(name) or None


def canonical_provider(provider: str | None) -> str:
    """Map the stored orchestrator value onto a provider id."""
    if provider in (None, "", "cloud", "openrouter"):
        return "openrouter"
    return provider


def source_for_model(model_id: str | None) -> str:
    """Return the provider id that should serve this catalog id."""
    model = (model_id or "").strip()
    if "::" in model:
        return model.split("::", 1)[0]
    if model.startswith("tinfoil/"):
        return "tinfoil"
    if model.startswith("ollama/"):
        return "ollama"
    return "openrouter"


def catalog_source(model: dict) -> str:
    explicit = str(model.get("source") or "")
    if explicit in ("", "cloud"):
        return source_for_model(str(model.get("id") or ""))
    return explicit


def matches_llm_provider(model: dict, provider: str) -> bool:
    """True when a catalog row belongs to the orchestrator provider the user picked."""
    return catalog_source(model) == canonical_provider(provider)


def pin_on_provider(model_id: str | None, provider: str) -> str:
    """Return the pin when it belongs to the provider. Otherwise return empty."""
    pinned = (model_id or "").strip()
    if not pinned:
        return ""
    if matches_llm_provider({"id": pinned}, provider):
        return pinned
    return ""


def same_provider_models(model_id: str, catalog: list[dict], provider: str) -> list[str]:
    """Other model ids on the same provider. Never includes another host."""
    host = canonical_provider(provider)
    found: list[str] = []
    for row in catalog:
        mid = str(row.get("id") or "")
        if mid and mid != model_id and matches_llm_provider(row, host):
            found.append(mid)
    return found


def wire_model_id(model_id: str) -> str:
    """Return the id the upstream API expects."""
    model = (model_id or "").strip()
    if "::" in model:
        return model.split("::", 1)[1]
    if model.startswith("tinfoil/"):
        return model.split("/", 1)[1]
    return model


def classify_tinfoil_model(item: dict[str, Any]) -> dict[str, Any] | None:
    """Turn one public Tinfoil catalog record into the picker shape. None if it cannot chat with tools."""
    model_name = str(item.get("modelName") or "").strip()
    if not model_name or not item.get("toolCalling"):
        return None
    if item.get("type") in _SKIP_TYPES:
        return None
    endpoints = item.get("endpoints") or []
    if "/v1/chat/completions" not in endpoints and item.get("endpoint") != "/v1/chat/completions":
        return None

    pricing = item.get("pricing") or {}
    prompt_cost = float(pricing.get("inputTokenPricePer1M") or 0) / 1_000_000
    completion_cost = float(pricing.get("outputTokenPricePer1M") or 0) / 1_000_000
    context = int(item.get("contextWindowTokens") or 0)
    reasoning = bool((item.get("chatConfig") or {}).get("reasoningConfig"))
    vision = bool(item.get("multimodal"))
    label = str(item.get("name") or model_name)
    from .model_catalog import normalize_model

    return normalize_model({
        "id": f"tinfoil/{model_name}",
        "label": f"Tinfoil: {label}",
        "provider": "tinfoil",
        "source": "tinfoil",
        "context_length": context,
        "prompt_cost": prompt_cost,
        "completion_cost": completion_cost,
        "has_reasoning": reasoning,
        "has_tools": True,
        "has_vision": vision,
    })


def fetch_tinfoil_catalog() -> list[dict[str, Any]]:
    """Return chat models when a Tinfoil key is configured. Empty when it is not.

    The catalog document is public. The key is only a gate so the picker does
    not offer models this machine cannot call. The key is not sent on this request.
    """
    if not _secret("TINFOIL_API_KEY"):
        return []
    import httpx

    try:
        response = httpx.get(TINFOIL_CATALOG_URL, timeout=15)
        response.raise_for_status()
        payload = response.json()
    except Exception:
        logger.warning("Tinfoil catalog fetch failed")
        return []
    if not isinstance(payload, list):
        return []
    models = []
    for item in payload:
        if isinstance(item, dict):
            classified = classify_tinfoil_model(item)
            if classified:
                models.append(classified)
    return models


def tinfoil_client():
    """Attested Tinfoil client. Cached for the process."""
    global _tinfoil_client
    key = _secret("TINFOIL_API_KEY")
    if not key:
        raise RuntimeError(
            "TINFOIL_API_KEY is not configured. Set it with rdc config set-secret TINFOIL_API_KEY"
        )
    if _tinfoil_client is not None:
        return _tinfoil_client
    try:
        from tinfoil import create_client
    except ImportError as exc:
        raise RuntimeError(
            "The tinfoil package is not installed. Install it with: uv pip install tinfoil"
        ) from exc
    _tinfoil_client = create_client(api_key=key)
    return _tinfoil_client


def build_client(source: str):
    """OpenAI-compatible client for one source. Raises if that source has no key."""
    if source == "tinfoil":
        return tinfoil_client()
    from openai import OpenAI

    if source == "ollama":
        return OpenAI(api_key="ollama", base_url="http://localhost:11434/v1")

    if source not in ("openrouter", "cloud"):
        from .llm_providers import get_provider
        spec = get_provider(source)
        if spec and not spec.get("builtin"):
            secret_name = spec.get("secret_name")
            key = _secret(secret_name) if secret_name else None
            if secret_name and not key:
                raise RuntimeError(
                    f"{secret_name} is not configured. Set it with rdc config set-secret {secret_name}"
                )
            return OpenAI(api_key=key or "unused", base_url=spec.get("base_url"))

    openrouter_key = _secret("OPENROUTER_API_KEY")
    if openrouter_key:
        return OpenAI(api_key=openrouter_key, base_url="https://openrouter.ai/api/v1")
    openai_key = _secret("OPENAI_API_KEY")
    if openai_key:
        return OpenAI(api_key=openai_key)
    raise RuntimeError(
        "OPENROUTER_API_KEY or OPENAI_API_KEY is not configured. "
        "Set one with rdc config set-secret"
    )


def hosted_goal_blocker() -> str | None:
    """None when a hosted coding goal can authenticate."""
    if _secret("TINFOIL_API_KEY") or _secret("OPENROUTER_API_KEY") or _secret("OPENAI_API_KEY"):
        return None
    return (
        "Hosted model needs TINFOIL_API_KEY or OPENROUTER_API_KEY. "
        "Set one with rdc config set-secret."
    )


def resolve_hosted_model(explicit: str | None = None) -> str:
    """Model for a hosted goal: explicit, then a pinned orchestrator model, then a default."""
    chosen = (explicit or "").strip()
    if chosen:
        return chosen
    try:
        from .intent import load_nanobot_config
        cfg = load_nanobot_config()
        overrides = cfg.get("model_overrides") or {}
        for key in ("model_reasoning", "model_complex", "model_simple", "model_trivial"):
            pinned = str(overrides.get(key) or "").strip()
            if pinned:
                return pinned
        for key in ("model_mid", "model_fast"):
            pinned = str(cfg.get(key) or "").strip()
            if pinned:
                return pinned
    except Exception:
        logger.debug("Could not read pinned model for a hosted goal", exc_info=True)
    if _secret("TINFOIL_API_KEY"):
        return TINFOIL_DEFAULT_MODEL
    return "google/gemini-2.5-flash"
