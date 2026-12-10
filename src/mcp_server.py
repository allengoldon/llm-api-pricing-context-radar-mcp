"""Hosted HTTP and JSON-RPC 2.0 stdio MCP Server for LLM API Pricing & Context Radar."""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, IO, List, Mapping, Optional

from src import __version__
from src.billing import get_pricing_plan_dict
from src.engine import PricingRadarEngine
from src.models import RadarConfig, parse_optional_budget_usd
from src.sources import get_supported_sources_catalog

MCP_PROTOCOL_VERSION: str = "2024-11-05"
PACKAGE_ROOT: Path = Path(__file__).resolve().parent.parent


def _load_pricing_plan() -> Dict[str, Any]:
    plan_path = PACKAGE_ROOT / ".actor" / "pay_per_event_plan.json"
    if plan_path.is_file():
        return json.loads(plan_path.read_text(encoding="utf-8"))
    return get_pricing_plan_dict()


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "analyze_llm_pricing_radar",
        "description": (
            "Query official public JSON feeds (OpenRouter /api/v1/models and LiteLLM "
            "model_prices_and_context_window.json) to normalize input/output USD per 1M tokens, "
            "context window, max output tokens, capabilities (vision, tool_calling, "
            "structured_outputs, reasoning), FinOps value ranking, and monthly workload cost estimates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Official feeds to query: ['openrouter', 'litellm'].",
                },
                "providers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional provider slugs (e.g., openai, anthropic, google, deepseek).",
                },
                "query": {
                    "type": "string",
                    "description": "Optional substring filter matched against model ID, name, or provider.",
                },
                "modes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Model modes to include (e.g., ['chat'] or ['all']).",
                },
                "require_vision": {"type": "boolean", "default": False},
                "require_tool_calling": {"type": "boolean", "default": False},
                "require_structured_outputs": {"type": "boolean", "default": False},
                "require_reasoning": {"type": "boolean", "default": False},
                "min_context_window": {"type": "integer", "default": 0},
                "max_input_usd_per_1m": {"type": "number"},
                "max_output_usd_per_1m": {"type": "number"},
                "exclude_free": {"type": "boolean", "default": False},
                "exclude_dynamic_pricing": {"type": "boolean", "default": True},
                "deduplicate_canonical": {"type": "boolean", "default": True},
                "monthly_calls": {"type": "integer", "default": 10000},
                "avg_input_tokens_per_call": {"type": "integer", "default": 2000},
                "avg_output_tokens_per_call": {"type": "integer", "default": 500},
                "sort_by": {
                    "type": "string",
                    "description": "finops_value_desc, monthly_cost_asc, input_price_asc, output_price_asc, context_window_desc, capability_count_desc, model_asc.",
                    "default": "finops_value_desc",
                },
                "max_models": {"type": "integer", "default": 25},
                "max_budget_usd": {"type": "number"},
            },
        },
    },
    {
        "name": "lookup_model_pricing",
        "description": (
            "Search and compare exact USD per 1M token pricing, context window, max output tokens, "
            "capabilities, cross-feed discrepancies, and 10K-call monthly cost for a specific model "
            "(e.g., 'gpt-4o', 'claude-3.5-sonnet', 'deepseek-chat', 'gemini-2.5-pro')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Model ID or substring (e.g., 'openai/gpt-4o', 'deepseek-chat').",
                },
                "sources": {"type": "array", "items": {"type": "string"}},
                "monthly_calls": {"type": "integer", "default": 10000},
                "avg_input_tokens_per_call": {"type": "integer", "default": 2000},
                "avg_output_tokens_per_call": {"type": "integer", "default": 500},
                "max_models": {"type": "integer", "default": 10},
                "max_budget_usd": {"type": "number"},
            },
            "required": ["model"],
        },
    },
    {
        "name": "estimate_monthly_workload_cost",
        "description": (
            "Rank the lowest-cost and highest-FinOps-value LLM models for a custom monthly call "
            "volume and prompt/completion token profile (defaults to 10,000 calls/mo at 2,000 input "
            "+ 500 output tokens/call) with optional capability and context-window requirements."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "monthly_calls": {"type": "integer", "default": 10000},
                "avg_input_tokens_per_call": {"type": "integer", "default": 2000},
                "avg_output_tokens_per_call": {"type": "integer", "default": 500},
                "require_vision": {"type": "boolean", "default": False},
                "require_tool_calling": {"type": "boolean", "default": False},
                "require_structured_outputs": {"type": "boolean", "default": False},
                "require_reasoning": {"type": "boolean", "default": False},
                "min_context_window": {"type": "integer", "default": 0},
                "exclude_free": {"type": "boolean", "default": False},
                "providers": {"type": "array", "items": {"type": "string"}},
                "max_models": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "get_llm_pricing_brief",
        "description": (
            "Generate LLM_PRICING_BRIEF.md executive Markdown comparison table ranking models by "
            "FinOps value, capability filters, cross-feed price discrepancies, and 10K-call monthly cost."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sources": {"type": "array", "items": {"type": "string"}},
                "providers": {"type": "array", "items": {"type": "string"}},
                "query": {"type": "string"},
                "require_vision": {"type": "boolean", "default": False},
                "require_tool_calling": {"type": "boolean", "default": False},
                "require_structured_outputs": {"type": "boolean", "default": False},
                "require_reasoning": {"type": "boolean", "default": False},
                "min_context_window": {"type": "integer", "default": 0},
                "sort_by": {"type": "string", "default": "finops_value_desc"},
                "max_models": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "list_pricing_radar_sources",
        "description": (
            "List official unauthenticated public JSON feeds (OpenRouter & LiteLLM), DNS-pinned "
            "SSRF allowlist rules, FinOps scoring pillars, 10K-call default workload profile, and PPE rates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


RESOURCE_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "uri": "llm-pricing-radar://sources",
        "name": "Official Pricing Feeds & SSRF/Zero-PII Controls",
        "description": "Allowlisted OpenRouter & LiteLLM endpoints, FinOps pillars, and SSRF controls.",
        "mimeType": "application/json",
    },
    {
        "uri": "llm-pricing-radar://pricing",
        "name": "Pay-Per-Event Pricing Plan",
        "description": "Apify Pay-Per-Event (PPE) event definitions and USD rates.",
        "mimeType": "application/json",
    },
]


class PricingRadarMcpServer:
    """Stateless JSON-RPC 2.0 MCP Server wrapping PricingRadarEngine (stdio + HTTP)."""

    def __init__(self, engine: Optional[PricingRadarEngine] = None) -> None:
        self._engine = engine or PricingRadarEngine()

    def handle_request(self, request: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(request, Mapping):
            return self._error(None, -32600, "Invalid Request: expected JSON object.")

        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params") if isinstance(request.get("params"), Mapping) else {}

        if not isinstance(method, str) or not method:
            return self._error(req_id, -32600, "Invalid Request: missing method.")

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return self._result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": "llm-api-pricing-context-radar-mcp",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        if method == "resources/list":
            return self._result(req_id, {"resources": RESOURCE_DEFINITIONS})

        if method == "resources/read":
            return self._handle_resource_read(req_id, params)

        return self._error(req_id, -32601, f"Method not found: {method}")

    def _handle_tool_call(
        self, req_id: Any, params: Mapping[str, Any]
    ) -> Dict[str, Any]:
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            return self._error(req_id, -32602, "Tool arguments must be a JSON object.")

        env_ua = os.environ.get("LLM_PRICING_RADAR_USER_AGENT")

        if tool_name == "list_pricing_radar_sources":
            return self._tool_ok(req_id, get_supported_sources_catalog())

        if tool_name == "analyze_llm_pricing_radar":
            config = RadarConfig.from_input(arguments, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._tool_ok(req_id, result.to_summary_dict())

        if tool_name == "lookup_model_pricing":
            model_q = str(arguments.get("model") or "").strip()
            if not model_q:
                return self._error(req_id, -32602, "Missing required argument: model.")
            budget_usd = parse_optional_budget_usd(
                arguments.get("max_budget_usd", arguments.get("maxBudgetUsd"))
            )
            payload = self._engine.lookup_model(
                model_query=model_q,
                sources=arguments.get("sources"),
                monthly_calls=int(arguments.get("monthly_calls", 10_000)),
                avg_input_tokens_per_call=int(
                    arguments.get("avg_input_tokens_per_call", 2_000)
                ),
                avg_output_tokens_per_call=int(
                    arguments.get("avg_output_tokens_per_call", 500)
                ),
                max_models=int(arguments.get("max_models", 10)),
                max_budget_usd=budget_usd,
                user_agent=env_ua or "",
            )
            return self._tool_ok(req_id, payload)

        if tool_name == "estimate_monthly_workload_cost":
            merged_args = dict(arguments)
            merged_args.setdefault("sort_by", "monthly_cost_asc")
            merged_args.setdefault("max_models", 15)
            config = RadarConfig.from_input(merged_args, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._tool_ok(req_id, result.to_summary_dict())

        if tool_name == "get_llm_pricing_brief":
            config = RadarConfig.from_input(arguments, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._result(
                req_id,
                {
                    "content": [{"type": "text", "text": result.markdown_brief}],
                    "structuredContent": {
                        "run_timestamp": result.run_timestamp,
                        "total_returned": result.total_returned,
                        "billing": result.billing,
                        "markdown_brief": result.markdown_brief,
                    },
                    "isError": False,
                },
            )

        return self._error(req_id, -32602, f"Unknown tool: {tool_name}")

    def _tool_ok(self, req_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._result(
            req_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, indent=2, ensure_ascii=True),
                    }
                ],
                "structuredContent": payload,
                "isError": False,
            },
        )

    def _handle_resource_read(
        self, req_id: Any, params: Mapping[str, Any]
    ) -> Dict[str, Any]:
        uri = str(params.get("uri") or "").strip()
        if uri == "llm-pricing-radar://sources":
            text = json.dumps(
                get_supported_sources_catalog(), indent=2, ensure_ascii=True
            )
            return self._result(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
            )
        if uri == "llm-pricing-radar://pricing":
            text = json.dumps(_load_pricing_plan(), indent=2, ensure_ascii=True)
            return self._result(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
            )
        return self._error(req_id, -32602, f"Unknown resource URI: {uri}")

    def serve_stdio(
        self,
        stdin: Optional[IO[str]] = None,
        stdout: Optional[IO[str]] = None,
    ) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = self._error(None, -32700, f"Parse error: {exc}")
                out_stream.write(json.dumps(resp, ensure_ascii=True) + "\n")
                out_stream.flush()
                continue

            response = self.handle_request(request)
            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=True) + "\n")
                out_stream.flush()

    @staticmethod
    def _result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }


