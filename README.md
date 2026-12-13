# Official OpenRouter & LiteLLM Model Pricing, Context & FinOps Radar MCP

Query strictly official unauthenticated public JSON feeds (**OpenRouter `/api/v1/models`** and **LiteLLM `model_prices_and_context_window.json`**) to normalize **input/output USD per 1M tokens**, **context window**, **max output tokens**, **capabilities** (`vision`, `tool_calling`, `structured_outputs`, `reasoning`, `prompt_caching`), **0–100 FinOps value ranking**, **cross-feed price discrepancy**, and **10K-call monthly workload cost estimates** — packaged as an **Apify Store Actor (Pay-Per-Event)**, zero-dependency Python CLI, and **Hosted/Stdio Model Context Protocol (MCP) Server** (`uvx` zero-clone ready).

Built for **AI engineering teams, FinOps auditors, LLM router builders, procurement evaluators, and autonomous coding agents** that need live, machine-readable model pricing and capability telemetry without scraping or API keys.

---

## Official Public JSON Endpoints Queried (Zero Keys, Zero Scraping)

Every run queries strictly official unauthenticated public JSON feeds:

- `https://openrouter.ai/api/v1/models`
- `https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json`

### Normalized Capabilities & Fields

| Field Group | Normalized Attributes |
| --- | --- |
| **Identity & Mode** | `model_id`, `canonical_id`, `display_name`, `provider`, `mode` (`chat`, `embedding`, `image_generation`, `audio_speech`, `realtime`, `rerank`), `source_feeds`, `deprecation_date` |
| **Token Pricing (USD / 1M)** | `input_usd_per_1m`, `output_usd_per_1m`, `blended_usd_per_1m` (75% in / 25% out), `cache_read_usd_per_1m`, `is_free`, `is_dynamic_pricing`, `feed_price_discrepancy_pct` |
| **Context & Limits** | `context_window`, `max_output_tokens`, `input_modalities`, `output_modalities` |
| **Capabilities** | `supports_vision`, `supports_tool_calling`, `supports_structured_outputs`, `supports_reasoning`, `supports_prompt_caching`, `capability_count` |
| **10K-Call Monthly Cost** | `estimated_monthly_workload_usd` (configurable `monthlyCalls` × `avgInputTokensPerCall` + `avgOutputTokensPerCall`, default `10,000 × 2,000 in + 500 out` = `20M in + 5M out`), `estimated_10k_calls_standard_usd` |
| **FinOps Ranking** | `finops_value_score` (`0–100`), `finops_tier` (`ULTRA_VALUE`, `HIGH_VALUE`, `BALANCED`, `PREMIUM`, `DYNAMIC_OR_UNPRICED`), `score_breakdown` |

---

## 0–100 FinOps Value Scoring Pillars

1. **Cost Efficiency (`0–45` pts):** Log-scaled inverse of `blended_usd_per_1m` (`0.75 * input + 0.25 * output`), rewarding ultra-low-cost high-efficiency inference while preserving strict separation for dynamic (`-1`) routers.
2. **Context & Output Headroom (`0–25` pts):** Up to `17` pts for context window (`>=1M` -> 17, `>=200K` -> 14, `>=128K` -> 12) plus up to `8` pts for `max_output_tokens` (`>=32K` -> 8).
3. **Capability Breadth (`0–20` pts):** Weighted coverage across `tool_calling` (+6), `structured_outputs` (+5), `vision` (+4), `reasoning` (+3), and `prompt_caching` (+2).
4. **Cross-Feed Verification & Completeness (`0–10` pts):** Verified across both OpenRouter and LiteLLM (+5), complete context + max output metadata (+3), and active non-deprecated status (+2).

---

## Security & Compliance by Design

- **DNS-Pinned HTTPS SSRF Allowlist:** Strictly enforces `https://` on port `443` and restricts requests exclusively to exact host+path pairs: `openrouter.ai/api/v1/models` and `raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json`. Resolves DNS prior to connection, pins public IP addresses at the TLS/socket layer, and blocks loopback, RFC 1918 private networks, CGNAT (`100.64.0.0/10`), link-local, cloud IMDS (`169.254.169.254`, `fd00:ec2::254`), obfuscated IP literals, single-label internal hostnames, query/fragment injection, and off-allowlist redirects.
- **32 MiB Bounded Reads:** Enforces a strict `32 MiB` ceiling on both raw HTTP streams and gzip/deflate decompression.
- **Graceful Non-Bypass Handling:** If an endpoint returns HTTP `401`/`403`/`404`/`429`, non-JSON content, or times out, no bypass is attempted; feed availability is cleanly recorded in `feeds_status` with structured diagnostics.
- **Zero-PII Scrubbing:** Recursively strips sensitive keys and scrubs email addresses, phone numbers, SSNs, ZIP+4, street addresses, and token-like strings from upstream descriptions and error messages.

---

## Pay-Per-Event (PPE) Pricing

| Event Name | Description | Unit Price (USD) |
| --- | --- | ---: |
| `actor-start` | Charged once per Actor run initialization | `$0.005` |
| `pricing-feed-query` | Charged per official pricing feed queried (OpenRouter / LiteLLM) | `$0.005` |
| `model-record-emitted` | Charged per normalized, FinOps-scored model record emitted | `$0.001` |

Example default run (both feeds + top 25 ranked models): `$0.005 + 2 × $0.005 + 25 × $0.001 = $0.040`.

