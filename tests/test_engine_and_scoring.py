"""Unit tests for feed normalization, FinOps scoring, workload estimation, and Zero-PII."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any, Dict

from src.engine import PricingRadarEngine
from src.fetcher import EndpointBlockedError, JsonFetchResult
from src.models import LITELLM_FEED_URL, OPENROUTER_FEED_URL, RadarConfig, scrub_pii_text


def _fixed_now() -> datetime:
    return datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


SAMPLE_OPENROUTER_PAYLOAD: Dict[str, Any] = {
    "data": [
        {
            "id": "openai/gpt-4o",
            "name": "OpenAI: GPT-4o (contact support@example.com or 415-555-0199)",
            "context_length": 128000,
            "architecture": {
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
            },
            "pricing": {
                "prompt": "0.0000025",
                "completion": "0.00001",
                "input_cache_read": "0.00000125",
            },
            "top_provider": {
                "context_length": 128000,
                "max_completion_tokens": 16384,
            },
            "supported_parameters": ["tools", "tool_choice", "response_format", "structured_outputs"],
            "is_open_weight": False,
        },
        {
            "id": "deepseek/deepseek-r1",
            "name": "DeepSeek: R1",
            "context_length": 163840,
            "architecture": {
                "input_modalities": ["text"],
                "output_modalities": ["text"],
            },
            "pricing": {
                "prompt": "0.00000055",
                "completion": "0.00000219",
            },
            "top_provider": {
                "context_length": 163840,
                "max_completion_tokens": 32768,
            },
            "supported_parameters": ["reasoning", "tools", "structured_outputs"],
            "is_open_weight": True,
        },
        {
            "id": "openrouter/auto",
            "name": "Auto Router",
            "context_length": 2000000,
            "architecture": {
                "input_modalities": ["text"],
                "output_modalities": ["text"],
            },
            "pricing": {
                "prompt": "-1",
                "completion": "-1",
            },
            "top_provider": {"context_length": 2000000, "max_completion_tokens": 8192},
            "supported_parameters": ["tools"],
        },
    ]
}

SAMPLE_LITELLM_PAYLOAD: Dict[str, Any] = {
    "sample_spec": {
        "input_cost_per_token": 0.0,
        "output_cost_per_token": 0.0,
        "litellm_provider": "sample",
    },
    "gpt-4o": {
        "litellm_provider": "openai",
        "mode": "chat",
        "input_cost_per_token": 2.5e-06,
        "output_cost_per_token": 1.0e-05,
        "cache_read_input_token_cost": 1.25e-06,
        "max_input_tokens": 128000,
        "max_output_tokens": 16384,
        "supports_vision": True,
        "supports_function_calling": True,
        "supports_response_schema": True,
        "supports_prompt_caching": True,
    },
    "gemini/gemini-2.5-flash": {
        "litellm_provider": "gemini",
        "mode": "chat",
        "input_cost_per_token": 1.5e-07,
        "output_cost_per_token": 6.0e-07,
        "max_input_tokens": 1048576,
        "max_output_tokens": 65536,
        "supports_vision": True,
        "supports_function_calling": True,
        "supports_response_schema": True,
        "supports_reasoning": True,
        "supports_prompt_caching": True,
    },
    "text-embedding-3-small": {
        "litellm_provider": "openai",
        "mode": "embedding",
        "input_cost_per_token": 2.0e-08,
        "output_cost_per_token": 0.0,
        "max_input_tokens": 8191,
    },
}


class _StubFetcher:
    def __init__(self, routes: Dict[str, Any]) -> None:
        self._routes = routes

    def get_json_with_meta(self, url: str) -> JsonFetchResult:
        val = self._routes.get(url)
        if isinstance(val, Exception):
            raise val
        return JsonFetchResult(status=200, data=val, final_url=url, raw_bytes_len=1024)


class EngineAndScoringTests(unittest.TestCase):
    def test_normalization_merging_workload_cost_and_capability_filters(self) -> None:
        engine = PricingRadarEngine(
            fetcher=_StubFetcher(
                {
                    OPENROUTER_FEED_URL: SAMPLE_OPENROUTER_PAYLOAD,
                    LITELLM_FEED_URL: SAMPLE_LITELLM_PAYLOAD,
                }
            ),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )
        cfg = RadarConfig.from_input(
            {
                "sources": ["openrouter", "litellm"],
                "monthlyCalls": 10000,
                "avgInputTokensPerCall": 2000,
                "avgOutputTokensPerCall": 500,
                "maxModels": 20,
            }
        )
        result = engine.run(cfg)

        # sample_spec skipped, openrouter/auto excluded by exclude_dynamic_pricing=True, embedding excluded by mode='chat'
        # gpt-4o merged across OpenRouter + LiteLLM -> total chat priced models = 3
        self.assertEqual(result.total_returned, 3)
        by_id = {s.model_id: s for s in result.signals}
        self.assertIn("openai/gpt-4o", by_id)
        self.assertIn("deepseek/deepseek-r1", by_id)
        self.assertIn("gemini/gemini-2.5-flash", by_id)

        gpt4o = by_id["openai/gpt-4o"]
        self.assertEqual(gpt4o.source_feeds, ["openrouter", "litellm"])
        self.assertAlmostEqual(gpt4o.input_usd_per_1m or 0.0, 2.5, places=4)
        self.assertAlmostEqual(gpt4o.output_usd_per_1m or 0.0, 10.0, places=4)
        # 20M * $2.50/1M + 5M * $10.00/1M = $50 + $50 = $100.00
        self.assertAlmostEqual(gpt4o.estimated_monthly_workload_usd or 0.0, 100.0, places=4)
        self.assertEqual(gpt4o.feed_price_discrepancy_pct, 0.0)
        self.assertNotIn("support@example.com", gpt4o.display_name)
        self.assertNotIn("415-555-0199", gpt4o.display_name)
        self.assertTrue(gpt4o.supports_vision)
        self.assertTrue(gpt4o.supports_tool_calling)
        self.assertTrue(gpt4o.supports_structured_outputs)

        # Check gemini-2.5-flash: 20M * $0.15 + 5M * $0.60 = $3.00 + $3.00 = $6.00
        flash = by_id["gemini/gemini-2.5-flash"]
        self.assertEqual(flash.provider, "google")
        self.assertAlmostEqual(flash.estimated_monthly_workload_usd or 0.0, 6.0, places=4)
        self.assertEqual(result.cheapest_model_id, "gemini/gemini-2.5-flash")
        self.assertGreater(flash.finops_value_score, gpt4o.finops_value_score)

        # Filter by reasoning + vision + minContextWindow >= 500000 -> only gemini-2.5-flash
        filtered_cfg = RadarConfig.from_input(
            {
                "requireReasoning": True,
                "requireVision": True,
                "minContextWindow": 500000,
            }
        )
        filtered = engine.run(filtered_cfg)
        self.assertEqual([s.model_id for s in filtered.signals], ["gemini/gemini-2.5-flash"])

    def test_graceful_single_feed_failure_and_dynamic_router_handling(self) -> None:
        engine = PricingRadarEngine(
            fetcher=_StubFetcher(
                {
                    OPENROUTER_FEED_URL: SAMPLE_OPENROUTER_PAYLOAD,
                    LITELLM_FEED_URL: EndpointBlockedError("HTTP 403"),
                }
            ),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )
        cfg = RadarConfig.from_input({"excludeDynamicPricing": False})
        result = engine.run(cfg)
        self.assertTrue(result.feeds_status["openrouter"]["available"])
        self.assertFalse(result.feeds_status["litellm"]["available"])
        self.assertEqual(result.total_returned, 3)
        auto = [s for s in result.signals if s.model_id == "openrouter/auto"][0]
        self.assertTrue(auto.is_dynamic_pricing)
        self.assertEqual(auto.finops_tier, "DYNAMIC_OR_UNPRICED")
        self.assertIsNone(auto.estimated_monthly_workload_usd)

    def test_zero_pii_scrubbing(self) -> None:
        dummy_token = "".join(["sk", "-", "live", "-", "1234567890", "abcdef123456"])
        cleaned = scrub_pii_text(
            f"Contact john@acme.io, 555-123-4567, {dummy_token}, 123 Main Street"
        )
        self.assertNotIn("john@acme.io", cleaned)
        self.assertNotIn("555-123-4567", cleaned)
        self.assertNotIn(dummy_token, cleaned)
        self.assertNotIn("123 Main Street", cleaned)


if __name__ == "__main__":
    unittest.main()
