"""Model catalog: normalize models from every source and rank them per routing tier.

Terminology
-----------
* **source**  – where we *call* the model: ``openrouter``, ``tinfoil``, ``ollama``, or a
  custom OpenAI-compatible provider id. Each source has its own client and key
  (see ``inference.build_client`` and ``llm_providers``).
* **vendor**  – who *made* the model (``anthropic``, ``google``…). Stored as ``provider``
  for backwards compatibility with existing cache files and API consumers.
* **variant** – OpenRouter id suffix (``vendor/model:variant``) that changes how a model
  is served. Some variants cannot serve interactive chat and must never be routed.

This is the only place that decides which model auto-routing picks. Everything is pure
(no I/O) so it can be tested against a catalog snapshot.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Variants and aliases (from OpenRouter's catalog)
# ---------------------------------------------------------------------------

VARIANT_INFO: dict[str, str] = {
    "batch": "Async batch pricing, not for interactive use",
    "free": "Free tier: rate-limited, prompts may be logged",
    "tee": "Runs in a trusted execution environment",
    "extended": "Extended context",
    "thinking": "Always-on thinking",
    "nitro": "Throughput-optimised hosts",
    "floor": "Lowest-price hosts",
    "online": "Web search enabled",
}
NON_INTERACTIVE_VARIANTS = frozenset({"batch", "free"})

# Vendors whose "models" are routers over other models (openrouter/auto, …). We do our
# own routing, so stacking another router on top makes behaviour unpredictable.
META_ROUTER_VENDORS = frozenset({"openrouter"})

DEFAULT_PREFERRED_VENDORS = frozenset({"anthropic", "openai", "google"})

# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

# Agent traffic is input-heavy (system prompt + context + tool results), so weight
# input 3:1 over output rather than taking a plain average.
INPUT_WEIGHT = 3
OUTPUT_WEIGHT = 1

# Bands on blended $/1M tokens, set from the OpenRouter catalog distribution
# (tool-capable models, Dec 2026: p25 ≈ $0.23, median ≈ $0.85, p75 ≈ $3, p90 ≈ $8).
COST_BANDS: list[tuple[float, str]] = [
    (0.5, "cheap"),
    (3.0, "moderate"),
    (12.0, "expensive"),
]


def blended_per_m(prompt_cost: float, completion_cost: float) -> float:
    """Blended $ per 1M tokens from per-token prices."""
    per_token = (INPUT_WEIGHT * prompt_cost + OUTPUT_WEIGHT * completion_cost) / (
        INPUT_WEIGHT + OUTPUT_WEIGHT
    )
    return per_token * 1_000_000


def cost_tier_for(blended: float) -> str:
    if blended <= 0:
        return "free"
    for ceiling, name in COST_BANDS:
        if blended < ceiling:
            return name
    return "premium"


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def _source_for(m: dict[str, Any]) -> str:
    from .inference import catalog_source

    return catalog_source(m)


def _variant_for(model_id: str, source: str) -> str:
    if source != "openrouter" or ":" not in model_id:
        return ""
    suffix = model_id.rsplit(":", 1)[1]
    return suffix if suffix in VARIANT_INFO else ""


def normalize_model(m: dict[str, Any]) -> dict[str, Any]:
    """Return an enriched copy of a catalog entry. Idempotent.

    Works on freshly fetched entries and on older cache files that predate the
    source/variant/pricing fields, so no forced refresh is needed after upgrade.
    """
    out = dict(m)
    model_id = str(out.get("id") or "")
    vendor = str(out.get("provider") or "")
    source = _source_for(out)
    variant = _variant_for(model_id, source)
    alias = vendor.startswith("~")  # OpenRouter "latest" aliases duplicate a real id

    prompt_cost = float(out.get("prompt_cost") or 0)
    completion_cost = float(out.get("completion_cost") or 0)
    if source == "ollama" or out.get("price_known") is False:
        price_known = False
    elif source in ("openrouter", "tinfoil"):
        price_known = True
    else:
        # Custom providers rarely publish prices; zero means "unknown", not "free".
        price_known = bool(prompt_cost or completion_cost)
    blended = blended_per_m(prompt_cost, completion_cost) if price_known else 0.0

    if source == "ollama":
        tier = "local"
    elif not price_known:
        tier = "unknown"
    else:
        tier = cost_tier_for(blended)

    text_output = out.get("text_output", True) is not False
    interactive = (
        bool(model_id)
        and variant not in NON_INTERACTIVE_VARIANTS
        and vendor not in META_ROUTER_VENDORS
        and text_output
    )
    private = source in ("ollama", "tinfoil") or variant == "tee"

    tags: list[str] = [tier]
    if private:
        tags.append("private")
    if out.get("has_reasoning"):
        tags.append("reasoning")
    if out.get("has_tools"):
        tags.append("tools")
    if out.get("has_vision"):
        tags.append("vision")
    if (out.get("context_length") or 0) >= 200_000:
        tags.append("long-context")
    if variant and variant != "tee":
        tags.append(variant)

    out.update(
        {
            "source": source,
            "vendor": vendor,
            "variant": variant,
            "alias": alias,
            "price_known": price_known,
            "input_per_m": round(prompt_cost * 1_000_000, 4),
            "output_per_m": round(completion_cost * 1_000_000, 4),
            "blended_per_m": round(blended, 4),
            "cost_tier": tier,
            "interactive": interactive,
            "private": private,
            "created": int(out.get("created") or 0),
            "tags": tags,
            "tag_str": "  ".join(f"[{t}]" for t in tags),
        }
    )
    return out


def normalize_models(models: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [normalize_model(m) for m in models if m.get("id")]


# ---------------------------------------------------------------------------
# Tier profiles & ranking
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TierProfile:
    tier: str
    label: str
    examples: str
    max_blended: float      # $ / 1M blended tokens
    min_context: int
    require_reasoning: bool
    prefer: str             # "cheap" → cheapest first, "capable" → strongest in budget

    def criteria(self) -> str:
        parts = ["tool calling", f"≤ ${self.max_blended:g}/M", f"≥ {self.min_context // 1000}K context"]
        if self.require_reasoning:
            parts.insert(1, "reasoning")
        return " · ".join(parts)


# The orchestrator always needs tool calling. Budgets grow with tier. "Capable" tiers
# take the most expensive model in budget as a proxy for strength (sources publish no
# benchmark data), capped so we never land on $100+/M "pro" SKUs.
TIER_PROFILES: dict[str, TierProfile] = {
    "trivial": TierProfile("trivial", "Trivial", "UI nav, toggles, show tabs", 0.5, 32_000, False, "cheap"),
    "simple": TierProfile("simple", "Simple", "Select project, stop process", 1.5, 64_000, False, "cheap"),
    "complex": TierProfile("complex", "Complex", "Create project, spawn agent", 6.0, 128_000, False, "capable"),
    "reasoning": TierProfile("reasoning", "Reasoning", "Explain, debug, compare", 20.0, 128_000, True, "capable"),
}

# Models this much older than the newest model in the catalog count as stale when
# release dates are known (OpenRouter `created`).
STALE_AFTER_SECONDS = 540 * 24 * 3600  # ~18 months


def ineligible_reason(m: dict[str, Any], tier: str) -> str | None:
    """Why a (normalized) model can't serve this tier, or None if it can."""
    p = TIER_PROFILES.get(tier, TIER_PROFILES["complex"])
    if not m.get("interactive"):
        return VARIANT_INFO.get(m.get("variant", ""), "not an interactive chat model")
    if m.get("alias"):
        return "alias of another catalog entry"
    if m.get("has_tools") is False:
        return "no tool calling"
    if p.require_reasoning and m.get("has_reasoning") is False:
        return "no reasoning support"
    ctx = m.get("context_length") or 0
    if ctx and ctx < p.min_context:
        return f"context below {p.min_context // 1000}K"
    if m.get("price_known"):
        price = m.get("blended_per_m", 0)
        if price <= 0:
            return "free models are unreliable for routing"
        if price > p.max_blended:
            return f"over ${p.max_blended:g}/M budget"
    return None