---

## Output Artifacts

1. **Apify Dataset (`items`):** Normalized per-model JSON records (`input_usd_per_1m`, `output_usd_per_1m`, `blended_usd_per_1m`, `estimated_monthly_workload_usd`, `context_window`, `max_output_tokens`, `capabilities`, `finops_value_score`, `finops_tier`, `feed_price_discrepancy_pct`).
2. **Key-Value Store `OUTPUT`:** Full JSON summary report with `feeds_status`, `workload_profile`, `tier_counts`, `cheapest_model_id`, `top_finops_model_id`, PPE `billing`, and `signals`.
3. **Key-Value Store `LLM_PRICING_BRIEF.md`:** Executive Markdown comparison table, capability spotlights, and cross-feed price discrepancy report.

---

## Local CLI & Zero-Clone `uvx` Usage

No third-party dependencies are required for CLI or MCP server mode (Python 3.9+ standard library only).

```bash
# Run zero-clone via uvx directly from GitHub
uvx --from git+https://github.com/allengoldon/llm-api-pricing-context-radar-mcp \
  llm-api-pricing-context-radar-mcp --require-tools --require-structured --min-context 128000 --format markdown

# Local CLI run exporting JSON + LLM_PRICING_BRIEF.md for a 10K-call monthly workload
python3 -B -m src.main \
  --monthly-calls 10000 \
  --avg-input-tokens 2000 \
  --avg-output-tokens 500 \
  --max-models 25 \
  --output-json ./out/llm_pricing.json \
  --output-md ./out/LLM_PRICING_BRIEF.md
```

---

## MCP Server Integration (Stdio & Hosted HTTP)

Start over stdio:

```bash
python3 -B -m src.main --mcp
```

Or via zero-clone `uvx` in Claude Desktop / Cursor / Windsurf:

```json
{
  "mcpServers": {
    "llm-api-pricing-context-radar": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/allengoldon/llm-api-pricing-context-radar-mcp",
        "llm-api-pricing-context-radar-mcp",
        "--mcp"
      ]
    }
  }
}
```

Or start Hosted JSON-RPC 2.0 HTTP mode (`/mcp` and `/health`):

```bash
python3 -B -m src.main --mcp-http --http-host 127.0.0.1 --http-port 8080
```

### Exposed MCP Tools & Resources

- **Tools:** `analyze_llm_pricing_radar`, `lookup_model_pricing`, `estimate_monthly_workload_cost`, `get_llm_pricing_brief`, `list_pricing_radar_sources`
- **Resources:** `llm-pricing-radar://sources`, `llm-pricing-radar://pricing`

---

## Testing

```bash
python3 -B -m unittest discover -s tests -v
```

---

## Hosted Cloud MCP & Companion DevPulse Labs Tools

- **Run Hosted on Apify Store:** [Apify Actor (`devpulse_labs/llm-api-pricing-context-radar-mcp`)](https://apify.com/devpulse_labs/llm-api-pricing-context-radar-mcp) — Pay-Per-Event pricing with a free tier.
- **One-Click Hosted MCP Endpoint:** [`https://mcp.apify.com/?actors=devpulse_labs/llm-api-pricing-context-radar-mcp`](https://mcp.apify.com/?actors=devpulse_labs/llm-api-pricing-context-radar-mcp) *(connect Claude Desktop, Cursor, or Windsurf using your Apify API token via `@apify/actors-mcp-server`).*
- **Build Your Own Hardened MCP Servers:** [**MCP Server & AI Agent Guardrail Production Starter Kit (`$29` Starter / `$49` Pro)**](https://havsoul.gumroad.com/l/mcp-production-starter-kit) — 5 Python stdlib & TypeScript ESM `stdio` + Streamable HTTP templates with SSRF DNS-pinning, token-bucket rate limiting, prompt-injection quarantine, and micro-USD budget circuit breakers.
- **Clip Web Tables & Technical Docs Offline:** [**Web Table & Docs Clipper Pro (`$19` Personal / `$49` Team)**](https://havsoul.gumroad.com/l/web-table-docs-clipper-pro) — 100% client-side Chrome extension (`connect-src 'none'`) exporting HTML tables (`colspan`/`rowspan`) & docs to GFM Markdown, deduplicated JSON, and Excel-safe UTF-8 CSV.
- **Audit Websites for AI Search (GEO/SEO):** [**AI Search GEO/SEO Agency Delivery Kit (`$29` Solo / `$59` Agency)**](https://havsoul.gumroad.com/l/ai-geo-audit-agency-kit) + free browser [**DevPulse GEO Tools (`llms.txt`, 14 AI Bots `robots.txt` & JSON-LD)**](https://allengoldon.github.io/llms-txt-geo-tools/).
- **Save 60%+ With the Flagship Bundle:** [**DevPulse All-Access Bundle (`$99` Solo / `$149` Agency Unlimited)**](https://havsoul.gumroad.com/l/devpulse-all-access-bundle) **(`LIVE!`)** — flagship B2B engineering kits + Unified Audit Runner + All-18 Live Apify MCP Enterprise Bridge.
- **Full Ecosystem Hub:** Explore all 24 MCP servers (18 live on Apify), 13 live Gumroad packs, 16 zero-upload browser suites, 2 live Chrome Web Store extensions, and 1 GitHub Action at [github.com/allengoldon](https://github.com/allengoldon).
