"""Apify Actor and local CLI / MCP entrypoint for LLM API Pricing & Context Radar."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from src.engine import PricingRadarEngine
from src.mcp_server import run_mcp_http, run_mcp_stdio
from src.models import (
    DEFAULT_SOURCES,
    STANDARD_10K_CALLS,
    STANDARD_10K_INPUT_TOKENS_PER_CALL,
    STANDARD_10K_OUTPUT_TOKENS_PER_CALL,
    SUPPORTED_SORT_MODES,
    RadarConfig,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-api-pricing-context-radar-mcp",
        description=(
            "Query official unauthenticated public JSON feeds (OpenRouter /api/v1/models and "
            "LiteLLM model_prices_and_context_window.json) to normalize USD/1M pricing, context "
            "windows, capabilities, FinOps ranking, and 10K-call monthly workload cost estimates."
        ),
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=",".join(DEFAULT_SOURCES),
        help="Comma-separated official feeds ('openrouter,litellm').",
    )
    parser.add_argument(
        "--providers",
        type=str,
        default="",
        help="Optional comma-separated provider slugs (e.g., openai,anthropic,google,deepseek).",
    )
    parser.add_argument(
        "--query",
        type=str,
        default="",
        help="Optional substring filter matched against model ID, name, or provider.",
    )
    parser.add_argument(
        "--modes",
        type=str,
        default="chat",
        help="Comma-separated modes (e.g., 'chat', 'embedding', or 'all'). Defaults to 'chat'.",
    )
    parser.add_argument(
        "--require-vision",
        action="store_true",
        help="Require vision / image input support.",
    )
    parser.add_argument(
        "--require-tools",
        action="store_true",
        help="Require tool / function calling support.",
    )
    parser.add_argument(
        "--require-structured",
        action="store_true",
        help="Require structured outputs / JSON schema support.",
    )
    parser.add_argument(
        "--require-reasoning",
        action="store_true",
        help="Require reasoning / extended thinking support.",
    )
    parser.add_argument(
        "--min-context",
        type=int,
        default=0,
        help="Minimum context window in tokens (e.g., 128000).",
    )
    parser.add_argument(
        "--max-input-usd",
        type=float,
        default=None,
        help="Optional ceiling on input USD per 1M tokens.",
    )
    parser.add_argument(
        "--max-output-usd",
        type=float,
        default=None,
        help="Optional ceiling on output USD per 1M tokens.",
    )
    parser.add_argument(
        "--exclude-free",
        action="store_true",
        help="Exclude $0 free tier models.",
    )
    parser.add_argument(
        "--include-dynamic",
        action="store_true",
        help="Include dynamic/unpriced router entries.",
    )
    parser.add_argument(
        "--no-dedupe",
        action="store_true",
        help="Disable canonical model merging across OpenRouter and LiteLLM.",
    )
    parser.add_argument(
        "--monthly-calls",
        type=int,
        default=STANDARD_10K_CALLS,
        help="Monthly API calls for workload cost estimate (default 10000).",
    )
    parser.add_argument(
        "--avg-input-tokens",
        type=int,
        default=STANDARD_10K_INPUT_TOKENS_PER_CALL,
        help="Average input tokens per call (default 2000).",
    )
    parser.add_argument(
        "--avg-output-tokens",
        type=int,
        default=STANDARD_10K_OUTPUT_TOKENS_PER_CALL,
        help="Average output tokens per call (default 500).",
    )
    parser.add_argument(
        "--sort-by",
        choices=SUPPORTED_SORT_MODES,
        default="finops_value_desc",
        help="Sort order for normalized model signals.",
    )
    parser.add_argument(
        "--max-models",
        type=int,
        default=25,
        help="Maximum normalized model records emitted (1-500).",
    )
    parser.add_argument(
        "--user-agent",
        type=str,
        default="",
        help="Optional descriptive User-Agent header.",
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
        help="Optional finite PPE budget cap in USD.",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Stdout format for local CLI execution.",
    )
    parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Optional file path to write the full JSON report.",
    )
    parser.add_argument(
        "--output-md",
        type=str,
        default=None,
        help="Optional file path to write LLM_PRICING_BRIEF.md.",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="Run as a JSON-RPC 2.0 stdio Model Context Protocol (MCP) server.",
    )
    parser.add_argument(
        "--mcp-http",
        action="store_true",
        help="Run as a Hosted JSON-RPC 2.0 HTTP MCP server (default 127.0.0.1:8080).",
    )
    parser.add_argument(
        "--http-host",
        type=str,
        default="127.0.0.1",
        help="Bind host for --mcp-http mode.",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=8080,
        help="Bind port for --mcp-http mode.",
    )
    return parser


def _config_from_cli_args(args: argparse.Namespace) -> RadarConfig:
    raw: Dict[str, Any] = {
        "sources": args.sources,
        "providers": args.providers,
        "query": args.query,
        "modes": args.modes,
        "require_vision": args.require_vision,
        "require_tool_calling": args.require_tools,
        "require_structured_outputs": args.require_structured,
        "require_reasoning": args.require_reasoning,
        "min_context_window": args.min_context,
        "max_input_usd_per_1m": args.max_input_usd,
        "max_output_usd_per_1m": args.max_output_usd,
        "exclude_free": args.exclude_free,
        "exclude_dynamic_pricing": not args.include_dynamic,
        "deduplicate_canonical": not args.no_dedupe,
        "monthly_calls": args.monthly_calls,
        "avg_input_tokens_per_call": args.avg_input_tokens,
        "avg_output_tokens_per_call": args.avg_output_tokens,
        "sort_by": args.sort_by,
        "max_models": args.max_models,
        "user_agent": args.user_agent,
    }
    if args.max_budget_usd is not None:
        raw["max_budget_usd"] = args.max_budget_usd

    return RadarConfig.from_input(
        raw,
        env_max_charge_usd=os.environ.get("ACTOR_MAX_TOTAL_CHARGE_USD"),
        env_user_agent=os.environ.get("LLM_PRICING_RADAR_USER_AGENT"),
    )


def run_cli(
    argv: Optional[Sequence[str]] = None,
    engine: Optional[PricingRadarEngine] = None,
) -> int:
    """Execute the standalone CLI, stdio MCP server, or HTTP MCP server."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.mcp:
        return run_mcp_stdio(engine=engine)
    if args.mcp_http:
        return run_mcp_http(host=args.http_host, port=args.http_port, engine=engine)

    config = _config_from_cli_args(args)
    active_engine = engine or PricingRadarEngine()
    result = active_engine.run(config)
    summary = result.to_summary_dict()

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(summary, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(result.markdown_brief, encoding="utf-8")

    if args.format == "markdown":
        sys.stdout.write(result.markdown_brief)
    else:
        sys.stdout.write(json.dumps(summary, indent=2, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0


async def run_apify_actor() -> None:
    """Run inside the Apify platform runtime (Batch Actor or Standby Hosted MCP)."""
    from apify import Actor  # type: ignore[import-not-found]

    async with Actor:
        if os.environ.get("APIFY_META_ORIGIN", "").strip().upper() == "STANDBY":
            standby_port = int(os.environ.get("ACTOR_STANDBY_PORT", "8080"))
            Actor.log.info(
                f"Starting LLM API Pricing & Context Radar Hosted MCP HTTP server on 0.0.0.0:{standby_port}"
            )
            await asyncio.to_thread(
                run_mcp_http, "0.0.0.0", standby_port, PricingRadarEngine()
            )
            return

        raw_input = await Actor.get_input() or {}
        config = RadarConfig.from_input(
            raw_input,
            env_max_charge_usd=os.environ.get("ACTOR_MAX_TOTAL_CHARGE_USD"),
            env_user_agent=os.environ.get("LLM_PRICING_RADAR_USER_AGENT"),
        )
        engine = PricingRadarEngine()
        result = await asyncio.to_thread(engine.run, config)

        charge_fn = getattr(Actor, "charge", None)
        if callable(charge_fn):
            for event_name, count in result.billing.get("events", {}).items():
                if count > 0:
                    try:
                        await charge_fn(event_name=event_name, count=int(count))
                    except Exception as exc:  # pragma: no cover - platform SDK fallback
                        Actor.log.warning(
                            f"PPE charge warning for {event_name} x{count}: {exc}"
                        )

        if result.signals:
            await Actor.push_data([item.to_dict() for item in result.signals])

        await Actor.set_value("OUTPUT", result.to_summary_dict())
        await Actor.set_value(
            "LLM_PRICING_BRIEF.md",
            result.markdown_brief,
            content_type="text/markdown",
        )
        Actor.log.info(
            f"Completed LLM API Pricing & Context Radar run: scanned={result.total_raw_scanned}, "
            f"returned={result.total_returned}, total_usd={result.billing.get('total_usd')}"
        )


def _should_use_apify_runtime(argv: Sequence[str]) -> bool:
    if argv:
        return False
    if os.environ.get("APIFY_IS_AT_HOME", "").strip().lower() in ("1", "true", "yes"):
        return True
    try:
        import apify  # noqa: F401  # type: ignore[import-not-found]
    except ImportError:
        return False
    return bool(os.environ.get("APIFY_DEFAULT_KEY_VALUE_STORE_ID"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    if _should_use_apify_runtime(effective_argv):
        asyncio.run(run_apify_actor())
        return 0
    return run_cli(effective_argv)


if __name__ == "__main__":
    raise SystemExit(main())
