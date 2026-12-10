"""Data models, official feed definitions, Zero-PII scrubbers, and config."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

DEFAULT_USER_AGENT: str = (
    "DevPulseLabs llm-api-pricing-context-radar-mcp/0.1.0 support@devpulselabs.org"
)

OPENROUTER_FEED_URL: str = "https://openrouter.ai/api/v1/models"
LITELLM_FEED_URL: str = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)

DEFAULT_SOURCES: Tuple[str, ...] = ("openrouter", "litellm")
SUPPORTED_SOURCES: FrozenSet[str] = frozenset({"openrouter", "litellm"})

SUPPORTED_SORT_MODES: Tuple[str, ...] = (
    "finops_value_desc",
    "monthly_cost_asc",
    "input_price_asc",
    "output_price_asc",
    "context_window_desc",
    "capability_count_desc",
    "model_asc",
)

STANDARD_10K_CALLS: int = 10_000
STANDARD_10K_INPUT_TOKENS_PER_CALL: int = 2_000
STANDARD_10K_OUTPUT_TOKENS_PER_CALL: int = 500

ALLOWED_FEED_ENDPOINTS: Dict[str, str] = {
    "openrouter.ai": "/api/v1/models",
    "raw.githubusercontent.com": "/BerriAI/litellm/main/model_prices_and_context_window.json",
}

PROVIDER_ALIAS_MAP: Dict[str, str] = {
    "gemini": "google",
    "google_ai_studio": "google",
    "vertex_ai-language-models": "vertex_ai",
    "meta": "meta-llama",
    "xai": "x-ai",
    "mistral": "mistralai",
}

_SENSITIVE_KEY_NAMES: FrozenSet[str] = frozenset(
    {
        "email",
        "e_mail",
        "phone",
        "telephone",
        "mobile",
        "ssn",
        "address",
        "street_address",
        "api_key",
        "apikey",
        "access_token",
        "authorization",
        "secret",
        "password",
    }
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_ZIP4_RE = re.compile(r"\b\d{5}-\d{4}\b")
_STREET_RE = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.\s]{2,32}\s+(?:Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Drive|Dr|Lane|Ln|Way|Court|Ct)\b",
    re.IGNORECASE,
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|apify_api_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{24,})\b"
)


def sanitize_user_agent(raw: Optional[str]) -> str:
    """Return a safe, single-line descriptive User-Agent header value."""
    if not raw or not isinstance(raw, str):
        return DEFAULT_USER_AGENT
    cleaned = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", raw).strip()
    if len(cleaned) < 4:
        return DEFAULT_USER_AGENT
    return cleaned[:160]


def scrub_pii_text(text: Optional[str]) -> str:
    """Remove accidental PII/secrets from upstream text fields while preserving technical data."""
    if not text or not isinstance(text, str):
        return ""
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _ZIP4_RE.sub("[REDACTED_ZIP]", cleaned)
    cleaned = _STREET_RE.sub("[REDACTED_ADDRESS]", cleaned)
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def scrub_pii_dict(payload: Any) -> Any:
    """Recursively strip sensitive keys and scrub PII strings from a JSON-like object."""
    if isinstance(payload, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in payload.items():
            key_str = str(k)
            if key_str.strip().lower() in _SENSITIVE_KEY_NAMES:
                continue
            sanitized[key_str] = scrub_pii_dict(v)
        return sanitized
    if isinstance(payload, list):
        return [scrub_pii_dict(item) for item in payload]
    if isinstance(payload, str):
        return scrub_pii_text(payload)
    return payload


def parse_optional_budget_usd(
    raw_value: Any, *, is_cents: bool = False
) -> Optional[float]:
    """Parse optional finite budget cap (in USD or cents) safely."""
    if raw_value is None or raw_value == "":
        return None
    try:
        numeric = float(raw_value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric <= 0.0:
        return None
    return round(numeric / 100.0, 6) if is_cents else round(numeric, 6)


def parse_string_list(raw_value: Any) -> List[str]:
    """Normalize either a comma-separated string or list of strings."""
    if raw_value is None:
        return []
    if isinstance(raw_value, str):
        tokens = [part.strip() for part in raw_value.split(",")]
        return [t for t in tokens if t]
    if isinstance(raw_value, Iterable) and not isinstance(raw_value, (bytes, Mapping)):
        result: List[str] = []
        for item in raw_value:
            text = str(item).strip()
            if text:
                result.append(text)
        return result
    return []


def normalize_provider_slug(raw: Optional[str]) -> str:
    """Normalize provider identifiers across OpenRouter and LiteLLM."""
    text = (raw or "").strip().lower()
    if not text:
        return "unknown"
    return PROVIDER_ALIAS_MAP.get(text, text)


@dataclass(frozen=True)
class RadarConfig:
    """Validated runtime configuration for LLM API Pricing & Context Radar."""

    sources: Tuple[str, ...] = DEFAULT_SOURCES
    providers: Tuple[str, ...] = ()
    query: str = ""
    modes: Tuple[str, ...] = ("chat",)
    require_vision: bool = False
    require_tool_calling: bool = False
    require_structured_outputs: bool = False
    require_reasoning: bool = False
    min_context_window: int = 0
    max_input_usd_per_1m: Optional[float] = None
    max_output_usd_per_1m: Optional[float] = None
    exclude_free: bool = False
    exclude_dynamic_pricing: bool = True
    deduplicate_canonical: bool = True
    monthly_calls: int = STANDARD_10K_CALLS
    avg_input_tokens_per_call: int = STANDARD_10K_INPUT_TOKENS_PER_CALL
    avg_output_tokens_per_call: int = STANDARD_10K_OUTPUT_TOKENS_PER_CALL
    sort_by: str = "finops_value_desc"
    max_models: int = 25
    user_agent: str = DEFAULT_USER_AGENT
    max_budget_usd: Optional[float] = None

    @classmethod
    def from_input(
        cls,
        raw: Optional[Mapping[str, Any]] = None,
        *,
        env_max_charge_usd: Optional[str] = None,
        env_user_agent: Optional[str] = None,
    ) -> "RadarConfig":
        data = dict(raw or {})

        raw_sources = parse_string_list(data.get("sources"))
        sources_list: List[str] = []
        for src in raw_sources:
            norm = src.strip().lower()
            if norm in SUPPORTED_SOURCES and norm not in sources_list:
                sources_list.append(norm)
        sources = tuple(sources_list) if sources_list else DEFAULT_SOURCES

        raw_providers = parse_string_list(data.get("providers"))
        providers = tuple(
            dict.fromkeys(normalize_provider_slug(p) for p in raw_providers if p.strip())
        )

        query = str(data.get("query") or "").strip()

        raw_modes = parse_string_list(data.get("modes"))
        if raw_modes:
            modes = tuple(dict.fromkeys(m.strip().lower() for m in raw_modes if m.strip()))
        else:
            modes = ("chat",)

        require_vision = bool(
            data.get("requireVision", data.get("require_vision", False))
        )
        require_tool_calling = bool(
            data.get("requireToolCalling", data.get("require_tool_calling", False))
        )
        require_structured_outputs = bool(
            data.get(
                "requireStructuredOutputs",
                data.get("require_structured_outputs", False),
            )
        )
        require_reasoning = bool(
            data.get("requireReasoning", data.get("require_reasoning", False))
        )

        try:
            min_context_window = max(
                0,
                int(data.get("minContextWindow", data.get("min_context_window", 0)) or 0),
            )
        except (TypeError, ValueError):
            min_context_window = 0

        def _opt_nonneg_float(val: Any) -> Optional[float]:
            if val is None or val == "":
                return None
            try:
                num = float(val)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(num) or num < 0.0:
                return None
            return round(num, 6)

        max_input_usd_per_1m = _opt_nonneg_float(
            data.get("maxInputUsdPer1m", data.get("max_input_usd_per_1m"))
        )
        max_output_usd_per_1m = _opt_nonneg_float(
            data.get("maxOutputUsdPer1m", data.get("max_output_usd_per_1m"))
        )

        exclude_free = bool(data.get("excludeFree", data.get("exclude_free", False)))
        exclude_dynamic_pricing = bool(
            data.get("excludeDynamicPricing", data.get("exclude_dynamic_pricing", True))
        )
        deduplicate_canonical = bool(
            data.get("deduplicateCanonical", data.get("deduplicate_canonical", True))
        )

        def _pos_int(val: Any, default: int, upper: int) -> int:
            if val is None or val == "":
                return default
            try:
                return max(1, min(upper, int(val)))
            except (TypeError, ValueError):
                return default

        monthly_calls = _pos_int(
            data.get("monthlyCalls", data.get("monthly_calls")),
            STANDARD_10K_CALLS,
            100_000_000,
        )
        avg_input_tokens_per_call = _pos_int(
            data.get("avgInputTokensPerCall", data.get("avg_input_tokens_per_call")),
            STANDARD_10K_INPUT_TOKENS_PER_CALL,
            10_000_000,
        )
        avg_output_tokens_per_call = _pos_int(
            data.get("avgOutputTokensPerCall", data.get("avg_output_tokens_per_call")),
            STANDARD_10K_OUTPUT_TOKENS_PER_CALL,
            1_000_000,
        )

        sort_by = str(data.get("sortBy", data.get("sort_by", "finops_value_desc"))).strip()
        if sort_by not in SUPPORTED_SORT_MODES:
            sort_by = "finops_value_desc"

        max_models = _pos_int(
            data.get("maxModels", data.get("max_models")),
            25,
            500,
        )

        ua_raw = data.get("userAgent", data.get("user_agent")) or env_user_agent
        user_agent = sanitize_user_agent(ua_raw)

        budget_usd = parse_optional_budget_usd(
            data.get("maxBudgetUsd", data.get("max_budget_usd"))
        )
        if budget_usd is None:
            budget_usd = parse_optional_budget_usd(
                data.get("maxBudgetCents", data.get("max_budget_cents")),
                is_cents=True,
            )
        if budget_usd is None and env_max_charge_usd is not None:
            budget_usd = parse_optional_budget_usd(env_max_charge_usd)

        return cls(
            sources=sources,
            providers=providers,
            query=query,
            modes=modes,
            require_vision=require_vision,
            require_tool_calling=require_tool_calling,
            require_structured_outputs=require_structured_outputs,
            require_reasoning=require_reasoning,
            min_context_window=min_context_window,
            max_input_usd_per_1m=max_input_usd_per_1m,
            max_output_usd_per_1m=max_output_usd_per_1m,
            exclude_free=exclude_free,
            exclude_dynamic_pricing=exclude_dynamic_pricing,
            deduplicate_canonical=deduplicate_canonical,
            monthly_calls=monthly_calls,
            avg_input_tokens_per_call=avg_input_tokens_per_call,
            avg_output_tokens_per_call=avg_output_tokens_per_call,
            sort_by=sort_by,
            max_models=max_models,
            user_agent=user_agent,
            max_budget_usd=budget_usd,
        )


@dataclass
class ModelPricingSignal:
    """Normalized Zero-PII LLM pricing, context, capabilities, and FinOps record."""

    model_id: str
    canonical_id: str
    display_name: str
    provider: str
    mode: str
    source_feeds: List[str]
    source_feeds_label: str
    openrouter_id: Optional[str] = None
    litellm_id: Optional[str] = None
    input_usd_per_1m: Optional[float] = None
    output_usd_per_1m: Optional[float] = None
    blended_usd_per_1m: Optional[float] = None
    cache_read_usd_per_1m: Optional[float] = None
    is_free: bool = False
    is_dynamic_pricing: bool = False
    context_window: Optional[int] = None
    max_output_tokens: Optional[int] = None
    supports_vision: bool = False
    supports_tool_calling: bool = False
    supports_structured_outputs: bool = False
    supports_reasoning: bool = False
    supports_prompt_caching: bool = False
    capability_count: int = 0
    capabilities: Dict[str, bool] = field(default_factory=dict)
    input_modalities: List[str] = field(default_factory=list)
    output_modalities: List[str] = field(default_factory=list)
    is_open_weight: Optional[bool] = None
    deprecation_date: Optional[str] = None
    feed_price_discrepancy_pct: Optional[float] = None
    openrouter_blended_usd_per_1m: Optional[float] = None
    litellm_blended_usd_per_1m: Optional[float] = None
    estimated_monthly_workload_usd: Optional[float] = None
    estimated_10k_calls_standard_usd: Optional[float] = None
    monthly_calls_assumed: int = STANDARD_10K_CALLS
    monthly_input_tokens_assumed: int = (
        STANDARD_10K_CALLS * STANDARD_10K_INPUT_TOKENS_PER_CALL
    )
    monthly_output_tokens_assumed: int = (
        STANDARD_10K_CALLS * STANDARD_10K_OUTPUT_TOKENS_PER_CALL
    )
    finops_value_score: float = 0.0
    finops_tier: str = "DYNAMIC_OR_UNPRICED"
    score_breakdown: Dict[str, float] = field(default_factory=dict)
    source_url: str = OPENROUTER_FEED_URL

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
