"""Core execution engine for LLM API Pricing & Context Radar."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from src.billing import (
    EVENT_ACTOR_START,
    EVENT_MODEL_RECORD_EMITTED,
    EVENT_PRICING_FEED_QUERY,
    BillingLedger,
)
from src.fetcher import (
    EndpointBlockedError,
    FetchError,
    HttpNotFoundError,
    RateLimitError,
    SSRFBlockedError,
    SafePricingFetcher,
)
from src.models import (
    LITELLM_FEED_URL,
    OPENROUTER_FEED_URL,
    ModelPricingSignal,
    RadarConfig,
    scrub_pii_text,
)
from src.scoring import (
    filter_and_sort_signals,
    render_pricing_brief_markdown,
    score_model_signal,
)
from src.sources import (
    merge_canonical_signals,
    normalize_litellm_models,
    normalize_openrouter_models,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PricingRadarResult:
    """Complete structured output from a PricingRadarEngine run."""

    run_timestamp: str
    sources_queried: List[str]
    feeds_status: Dict[str, Any]
    total_raw_scanned: int
    total_matched_filters: int
    total_returned: int
    workload_profile: Dict[str, Any]
    tier_counts: Dict[str, int]
    average_finops_score: float
    cheapest_model_id: Optional[str]
    cheapest_monthly_workload_usd: Optional[float]
    top_finops_model_id: Optional[str]
    top_finops_score: Optional[float]
    signals: List[ModelPricingSignal]
    billing: Dict[str, Any]
    markdown_brief: str
    warnings: List[str] = field(default_factory=list)

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "run_timestamp": self.run_timestamp,
            "sources_queried": self.sources_queried,
            "feeds_status": self.feeds_status,
            "total_raw_scanned": self.total_raw_scanned,
            "total_matched_filters": self.total_matched_filters,
            "total_returned": self.total_returned,
            "workload_profile": self.workload_profile,
            "tier_counts": self.tier_counts,
            "average_finops_score": self.average_finops_score,
            "cheapest_model_id": self.cheapest_model_id,
            "cheapest_monthly_workload_usd": self.cheapest_monthly_workload_usd,
            "top_finops_model_id": self.top_finops_model_id,
            "top_finops_score": self.top_finops_score,
            "warnings": self.warnings,
            "billing": self.billing,
            "signals": [s.to_dict() for s in self.signals],
        }


class PricingRadarEngine:
    """Orchestrates SSRF-safe feed fetching, normalization, FinOps scoring, and PPE billing."""

    def __init__(
        self,
        fetcher: Optional[SafePricingFetcher] = None,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._now_fn = now_fn

    def _get_fetcher(self, config: RadarConfig) -> SafePricingFetcher:
        if self._fetcher is not None:
            return self._fetcher
        return SafePricingFetcher(user_agent=config.user_agent)

    def run(self, config: RadarConfig) -> PricingRadarResult:
        now = self._now_fn()
        run_ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        ledger = BillingLedger(max_budget_usd=config.max_budget_usd)
        fetcher = self._get_fetcher(config)
        warnings: List[str] = []

        if not ledger.charge(EVENT_ACTOR_START, 1):
            warnings.append("Soft budget cap reached prior to actor-start.")
            return self._empty_result(run_ts, config, {}, ledger, warnings)

        feeds_status: Dict[str, Any] = {}
        openrouter_signals: List[ModelPricingSignal] = []
        litellm_signals: List[ModelPricingSignal] = []
        queried_sources: List[str] = []

        feed_urls = {
            "openrouter": OPENROUTER_FEED_URL,
            "litellm": LITELLM_FEED_URL,
        }

        for src_name in config.sources:
            url = feed_urls[src_name]
            if not ledger.charge(EVENT_PRICING_FEED_QUERY, 1):
                warnings.append(
                    f"Soft budget cap reached before querying '{src_name}' feed."
                )
                feeds_status[src_name] = {
                    "url": url,
                    "available": False,
                    "raw_count": 0,
                    "error": "budget_cap_reached",
                }
                break

            queried_sources.append(src_name)
            try:
                res = fetcher.get_json_with_meta(url)
                if src_name == "openrouter":
                    parsed = normalize_openrouter_models(res.data)
                    openrouter_signals.extend(parsed)
                else:
                    parsed = normalize_litellm_models(res.data)
                    litellm_signals.extend(parsed)
                feeds_status[src_name] = {
                    "url": url,
                    "available": True,
                    "http_status": res.status,
                    "raw_count": len(parsed),
                    "bytes_decoded": res.raw_bytes_len,
                }
            except (
                EndpointBlockedError,
                HttpNotFoundError,
                RateLimitError,
                SSRFBlockedError,
                FetchError,
            ) as exc:
                safe_err = scrub_pii_text(str(exc))
                warnings.append(f"Feed '{src_name}' unavailable: {safe_err}")
                feeds_status[src_name] = {
                    "url": url,
                    "available": False,
                    "raw_count": 0,
                    "error": safe_err,
                }

        if config.deduplicate_canonical and openrouter_signals and litellm_signals:
            merged = merge_canonical_signals(openrouter_signals, litellm_signals)
        else:
            merged = [*openrouter_signals, *litellm_signals]

        total_raw_scanned = len(merged)

        for sig in merged:
            score_model_signal(sig, config)

        ranked = filter_and_sort_signals(merged, config)
        total_matched = len(ranked)

        emitted: List[ModelPricingSignal] = []
        for sig in ranked[: config.max_models]:
            if not ledger.charge(EVENT_MODEL_RECORD_EMITTED, 1):
                warnings.append(
                    f"Soft budget cap reached after emitting {len(emitted)} model records."
                )
                break
            emitted.append(sig)

        tier_counts: Dict[str, int] = {}
        for sig in emitted:
            tier_counts[sig.finops_tier] = tier_counts.get(sig.finops_tier, 0) + 1

        avg_score = (
            round(sum(s.finops_value_score for s in emitted) / len(emitted), 2)
            if emitted
            else 0.0
        )

        priced_emitted = [
            s for s in emitted if s.estimated_monthly_workload_usd is not None
        ]
        cheapest = (
            min(
                priced_emitted,
                key=lambda s: (
                    s.estimated_monthly_workload_usd or 1e12,
                    -s.finops_value_score,
                    s.model_id,
                ),
            )
            if priced_emitted
            else None
        )
        top_finops = (
            max(
                emitted,
                key=lambda s: (s.finops_value_score, -(s.estimated_monthly_workload_usd or 1e12)),
            )
            if emitted
            else None
        )

        billing_dict = ledger.to_dict()
        markdown_brief = render_pricing_brief_markdown(
            run_timestamp=run_ts,
            config=config,
            feeds_status=feeds_status,
            total_scanned=total_raw_scanned,
            total_matched=total_matched,
            emitted_signals=emitted,
            billing=billing_dict,
        )

        workload_profile = {
            "monthly_calls": config.monthly_calls,
            "avg_input_tokens_per_call": config.avg_input_tokens_per_call,
            "avg_output_tokens_per_call": config.avg_output_tokens_per_call,
            "monthly_input_tokens": config.monthly_calls
            * config.avg_input_tokens_per_call,
            "monthly_output_tokens": config.monthly_calls
            * config.avg_output_tokens_per_call,
        }

        return PricingRadarResult(
            run_timestamp=run_ts,
            sources_queried=queried_sources,
            feeds_status=feeds_status,
            total_raw_scanned=total_raw_scanned,
            total_matched_filters=total_matched,
            total_returned=len(emitted),
            workload_profile=workload_profile,
            tier_counts=tier_counts,
            average_finops_score=avg_score,
            cheapest_model_id=cheapest.model_id if cheapest else None,
            cheapest_monthly_workload_usd=(
                cheapest.estimated_monthly_workload_usd if cheapest else None
            ),
            top_finops_model_id=top_finops.model_id if top_finops else None,
            top_finops_score=top_finops.finops_value_score if top_finops else None,
            signals=emitted,
            billing=billing_dict,
            markdown_brief=markdown_brief,
            warnings=warnings,
        )

    def _empty_result(
        self,
        run_ts: str,
        config: RadarConfig,
        feeds_status: Dict[str, Any],
        ledger: BillingLedger,
        warnings: List[str],
    ) -> PricingRadarResult:
        billing_dict = ledger.to_dict()
        brief = render_pricing_brief_markdown(
            run_timestamp=run_ts,
            config=config,
            feeds_status=feeds_status,
            total_scanned=0,
            total_matched=0,
            emitted_signals=[],
            billing=billing_dict,
        )
        return PricingRadarResult(
            run_timestamp=run_ts,
            sources_queried=[],
            feeds_status=feeds_status,
            total_raw_scanned=0,
            total_matched_filters=0,
            total_returned=0,
            workload_profile={
                "monthly_calls": config.monthly_calls,
                "avg_input_tokens_per_call": config.avg_input_tokens_per_call,
                "avg_output_tokens_per_call": config.avg_output_tokens_per_call,
                "monthly_input_tokens": config.monthly_calls
                * config.avg_input_tokens_per_call,
                "monthly_output_tokens": config.monthly_calls
                * config.avg_output_tokens_per_call,
            },
            tier_counts={},
            average_finops_score=0.0,
            cheapest_model_id=None,
            cheapest_monthly_workload_usd=None,
            top_finops_model_id=None,
            top_finops_score=None,
            signals=[],
            billing=billing_dict,
            markdown_brief=brief,
            warnings=warnings,
        )

    def lookup_model(
        self,
        model_query: str,
        *,
        sources: Optional[List[str]] = None,
        monthly_calls: int = 10_000,
        avg_input_tokens_per_call: int = 2_000,
        avg_output_tokens_per_call: int = 500,
        max_models: int = 10,
        max_budget_usd: Optional[float] = None,
        user_agent: str = "",
    ) -> Dict[str, Any]:
        """Search and inspect pricing/context/capabilities for a specific model query."""
        raw: Dict[str, Any] = {
            "query": model_query,
            "modes": ["all"],
            "monthly_calls": monthly_calls,
            "avg_input_tokens_per_call": avg_input_tokens_per_call,
            "avg_output_tokens_per_call": avg_output_tokens_per_call,
            "max_models": max_models,
            "exclude_dynamic_pricing": False,
        }
        if sources:
            raw["sources"] = sources
        if max_budget_usd is not None:
            raw["max_budget_usd"] = max_budget_usd
        if user_agent:
            raw["user_agent"] = user_agent
        cfg = RadarConfig.from_input(raw)
        return self.run(cfg).to_summary_dict()
