# Core stack

Each step's endpoint and model was chosen by benchmarking against four earlier reports (details in [glasser-search.md](glasser-search.md) and [llm-models.md](llm-models.md)). All data comes from Glasser and every LLM call goes to Token360. Sonnet is only the reference in the benchmark, never a default.

| step | Glasser endpoint or Token360 model | price | quality vs baseline | alternative / fallback |
|---|---|---|---|---|
| discovery: web search | `anyapi:/brave.search` merged with `serper:/search` | ~$0.002 per query (both) | Tier-A recall 19%; best single endpoint 15% | `serper:/search` when the primary is empty |
| discovery: top-up when recall is low | `exa:/search?type=instant` + `deepseek-v4.1-flash` extraction | $0.007/call; $0.30 / $1.20 | overlap with Sonnet's extraction 0.77 | set `PITCHFINDER_DISCOVERY_MODEL` |
| relevance scoring | `minimax-m3.1-flash` | $0.15 / $0.60 | Spearman with the reports 0.50 (Sonnet 0.49) | `deepseek-v4.1-flash` |
| A / B / drop tiering | `glm-5.3-flash` | $0.15 / $0.50 | agrees with the reports 82% (Sonnet 80%) | `glm-5.3` |
| pitch angles | `minimax-m3.1-flash` | $0.15 / $0.60 | blind judge 7.2/10 (Sonnet's own 5.9) | `glm-5.3-flash` |
| contacts: LinkedIn / X | free: Substack data, the creator's own pages; if LinkedIn is still missing, LinkedIn post search `scrapecreators:/v1/linkedin/search/posts` | free; ~$0.002 per creator | LinkedIn: 9 of 23 same as the reports, none clearly wrong; X: 4 of 8 | `anyapi:/linkedin.search_profiles_thin` ($0.032, fewer hits) |
| deep-dive evidence | Glasser search + `firecrawl:/v2/scrape` | ~$0.01 per creator | 5/5 pages fetched | `anyapi:/web.scrape` |
| deep-dive write-up | `deepseek-v4.1-flash` | $0.30 / $1.20 | 0 quotes not found in the evidence (Sonnet 0) | `glm-5.3-flash` |

LLM prices are USD per 1M tokens, input / output.

Benchmark spend (Glasser + Token360 list prices): search rounds $1.75, LinkedIn rounds
about $3.2 (including an over-budget apify round), search re-check $0.09, LLM model benchmark
$0.94 Token360 + $0.05 Glasser, plus a first LLM run lost to empty reasoning outputs (about $1).