def make_mcp_http_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    engine: Optional[PricingRadarEngine] = None,
) -> ThreadingHTTPServer:
    """Create a Hosted/Streamable JSON-RPC 2.0 HTTP server wrapping PricingRadarMcpServer."""
    mcp = PricingRadarMcpServer(engine=engine)

    class _McpHttpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/health", "/healthz"):
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": "llm-api-pricing-context-radar-mcp",
                        "version": __version__,
                        "mcp_endpoint": "/mcp",
                    },
                )
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path not in ("/mcp", "/"):
                self._send_json(404, {"error": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return
            if length <= 0 or length > 1_048_576:
                self._send_json(400, {"error": "Invalid request body size"})
                return
            raw = self.rfile.read(length)
            try:
                req_obj = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    400,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                )
                return
            resp = mcp.handle_request(req_obj)
            if resp is None:
                self.send_response(204)
                self.end_headers()
                return
            self._send_json(200, resp)

    return ThreadingHTTPServer((host, port), _McpHttpHandler)


def run_mcp_stdio(engine: Optional[PricingRadarEngine] = None) -> int:
    server = PricingRadarMcpServer(engine=engine)
    server.serve_stdio()
    return 0


def run_mcp_http(
    host: str = "127.0.0.1",
    port: int = 8080,
    engine: Optional[PricingRadarEngine] = None,
) -> int:
    httpd = make_mcp_http_server(host=host, port=port, engine=engine)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
