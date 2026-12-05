# Core stack

Each step's endpoint and model was chosen by benchmarking against four earlier reports (details in [glasser-search.md](glasser-search.md) and [llm-models.md](llm-models.md)). All data comes from Glasser and every LLM call goes to Token360. Sonnet is only the reference in the benchmark, never a default.

| Step | Default | Cost | Benchmark result |
|---|---|---|---|
| Web search | Brave + Serper, merged | $0.002 / query | Tier-A recall 19% (best single API 15%) |
| Discovery top-up | Exa + `deepseek-v4.1-flash` | $0.007 / call | 0.77 overlap with Sonnet |
| Relevance scoring | `minimax-m3.1-flash` | $0.15 / $0.60 | Spearman 0.50 (Sonnet 0.49) |
| A / B / drop tiering | `glm-5.3-flash` | $0.15 / $0.50 | 82% match (Sonnet 80%) |
| Pitch angles | `minimax-m3.1-flash` | $0.15 / $0.60 | Blind score 7.2 / 10 (Sonnet 5.9) |
| LinkedIn / X | Free sources, then LinkedIn post search | $0–0.002 / creator | LinkedIn 9 / 23, X 4 / 8 match |
| Deep-dive evidence | Glasser search + Firecrawl | $0.01 / creator | 5 / 5 pages fetched |
| Deep-dive write-up | `deepseek-v4.1-flash` | $0.30 / $1.20 | 0 ungrounded quotes (Sonnet 0) |

LLM costs are USD per 1M tokens, input / output.

Exact endpoints and fallbacks:

- **Web search:** `anyapi:/brave.search` + `serper:/search`; falls back to `serper:/search` alone.
- **Discovery top-up:** `exa:/search?type=instant`; model set by `PITCHFINDER_DISCOVERY_MODEL`.
- **Relevance / tiering / pitch / write-up fallbacks:** `deepseek-v4.1-flash`, `glm-5.3`, `glm-5.3-flash`, `glm-5.3-flash` respectively.
- **LinkedIn / X:** Substack author data and the creator's own pages first (free); then `scrapecreators:/v1/linkedin/search/posts`; fallback `anyapi:/linkedin.search_profiles_thin` ($0.032, fewer hits). No LinkedIn match was clearly wrong.
- **Deep-dive evidence:** `firecrawl:/v2/scrape`; fallback `anyapi:/web.scrape`.

Benchmark spend (Glasser + Token360 list prices): search rounds $1.75, LinkedIn rounds
about $3.2 (including an over-budget apify round), search re-check $0.09, LLM model benchmark
$0.94 Token360 + $0.05 Glasser, plus a first LLM run lost to empty reasoning outputs (about $1).
