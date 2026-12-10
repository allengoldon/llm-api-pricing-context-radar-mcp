"""Deterministic FinOps value scoring, 10K-call workload cost estimation, and Markdown brief."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from src.models import (
    STANDARD_10K_CALLS,
    STANDARD_10K_INPUT_TOKENS_PER_CALL,
    STANDARD_10K_OUTPUT_TOKENS_PER_CALL,
    ModelPricingSignal,
    RadarConfig,
)


def estimate_workload_cost_usd(
    input_usd_per_1m: Optional[float],
    output_usd_per_1m: Optional[float],
    *,
    monthly_calls: int,
    avg_input_tokens_per_call: int,
    avg_output_tokens_per_call: int,
) -> Optional[float]:
    """Calculate exact monthly USD spend for a given call volume and token profile."""
    if input_usd_per_1m is None and output_usd_per_1m is None:
        return None
    in_price = input_usd_per_1m if input_usd_per_1m is not None else 0.0
    out_price = output_usd_per_1m if output_usd_per_1m is not None else 0.0
    total_in_tokens = monthly_calls * avg_input_tokens_per_call
    total_out_tokens = monthly_calls * avg_output_tokens_per_call
    cost = (total_in_tokens / 1_000_000.0) * in_price + (
        total_out_tokens / 1_000_000.0
    ) * out_price
    return round(cost, 4)


def score_model_signal(
    signal: ModelPricingSignal,
    config: RadarConfig,
) -> ModelPricingSignal:
    """Compute FinOps value score (0-100), tier, and monthly workload cost estimates."""
    signal.monthly_calls_assumed = config.monthly_calls
    signal.monthly_input_tokens_assumed = (
        config.monthly_calls * config.avg_input_tokens_per_call
    )
    signal.monthly_output_tokens_assumed = (
        config.monthly_calls * config.avg_output_tokens_per_call
    )

    if signal.is_dynamic_pricing or signal.blended_usd_per_1m is None:
        signal.estimated_monthly_workload_usd = None
        signal.estimated_10k_calls_standard_usd = None
        signal.finops_value_score = 0.0
        signal.finops_tier = "DYNAMIC_OR_UNPRICED"
        signal.score_breakdown = {
            "cost_efficiency": 0.0,
            "context_headroom": 0.0,
            "capability_breadth": 0.0,
            "data_verification": 0.0,
        }
        return signal

    signal.estimated_monthly_workload_usd = estimate_workload_cost_usd(
        signal.input_usd_per_1m,
        signal.output_usd_per_1m,
        monthly_calls=config.monthly_calls,
        avg_input_tokens_per_call=config.avg_input_tokens_per_call,
        avg_output_tokens_per_call=config.avg_output_tokens_per_call,
    )
    signal.estimated_10k_calls_standard_usd = estimate_workload_cost_usd(
        signal.input_usd_per_1m,
        signal.output_usd_per_1m,
        monthly_calls=STANDARD_10K_CALLS,
        avg_input_tokens_per_call=STANDARD_10K_INPUT_TOKENS_PER_CALL,
        avg_output_tokens_per_call=STANDARD_10K_OUTPUT_TOKENS_PER_CALL,
    )

    # Pillar 1: Cost efficiency (0-45 pts) using smooth log10 curve on blended USD / 1M tokens
    blended = max(0.0, signal.blended_usd_per_1m)
    if blended <= 0.0:
        cost_pts = 45.0
    else:
        # $0.05 -> ~45, $0.25 -> ~37.5, $1.00 -> ~30.2, $5.00 -> ~21.8, $25 -> ~13.4, $100 -> ~6.1
        log_penalty = max(0.0, math.log10(blended + 0.05) - math.log10(0.05))
        cost_pts = max(0.0, min(45.0, 45.0 - log_penalty * 11.8))

    # Pillar 2: Context window + output headroom (0-25 pts)
    ctx = signal.context_window or 0
    if ctx >= 1_000_000:
        ctx_pts = 17.0
    elif ctx >= 200_000:
        ctx_pts = 14.0
    elif ctx >= 128_000:
        ctx_pts = 12.0
    elif ctx >= 64_000:
        ctx_pts = 9.0
    elif ctx >= 32_000:
        ctx_pts = 6.0
    elif ctx >= 8_000:
        ctx_pts = 3.0
    elif ctx > 0:
        ctx_pts = 1.0
    else:
        ctx_pts = 0.0

    out_tok = signal.max_output_tokens or 0
    if out_tok >= 32_768:
        out_pts = 8.0
    elif out_tok >= 16_384:
        out_pts = 6.5
    elif out_tok >= 8_192:
        out_pts = 5.0
    elif out_tok >= 4_096:
        out_pts = 3.0
    elif out_tok > 0:
        out_pts = 1.5
    else:
        out_pts = 0.0
    context_headroom_pts = ctx_pts + out_pts

    # Pillar 3: Capability breadth (0-20 pts)
    cap_pts = (
        (6.0 if signal.supports_tool_calling else 0.0)
        + (5.0 if signal.supports_structured_outputs else 0.0)
        + (4.0 if signal.supports_vision else 0.0)
        + (3.0 if signal.supports_reasoning else 0.0)
        + (2.0 if signal.supports_prompt_caching else 0.0)
    )

    # Pillar 4: Cross-feed verification & metadata completeness (0-10 pts)
    feed_pts = 5.0 if len(signal.source_feeds) >= 2 else 2.0
    completeness_pts = (
        3.0
        if (signal.context_window is not None and signal.max_output_tokens is not None)
        else (1.5 if signal.context_window is not None else 0.0)
    )
    active_pts = 0.0 if signal.deprecation_date else 2.0
    verification_pts = feed_pts + completeness_pts + active_pts

    total = round(cost_pts + context_headroom_pts + cap_pts + verification_pts, 2)
    signal.finops_value_score = min(100.0, max(0.0, total))
    signal.score_breakdown = {
        "cost_efficiency": round(cost_pts, 2),
        "context_headroom": round(context_headroom_pts, 2),
        "capability_breadth": round(cap_pts, 2),
        "data_verification": round(verification_pts, 2),
    }

    if signal.finops_value_score >= 80.0:
        signal.finops_tier = "ULTRA_VALUE"
    elif signal.finops_value_score >= 65.0:
        signal.finops_tier = "HIGH_VALUE"
    elif signal.finops_value_score >= 45.0:
        signal.finops_tier = "BALANCED"
    else:
        signal.finops_tier = "PREMIUM"

    return signal


def filter_and_sort_signals(
    signals: List[ModelPricingSignal],
    config: RadarConfig,
) -> List[ModelPricingSignal]:
    """Filter signals by mode/provider/capabilities/context/price and rank deterministically."""
    allowed_modes = set(config.modes)
    allow_all_modes = "all" in allowed_modes
    provider_set = set(config.providers)
    q = config.query.lower()

    filtered: List[ModelPricingSignal] = []
    for sig in signals:
        if not allow_all_modes and sig.mode not in allowed_modes:
            continue
        if provider_set and sig.provider not in provider_set:
            continue
        if q:
            hay = f"{sig.model_id} {sig.canonical_id} {sig.display_name} {sig.provider}".lower()
            if q not in hay:
                continue
        if config.require_vision and not sig.supports_vision:
            continue
        if config.require_tool_calling and not sig.supports_tool_calling:
            continue
        if config.require_structured_outputs and not sig.supports_structured_outputs:
            continue
        if config.require_reasoning and not sig.supports_reasoning:
            continue
        if config.min_context_window > 0:
            if (sig.context_window or 0) < config.min_context_window:
                continue
        if config.exclude_dynamic_pricing and sig.is_dynamic_pricing:
            continue
        if config.exclude_free and sig.is_free:
            continue
        if config.max_input_usd_per_1m is not None:
            if sig.input_usd_per_1m is None or sig.input_usd_per_1m > config.max_input_usd_per_1m:
                continue
        if config.max_output_usd_per_1m is not None:
            if (
                sig.output_usd_per_1m is None
                or sig.output_usd_per_1m > config.max_output_usd_per_1m
            ):
                continue
        filtered.append(sig)

    def _sort_key(s: ModelPricingSignal) -> tuple:
        if config.sort_by == "monthly_cost_asc":
            return (
                1 if s.estimated_monthly_workload_usd is None else 0,
                s.estimated_monthly_workload_usd if s.estimated_monthly_workload_usd is not None else 1e12,
                -s.finops_value_score,
                s.model_id,
            )
        if config.sort_by == "input_price_asc":
            return (
                1 if s.input_usd_per_1m is None else 0,
                s.input_usd_per_1m if s.input_usd_per_1m is not None else 1e12,
                -s.finops_value_score,
                s.model_id,
            )
        if config.sort_by == "output_price_asc":
            return (
                1 if s.output_usd_per_1m is None else 0,
                s.output_usd_per_1m if s.output_usd_per_1m is not None else 1e12,
                -s.finops_value_score,
                s.model_id,
            )
        if config.sort_by == "context_window_desc":
            return (
                -(s.context_window or 0),
                -s.finops_value_score,
                s.model_id,
            )
        if config.sort_by == "capability_count_desc":
            return (
                -s.capability_count,
                -s.finops_value_score,
                s.model_id,
            )
        if config.sort_by == "model_asc":
            return (s.model_id,)
        # Default: finops_value_desc
        return (
            -s.finops_value_score,
            s.estimated_monthly_workload_usd if s.estimated_monthly_workload_usd is not None else 1e12,
            s.model_id,
        )

    filtered.sort(key=_sort_key)
    return filtered


def _fmt_price(val: Optional[float]) -> str:
    if val is None:
        return "Dynamic/N/A"
    if val == 0.0:
        return "$0.00"
    if val < 0.01:
        return f"${val:.4f}"
    return f"${val:.3f}" if val < 1.0 else f"${val:.2f}"


def _fmt_ctx(val: Optional[int]) -> str:
    if not val:
        return "N/A"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val // 1_000}K"
    return str(val)


def _fmt_caps(sig: ModelPricingSignal) -> str:
    tags: List[str] = []
    if sig.supports_vision:
        tags.append("Vision")
    if sig.supports_tool_calling:
        tags.append("Tools")
    if sig.supports_structured_outputs:
        tags.append("JSON")
    if sig.supports_reasoning:
        tags.append("Reasoning")
    if sig.supports_prompt_caching:
        tags.append("Cache")
    return ", ".join(tags) if tags else "Text"


def render_pricing_brief_markdown(
    *,
    run_timestamp: str,
    config: RadarConfig,
    feeds_status: Dict[str, Any],
    total_scanned: int,
    total_matched: int,
    emitted_signals: List[ModelPricingSignal],
    billing: Dict[str, Any],
) -> str:
    """Render executive LLM_PRICING_BRIEF.md summarizing FinOps leaders & 10K-call estimates."""
    lines: List[str] = [
        "# LLM_PRICING_BRIEF.md — Official OpenRouter & LiteLLM FinOps Radar",
        "",
        f"- **Run Timestamp (UTC):** `{run_timestamp}`",
        f"- **Feeds Queried:** `{', '.join(config.sources)}`",
        f"- **Catalog Scanned:** `{total_scanned}` raw/merged entries | **Matched Filters:** `{total_matched}` | **Emitted:** `{len(emitted_signals)}`",
        (
            f"- **Monthly Workload Profile:** `{config.monthly_calls:,}` calls/mo × "
            f"(`{config.avg_input_tokens_per_call:,}` input + `{config.avg_output_tokens_per_call:,}` output tokens/call) = "
            f"`{config.monthly_calls * config.avg_input_tokens_per_call / 1_000_000:.2f}M` input + "
            f"`{config.monthly_calls * config.avg_output_tokens_per_call / 1_000_000:.2f}M` output tokens/mo"
        ),
        f"- **PPE Billing Total:** `${billing.get('total_usd', 0.0):.4f}`",
        "",
        "## Feed Health Summary",
        "",
        "| Feed | Endpoint | Status | Raw Entries |",
        "| --- | --- | --- | ---: |",
    ]

    for feed_name, info in feeds_status.items():
        status_label = "OK" if info.get("available") else f"UNAVAILABLE ({info.get('error', 'error')})"
        lines.append(
            f"| `{feed_name}` | `{info.get('url', '')}` | {status_label} | {info.get('raw_count', 0)} |"
        )

    lines.extend(
        [
            "",
            "## Top Ranked Models (FinOps Value & Monthly Workload Spend)",
            "",
            "| # | Model ID | Provider | Input / 1M | Output / 1M | Est. Monthly | Context | Max Out | Capabilities | FinOps Score | Feeds |",
            "| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |",
        ]
    )

    for idx, sig in enumerate(emitted_signals[:25], start=1):
        monthly_str = (
            f"${sig.estimated_monthly_workload_usd:.2f}"
            if sig.estimated_monthly_workload_usd is not None
            else "N/A"
        )
        lines.append(
            f"| {idx} | `{sig.model_id}` | `{sig.provider}` | "
            f"{_fmt_price(sig.input_usd_per_1m)} | {_fmt_price(sig.output_usd_per_1m)} | "
            f"{monthly_str} | {_fmt_ctx(sig.context_window)} | {_fmt_ctx(sig.max_output_tokens)} | "
            f"{_fmt_caps(sig)} | **{sig.finops_value_score:.1f}** ({sig.finops_tier}) | `{sig.source_feeds_label}` |"
        )

    # Category highlights
    priced = [s for s in emitted_signals if s.estimated_monthly_workload_usd is not None]
    reasoning_picks = [s for s in priced if s.supports_reasoning][:3]
    vision_tool_picks = [
        s for s in priced if s.supports_vision and s.supports_tool_calling
    ][:3]
    long_ctx_picks = [s for s in priced if (s.context_window or 0) >= 128_000][:3]
    discrepancies = [
        s
        for s in emitted_signals
        if s.feed_price_discrepancy_pct is not None and s.feed_price_discrepancy_pct >= 5.0
    ]

    lines.extend(["", "## Capability & FinOps Spotlights", ""])
    if reasoning_picks:
        lines.append(
            "- **Top Reasoning Models:** "
            + ", ".join(
                f"`{s.model_id}` (${s.estimated_monthly_workload_usd:.2f}/mo, score {s.finops_value_score:.1f})"
                for s in reasoning_picks
            )
        )
    if vision_tool_picks:
        lines.append(
            "- **Top Multimodal (Vision + Tools) Models:** "
            + ", ".join(
                f"`{s.model_id}` (${s.estimated_monthly_workload_usd:.2f}/mo, ctx {_fmt_ctx(s.context_window)})"
                for s in vision_tool_picks
            )
        )
    if long_ctx_picks:
        lines.append(
            "- **Top Long-Context (>=128K) Models:** "
            + ", ".join(
                f"`{s.model_id}` ({_fmt_ctx(s.context_window)} ctx, ${s.estimated_monthly_workload_usd:.2f}/mo)"
                for s in long_ctx_picks
            )
        )
    if discrepancies:
        lines.append(
            "- **Cross-Feed Price Discrepancies (>=5% OpenRouter vs LiteLLM):** "
            + ", ".join(
                f"`{s.model_id}` ({s.feed_price_discrepancy_pct:.1f}% delta: "
                f"OR={_fmt_price(s.openrouter_blended_usd_per_1m)} vs LL={_fmt_price(s.litellm_blended_usd_per_1m)})"
                for s in discrepancies[:5]
            )
        )
    if not (reasoning_picks or vision_tool_picks or long_ctx_picks or discrepancies):
        lines.append("- No additional spotlight highlights matched the active filter set.")

    lines.extend(
        [
            "",
            "---",
            "*Generated strictly from official unauthenticated public JSON feeds (`openrouter.ai/api/v1/models` and `raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json`) with DNS-pinned HTTPS SSRF allowlist and Zero-PII scrubbing.*",
            "",
        ]
    )
    return "\n".join(lines)