def rank_models(
    models: list[dict[str, Any]],
    tier: str,
    *,
    preferred_vendors: Iterable[str] = DEFAULT_PREFERRED_VENDORS,
) -> list[dict[str, Any]]:
    """Rank models for a tier, best first.

    Callers scope ``models`` to one source first: the orchestrator holds one client,
    so auto-routing never crosses providers. When nothing meets the tier's criteria
    we relax (drop the reasoning requirement, then the budget/context) rather than
    returning nothing, as long as the model can chat and call tools.
    """
    profile = TIER_PROFILES.get(tier, TIER_PROFILES["complex"])
    preferred = frozenset(preferred_vendors)
    pool = [m if "interactive" in m else normalize_model(m) for m in models]

    candidates = [m for m in pool if ineligible_reason(m, tier) is None]
    if not candidates and profile.require_reasoning:
        candidates = [m for m in pool if ineligible_reason(m, "complex") is None]
    if not candidates:
        candidates = [
            m for m in pool
            if m.get("interactive") and not m.get("alias") and m.get("has_tools") is not False
        ]

    newest = max((m.get("created") or 0 for m in candidates), default=0)

    def key(m: dict[str, Any]):
        created = m.get("created") or 0
        stale = bool(newest and created and newest - created > STALE_AFTER_SECONDS)
        vendor_rank = 0 if m.get("vendor") in preferred else 1
        unpriced = not m.get("price_known")
        price = m.get("blended_per_m", 0)
        variant = 1 if m.get("variant") else 0
        if profile.prefer == "cheap":
            return (stale, unpriced, vendor_rank, price, variant, -created)
        return (
            stale, unpriced, vendor_rank, -price,
            0 if m.get("has_reasoning") else 1, variant, -created,
        )

    return sorted(candidates, key=key)


