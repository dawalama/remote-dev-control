"""LLM providers the orchestrator can call.

OpenRouter, Tinfoil, and Ollama ship as builtins. Anything else is an
OpenAI-compatible endpoint the user adds: a base URL and a vault secret name.
The secret value is never stored in this file and never returned by the API.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
_SECRET_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,80}$")
_RESERVED = {"openrouter", "tinfoil", "ollama", "cloud"}

BUILTINS: list[dict[str, Any]] = [
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "kind": "gateway",
        "base_url": "https://openrouter.ai/api/v1",
        "secret_name": "OPENROUTER_API_KEY",
        "builtin": True,
    },
    {
        "id": "tinfoil",
        "label": "Tinfoil",
        "kind": "enclave",
        "base_url": None,
        "secret_name": "TINFOIL_API_KEY",
        "builtin": True,
    },
    {
        "id": "ollama",
        "label": "Ollama",
        "kind": "local",
        "base_url": "http://localhost:11434/v1",
        "secret_name": None,
        "builtin": True,
    },
]


def _path():
    from .config import get_rdc_home
    return get_rdc_home() / "llm_providers.json"


def _secret_configured(name: str | None) -> bool:
    if not name:
        return True
    try:
        from .vault import get_secret
        if get_secret(name):
            return True
    except Exception:
        logger.debug("Vault lookup failed for provider key %s", name, exc_info=True)
    import os
    return bool(os.getenv(name))


def _load_custom() -> list[dict[str, Any]]:
    path = _path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except Exception:
        logger.warning("Could not read llm provider registry")
        return []
    rows = data.get("custom") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("id")]


def _save_custom(rows: list[dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"custom": rows}, indent=2))


def list_providers() -> list[dict[str, Any]]:
    """Public provider records. No secret values."""
    custom = []
    for row in _load_custom():
        custom.append({
            "id": row["id"],
            "label": row.get("label") or row["id"],
            "kind": "openai",
            "base_url": row.get("base_url"),
            "secret_name": row.get("secret_name"),
            "builtin": False,
            "configured": _secret_configured(row.get("secret_name")),
        })
    builtins = [
        {**row, "configured": _secret_configured(row.get("secret_name"))}
        for row in BUILTINS
    ]
    return builtins + custom


def get_provider(provider_id: str) -> dict[str, Any] | None:
    wanted = "openrouter" if provider_id in ("", "cloud") else provider_id
    for row in list_providers():
        if row["id"] == wanted:
            return row
    return None


def add_provider(label: str, base_url: str, secret_name: str) -> dict[str, Any]:
    """Validate and store a custom OpenAI-compatible provider. Raises ValueError."""
    clean_label = (label or "").strip()
    if not clean_label or len(clean_label) > 60:
        raise ValueError("Give the provider a short name.")
    url = (base_url or "").strip().rstrip("/")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1"}
    if parsed.scheme not in {"https", "http"} or not host:
        raise ValueError("Base URL must be an http(s) address ending in /v1.")
    if parsed.scheme != "https" and not local:
        raise ValueError("Custom providers must use https, except on localhost.")
    secret = (secret_name or "").strip()
    if not _SECRET_RE.match(secret):
        raise ValueError("Secret name must look like GROQ_API_KEY.")

    slug = re.sub(r"[^a-z0-9]+", "-", clean_label.lower()).strip("-")[:32] or "provider"
    rows = _load_custom()
    taken = _RESERVED | {row["id"] for row in rows}
    candidate = slug
    n = 2
    while candidate in taken:
        candidate = f"{slug}-{n}"
        n += 1
    row = {
        "id": candidate,
        "label": clean_label,
        "base_url": url,
        "secret_name": secret,
    }
    rows.append(row)
    _save_custom(rows)
    return {
        **row,
        "kind": "openai",
        "builtin": False,
        "configured": _secret_configured(secret),
    }


def delete_provider(provider_id: str) -> None:
    if provider_id in _RESERVED:
        raise ValueError("Built-in providers stay installed.")
    rows = [row for row in _load_custom() if row.get("id") != provider_id]
    _save_custom(rows)


def fetch_custom_models() -> list[dict[str, Any]]:
    """List models for every custom provider that has a key. Failures stay empty."""
    import httpx

    models: list[dict[str, Any]] = []
    for row in _load_custom():
        secret = row.get("secret_name")
        key = None
        if secret:
            try:
                from .vault import get_secret
                key = get_secret(secret)
            except Exception:
                key = None
            if not key:
                import os
                key = os.getenv(secret)
            if not key:
                continue
        url = str(row.get("base_url") or "").rstrip("/") + "/models"
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            response = httpx.get(url, headers=headers, timeout=15)
            response.raise_for_status()
            payload = response.json()
        except Exception:
            logger.warning("Model list failed for provider %s", row.get("id"))
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            continue
        provider_id = str(row["id"])
        label = str(row.get("label") or provider_id)
        for item in data:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            upstream = str(item["id"])
            context = int(item.get("context_length") or 0)
            models.append({
                "id": f"{provider_id}::{upstream}",
                "label": f"{label}: {upstream}",
                "provider": provider_id,
                "source": provider_id,
                "tags": ["tools"],
                "cost_tier": "moderate",
                "context_length": context,
                "prompt_cost": 0,
                "completion_cost": 0,
                "price_known": False,
                "has_reasoning": False,
                "has_tools": True,
                "has_vision": False,
                "tag_str": "[tools]",
            })
    return models
