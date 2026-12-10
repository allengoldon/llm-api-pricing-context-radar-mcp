"""Unit tests for MCP stdio/HTTP server, CLI, and Apify schema contracts."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from src.engine import PricingRadarEngine
from src.main import run_cli
from src.mcp_server import PricingRadarMcpServer, make_mcp_http_server
from src.models import LITELLM_FEED_URL, OPENROUTER_FEED_URL
from tests.test_engine_and_scoring import (
    SAMPLE_LITELLM_PAYLOAD,
    SAMPLE_OPENROUTER_PAYLOAD,
    _StubFetcher,
    _fixed_now,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class McpCliAndSchemaTests(unittest.TestCase):
    def _stub_engine(self) -> PricingRadarEngine:
        return PricingRadarEngine(
            fetcher=_StubFetcher(
                {
                    OPENROUTER_FEED_URL: SAMPLE_OPENROUTER_PAYLOAD,
                    LITELLM_FEED_URL: SAMPLE_LITELLM_PAYLOAD,
                }
            ),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )

    def test_mcp_stdio_protocol_and_all_tools(self) -> None:
        server = PricingRadarMcpServer(engine=self._stub_engine())
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "llm-pricing-radar://pricing"},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "lookup_model_pricing",
                    "arguments": {"model": "gpt-4o"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "estimate_monthly_workload_cost",
                    "arguments": {"monthly_calls": 10000, "require_tool_calling": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "get_llm_pricing_brief",
                    "arguments": {"max_models": 10},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "list_pricing_radar_sources",
                    "arguments": {},
                },
            },
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()
        server.serve_stdio(stdin=stdin, stdout=stdout)

        responses = [json.loads(line) for line in stdout.getvalue().strip().splitlines()]
        self.assertEqual(len(responses), 8)
        self.assertEqual(
            responses[0]["result"]["serverInfo"]["name"],
            "llm-api-pricing-context-radar-mcp",
        )
        tool_names = [t["name"] for t in responses[1]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "analyze_llm_pricing_radar",
                "lookup_model_pricing",
                "estimate_monthly_workload_cost",
                "get_llm_pricing_brief",
                "list_pricing_radar_sources",
            ],
        )

        pricing = json.loads(responses[3]["result"]["contents"][0]["text"])
        self.assertEqual(pricing["pricingModel"], "PAY_PER_EVENT")

        lookup = responses[4]["result"]["structuredContent"]
        self.assertEqual(lookup["total_returned"], 1)
        self.assertEqual(lookup["signals"][0]["model_id"], "openai/gpt-4o")

        workload = responses[5]["result"]["structuredContent"]
        self.assertEqual(workload["cheapest_model_id"], "gemini/gemini-2.5-flash")

        brief_text = responses[6]["result"]["content"][0]["text"]
        self.assertIn("LLM_PRICING_BRIEF.md", brief_text)

        catalog = responses[7]["result"]["structuredContent"]
        self.assertEqual(len(catalog["official_feeds"]), 2)

    def test_mcp_http_server_health_and_rpc(self) -> None:
        httpd = make_mcp_http_server(host="127.0.0.1", port=0, engine=self._stub_engine())
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["server"], "llm-api-pricing-context-radar-mcp")

            payload = json.dumps(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                rpc = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(rpc["result"]["tools"]), 5)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_cli_exports_json_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_json = Path(tmpdir) / "pricing.json"
            out_md = Path(tmpdir) / "LLM_PRICING_BRIEF.md"
            rc = run_cli(
                [
                    "--monthly-calls",
                    "10000",
                    "--output-json",
                    str(out_json),
                    "--output-md",
                    str(out_md),
                    "--format",
                    "markdown",
                ],
                engine=self._stub_engine(),
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_json.is_file())
            self.assertTrue(out_md.is_file())
            parsed = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["total_returned"], 3)
            self.assertIn("LLM_PRICING_BRIEF.md", out_md.read_text(encoding="utf-8"))

    def test_apify_schemas_and_packaging_contracts(self) -> None:
        actor_json = json.loads(
            (PACKAGE_ROOT / ".actor" / "actor.json").read_text(encoding="utf-8")
        )
        self.assertEqual(actor_json["name"], "llm-api-pricing-context-radar-mcp")
        self.assertEqual(actor_json["actorSpecification"], 1)

        # CRITICAL: dataset_schema.json must set "fields": {} so Apify Cloud Build passes
        dataset_schema = json.loads(
            (PACKAGE_ROOT / ".actor" / "dataset_schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(dataset_schema["fields"], {})

        output_schema = json.loads(
            (PACKAGE_ROOT / ".actor" / "output_schema.json").read_text(encoding="utf-8")
        )
        self.assertIn("LLM_PRICING_BRIEF.md", output_schema["properties"]["brief"]["template"])

        pyproject = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("[project.scripts]", pyproject)
        self.assertIn("llm-api-pricing-context-radar-mcp", pyproject)

        glama = json.loads((PACKAGE_ROOT / "glama.json").read_text(encoding="utf-8"))
        self.assertIn("allengoldon", glama["maintainers"])


if __name__ == "__main__":
    unittest.main()
