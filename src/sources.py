"""Official OpenRouter & LiteLLM feed normalizers, canonical matching, and catalog."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.models import (
    ALLOWED_FEED_ENDPOINTS,
    LITELLM_FEED_URL,
    OPENROUTER_FEED_URL,
    ModelPricingSignal,
    normalize_provider_slug,
    scrub_pii_text,
)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _safe_pos_int(val: Any) -> Optional[int]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return None
    return iv if iv > 0 else None


def _per_token_to_per_1m(val: Any) -> Tuple[Optional[float], bool]:
    """Convert USD-per-token scalar to USD-per-1M-tokens. Returns (usd_per_1m, is_negative_dynamic)."""
    num = _safe_float(val)
    if num is None:
        return None, False
    if num < 0.0:
        return None, True
    return round(num * 1_000_000.0, 6), False


def compute_blended_usd_per_1m(
    input_usd_per_1m: Optional[float],
    output_usd_per_1m: Optional[float],
) -> Optional[float]:
    """Compute standard 3:1 (75% input / 25% output) FinOps blended USD per 1M tokens."""
    if input_usd_per_1m is None and output_usd_per_1m is None:
        return None
    in_val = input_usd_per_1m if input_usd_per_1m is not None else 0.0
    out_val = output_usd_per_1m if output_usd_per_1m is not None else 0.0
    return round(0.75 * in_val + 0.25 * out_val, 6)


def _build_capabilities_dict(
    vision: bool,
    tool_calling: bool,
    structured_outputs: bool,
    reasoning: bool,
    prompt_caching: bool,
) -> Tuple[Dict[str, bool], int]:
    caps = {
        "vision": bool(vision),
        "tool_calling": bool(tool_calling),
        "structured_outputs": bool(structured_outputs),
        "reasoning": bool(reasoning),
        "prompt_caching": bool(prompt_caching),
    }
    count = sum(1 for v in caps.values() if v)
    return caps, count


def normalize_openrouter_models(payload: Mapping[str, Any]) -> List[ModelPricingSignal]:
    """Parse and normalize OpenRouter /api/v1/models JSON into ModelPricingSignal objects."""
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []

    signals: List[ModelPricingSignal] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        model_id = scrub_pii_text(str(item.get("id") or ""))
        if not model_id:
            continue

        raw_prefix = model_id.split("/", 1)[0] if "/" in model_id else "openrouter"
        provider = normalize_provider_slug(raw_prefix)
        rest = model_id.split("/", 1)[1] if "/" in model_id else model_id
        canonical_id = f"{provider}/{rest}".lower()

        display_name = scrub_pii_text(str(item.get("name") or model_id)) or model_id

        pricing = item.get("pricing") if isinstance(item.get("pricing"), Mapping) else {}
        in_per_1m, in_dyn = _per_token_to_per_1m(pricing.get("prompt"))
        out_per_1m, out_dyn = _per_token_to_per_1m(pricing.get("completion"))
        cache_read_1m, _ = _per_token_to_per_1m(pricing.get("input_cache_read"))

        is_dynamic = in_dyn or out_dyn or (in_per_1m is None and out_per_1m is None)
        is_free = (
            not is_dynamic
            and in_per_1m is not None
            and out_per_1m is not None
            and in_per_1m == 0.0
            and out_per_1m == 0.0
        )
        blended = (
            None if is_dynamic else compute_blended_usd_per_1m(in_per_1m, out_per_1m)
        )

        top_provider = (
            item.get("top_provider")
            if isinstance(item.get("top_provider"), Mapping)
            else {}
        )
        context_window = _safe_pos_int(
            item.get("context_length") or top_provider.get("context_length")
        )
        max_output_tokens = _safe_pos_int(top_provider.get("max_completion_tokens"))

        arch = (
            item.get("architecture")
            if isinstance(item.get("architecture"), Mapping)
            else {}
        )
        in_mods = [
            str(m).strip().lower()
            for m in (arch.get("input_modalities") or ["text"])
            if str(m).strip()
        ]
        out_mods = [
            str(m).strip().lower()
            for m in (arch.get("output_modalities") or ["text"])
            if str(m).strip()
        ]

        if out_mods == ["image"]:
            mode = "image_generation"
        elif out_mods == ["audio"]:
            mode = "audio_speech"
        else:
            mode = "chat"

        params = {
            str(p).strip().lower()
            for p in (item.get("supported_parameters") or [])
            if str(p).strip()
        }

        supports_vision = "image" in in_mods
        supports_tool_calling = bool(params & {"tools", "tool_choice", "parallel_tool_calls"})
        supports_structured_outputs = bool(params & {"structured_outputs", "response_format"})
        supports_reasoning = bool(
            params & {"reasoning", "include_reasoning", "reasoning_effort"}
        )
        supports_prompt_caching = cache_read_1m is not None or (
            pricing.get("input_cache_write") is not None
        )

        caps, cap_count = _build_capabilities_dict(
            vision=supports_vision,
            tool_calling=supports_tool_calling,
            structured_outputs=supports_structured_outputs,
            reasoning=supports_reasoning,
            prompt_caching=supports_prompt_caching,
        )

        is_open_weight = (
            bool(item.get("is_open_weight"))
            if item.get("is_open_weight") is not None
            else None
        )
        exp_raw = item.get("expiration_date")
        deprecation_date = scrub_pii_text(str(exp_raw)) if exp_raw else None

        signals.append(
            ModelPricingSignal(
                model_id=model_id,
                canonical_id=canonical_id,
                display_name=display_name,
                provider=provider,
                mode=mode,
                source_feeds=["openrouter"],
                source_feeds_label="openrouter",
                openrouter_id=model_id,
                litellm_id=None,
                input_usd_per_1m=in_per_1m,
                output_usd_per_1m=out_per_1m,
                blended_usd_per_1m=blended,
                cache_read_usd_per_1m=cache_read_1m,
                is_free=is_free,
                is_dynamic_pricing=is_dynamic,
                context_window=context_window,
                max_output_tokens=max_output_tokens,
                supports_vision=supports_vision,
                supports_tool_calling=supports_tool_calling,
                supports_structured_outputs=supports_structured_outputs,
                supports_reasoning=supports_reasoning,
                supports_prompt_caching=supports_prompt_caching,
                capability_count=cap_count,
                capabilities=caps,
                input_modalities=in_mods,
                output_modalities=out_mods,
                is_open_weight=is_open_weight,
                deprecation_date=deprecation_date,
                openrouter_blended_usd_per_1m=blended,
                litellm_blended_usd_per_1m=None,
                source_url=OPENROUTER_FEED_URL,
            )
        )

    return signals


def normalize_litellm_models(payload: Mapping[str, Any]) -> List[ModelPricingSignal]:
    """Parse and normalize LiteLLM model_prices_and_context_window.json into ModelPricingSignal objects."""
    signals: List[ModelPricingSignal] = []

    for raw_key, entry in payload.items():
        if raw_key == "sample_spec" or not isinstance(entry, Mapping):
            continue
        model_id = scrub_pii_text(str(raw_key))
        if not model_id:
            continue

        raw_provider = entry.get("litellm_provider")
        if not raw_provider and "/" in model_id:
            raw_provider = model_id.split("/", 1)[0]
        provider = normalize_provider_slug(str(raw_provider or "unknown"))

        # Derive canonical_id for clean cross-feed matching against OpenRouter
        if model_id.lower().startswith("openrouter/"):
            stripped = model_id[len("openrouter/") :]
            if "/" in stripped:
                sub_p, sub_rest = stripped.split("/", 1)
                canonical_id = f"{normalize_provider_slug(sub_p)}/{sub_rest}".lower()
            else:
                canonical_id = stripped.lower()
        elif "/" in model_id:
            sub_p, sub_rest = model_id.split("/", 1)
            canonical_id = f"{normalize_provider_slug(sub_p)}/{sub_rest}".lower()
        else:
            canonical_id = f"{provider}/{model_id}".lower()

        in_per_1m, in_dyn = _per_token_to_per_1m(entry.get("input_cost_per_token"))
        out_per_1m, out_dyn = _per_token_to_per_1m(entry.get("output_cost_per_token"))
        cache_read_1m, _ = _per_token_to_per_1m(
            entry.get("cache_read_input_token_cost")
            if entry.get("cache_read_input_token_cost") is not None
            else entry.get("input_cost_per_token_cache_hit")
        )

        is_dynamic = in_dyn or out_dyn or (in_per_1m is None and out_per_1m is None)
        is_free = (
            not is_dynamic
            and in_per_1m is not None
            and out_per_1m is not None
            and in_per_1m == 0.0
            and out_per_1m == 0.0
        )
        blended = (
            None if is_dynamic else compute_blended_usd_per_1m(in_per_1m, out_per_1m)
        )

        context_window = _safe_pos_int(
            entry.get("max_input_tokens") or entry.get("max_tokens")
        )
        max_output_tokens = _safe_pos_int(entry.get("max_output_tokens"))
        mode = str(entry.get("mode") or "chat").strip().lower() or "chat"

        in_mods = [
            str(m).strip().lower()
            for m in (entry.get("supported_modalities") or ["text"])
            if str(m).strip()
        ]
        out_mods = [
            str(m).strip().lower()
            for m in (entry.get("supported_output_modalities") or ["text"])
            if str(m).strip()
        ]

        supports_vision = bool(
            entry.get("supports_vision")
            or entry.get("supports_image_input")
            or ("image" in in_mods)
        )
        if supports_vision and "image" not in in_mods:
            in_mods.append("image")

        supports_tool_calling = bool(
            entry.get("supports_function_calling")
            or entry.get("supports_tool_choice")
            or entry.get("supports_parallel_function_calling")
        )
        supports_structured_outputs = bool(
            entry.get("supports_response_schema")
            or entry.get("supports_native_structured_output")
            or entry.get("supports_bedrock_native_structured_output")
        )
        supports_reasoning = bool(
            entry.get("supports_reasoning")
            or (entry.get("output_cost_per_reasoning_token") is not None)
        )
        supports_prompt_caching = bool(
            entry.get("supports_prompt_caching") or (cache_read_1m is not None)
        )

        caps, cap_count = _build_capabilities_dict(
            vision=supports_vision,
            tool_calling=supports_tool_calling,
            structured_outputs=supports_structured_outputs,
            reasoning=supports_reasoning,
            prompt_caching=supports_prompt_caching,
        )

        dep_raw = entry.get("deprecation_date")
        deprecation_date = scrub_pii_text(str(dep_raw)) if dep_raw else None

        signals.append(
            ModelPricingSignal(
                model_id=model_id,
                canonical_id=canonical_id,
                display_name=model_id,
                provider=provider,
                mode=mode,
                source_feeds=["litellm"],
                source_feeds_label="litellm",
                openrouter_id=None,
                litellm_id=model_id,
                input_usd_per_1m=in_per_1m,
                output_usd_per_1m=out_per_1m,
                blended_usd_per_1m=blended,
                cache_read_usd_per_1m=cache_read_1m,
                is_free=is_free,
                is_dynamic_pricing=is_dynamic,
                context_window=context_window,
                max_output_tokens=max_output_tokens,
                supports_vision=supports_vision,
                supports_tool_calling=supports_tool_calling,
                supports_structured_outputs=supports_structured_outputs,
                supports_reasoning=supports_reasoning,
                supports_prompt_caching=supports_prompt_caching,
                capability_count=cap_count,
                capabilities=caps,
                input_modalities=in_mods,
                output_modalities=out_mods,
                is_open_weight=None,
                deprecation_date=deprecation_date,
                openrouter_blended_usd_per_1m=None,
                litellm_blended_usd_per_1m=blended,
                source_url=LITELLM_FEED_URL,
            )
        )

    return signals


def _calc_discrepancy_pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    if a == 0.0 and b == 0.0:
        return 0.0
    base = min(abs(a), abs(b))
    if base <= 0.0:
        return 100.0
    return round(abs(a - b) / base * 100.0, 2)


def merge_canonical_signals(
    openrouter_signals: List[ModelPricingSignal],
    litellm_signals: List[ModelPricingSignal],
) -> List[ModelPricingSignal]:
    """Merge OpenRouter and LiteLLM records sharing canonical_id, computing price discrepancies."""
    by_canonical: Dict[str, ModelPricingSignal] = {}

    for sig in openrouter_signals:
        by_canonical[sig.canonical_id] = sig

    # Prefer direct LiteLLM entries over LiteLLM openrouter/ mirrors when merging
    ordered_litellm = sorted(
        litellm_signals,
        key=lambda s: (1 if s.model_id.lower().startswith("openrouter/") else 0, s.model_id),
    )

    for lit in ordered_litellm:
        existing = by_canonical.get(lit.canonical_id)
        if existing is None:
            by_canonical[lit.canonical_id] = lit
            continue

        # Merge LiteLLM metadata into existing canonical record
        is_mirror = lit.model_id.lower().startswith("openrouter/")
        if "litellm" not in existing.source_feeds:
            existing.source_feeds.append("litellm")
            existing.source_feeds_label = "+".join(existing.source_feeds)
        if existing.litellm_id is None or (
            existing.litellm_id.lower().startswith("openrouter/") and not is_mirror
        ):
            existing.litellm_id = lit.litellm_id

        # Only compare non-mirror LiteLLM price against OpenRouter price if not already set
        if not is_mirror and lit.litellm_blended_usd_per_1m is not None:
            existing.litellm_blended_usd_per_1m = lit.litellm_blended_usd_per_1m
        elif existing.litellm_blended_usd_per_1m is None:
            existing.litellm_blended_usd_per_1m = lit.litellm_blended_usd_per_1m

        if existing.is_dynamic_pricing and not lit.is_dynamic_pricing:
            existing.input_usd_per_1m = lit.input_usd_per_1m
            existing.output_usd_per_1m = lit.output_usd_per_1m
            existing.blended_usd_per_1m = lit.blended_usd_per_1m
            existing.is_dynamic_pricing = False
            existing.is_free = lit.is_free

        if existing.cache_read_usd_per_1m is None and lit.cache_read_usd_per_1m is not None:
            existing.cache_read_usd_per_1m = lit.cache_read_usd_per_1m

        if existing.context_window is None and lit.context_window is not None:
            existing.context_window = lit.context_window
        elif (
            existing.context_window is not None
            and lit.context_window is not None
            and lit.context_window > existing.context_window
        ):
            existing.context_window = lit.context_window

        if existing.max_output_tokens is None and lit.max_output_tokens is not None:
            existing.max_output_tokens = lit.max_output_tokens
        elif (
            existing.max_output_tokens is not None
            and lit.max_output_tokens is not None
            and lit.max_output_tokens > existing.max_output_tokens
        ):
            existing.max_output_tokens = lit.max_output_tokens

        if existing.deprecation_date is None and lit.deprecation_date is not None:
            existing.deprecation_date = lit.deprecation_date

        existing.supports_vision = existing.supports_vision or lit.supports_vision
        existing.supports_tool_calling = (
            existing.supports_tool_calling or lit.supports_tool_calling
        )
        existing.supports_structured_outputs = (
            existing.supports_structured_outputs or lit.supports_structured_outputs
        )
        existing.supports_reasoning = existing.supports_reasoning or lit.supports_reasoning
        existing.supports_prompt_caching = (
            existing.supports_prompt_caching or lit.supports_prompt_caching
        )
        caps, cap_count = _build_capabilities_dict(
            vision=existing.supports_vision,
            tool_calling=existing.supports_tool_calling,
            structured_outputs=existing.supports_structured_outputs,
            reasoning=existing.supports_reasoning,
            prompt_caching=existing.supports_prompt_caching,
        )
        existing.capabilities = caps
        existing.capability_count = cap_count
        existing.feed_price_discrepancy_pct = _calc_discrepancy_pct(
            existing.openrouter_blended_usd_per_1m,
            existing.litellm_blended_usd_per_1m,
        )

    return list(by_canonical.values())


def get_supported_sources_catalog() -> Dict[str, Any]:
    """Return metadata describing allowlisted official pricing feeds, scoring, and compliance."""
    return {
        "official_feeds": [
            {
                "id": "openrouter",
                "name": "OpenRouter Public Models Directory",
                "url": OPENROUTER_FEED_URL,
                "auth_required": False,
            },
            {
                "id": "litellm",
                "name": "LiteLLM Model Prices & Context Window Registry",
                "url": LITELLM_FEED_URL,
                "auth_required": False,
            },
        ],
        "ssrf_allowlist": dict(ALLOWED_FEED_ENDPOINTS),
        "compliance_controls": {
            "dns_pinned_https_ssrf_allowlist": True,
            "strict_exact_endpoint_allowlist_only": True,
            "max_response_bytes": 32 * 1024 * 1024,
            "zero_pii_scrubbing": True,
            "graceful_no_bypass_on_block": True,
        },
        "finops_scoring_pillars": {
            "cost_efficiency_pts": 45,
            "context_and_output_headroom_pts": 25,
            "capability_breadth_pts": 20,
            "cross_feed_verification_and_completeness_pts": 10,
        },
        "default_monthly_workload_profile": {
            "monthly_calls": 10000,
            "avg_input_tokens_per_call": 2000,
            "avg_output_tokens_per_call": 500,
            "monthly_input_tokens": 20_000_000,
            "monthly_output_tokens": 5_000_000,
        },
    }