def explain_pick(m: dict[str, Any], tier: str, preferred_vendors: Iterable[str] = DEFAULT_PREFERRED_VENDORS) -> str:
    profile = TIER_PROFILES.get(tier, TIER_PROFILES["complex"])
    if ineligible_reason(m, tier) is not None:
        return "closest fit: nothing in this provider meets the tier criteria"
    bits = []
    if m.get("vendor") in frozenset(preferred_vendors):
        bits.append("preferred vendor")
    if not m.get("price_known"):
        bits.append("price not published")
    else:
        bits.append("cheapest in budget" if profile.prefer == "cheap" else "strongest in budget")
    return ", ".join(bits)


def recommendations(
    models: list[dict[str, Any]],
    *,
    preferred_vendors: Iterable[str] = DEFAULT_PREFERRED_VENDORS,
    top_n: int = 3,
) -> dict[str, Any]:
    """Per-tier picks plus the criteria behind them, for the settings UI."""
    preferred = frozenset(preferred_vendors)
    pool = normalize_models(models)
    tiers: dict[str, Any] = {}
    for tier, profile in TIER_PROFILES.items():
        ranked = rank_models(pool, tier, preferred_vendors=preferred)
        tiers[tier] = {
            **asdict(profile),
            "criteria": profile.criteria(),
            "eligible_count": sum(1 for m in pool if ineligible_reason(m, tier) is None),
            "picks": [
                {"id": m["id"], "label": m.get("label", m["id"]), "reason": explain_pick(m, tier, preferred)}
                for m in ranked[:top_n]
            ],
        }
    return {"tiers": tiers, "variants": VARIANT_INFO}
