# LLM model benchmark (Token360)

How we picked the model for each LLM step. Run on 2026-12-05 through Token360's
OpenAI-compatible API, with `scripts/benchmark_llm.py` on the four earlier campaign reports
(466 creators, 1,001 scored items). Six inexpensive candidates were tested; Claude Sonnet 4.6
is the **reference only**. It is not a default for any step.

- Thinking is turned off (`reasoning: {enabled: false}`) where a model allows it, else set to
  `low`. Without this, reasoning models spend the whole output budget on thinking and return
  nothing; an earlier run failed that way and is not reported here.
- Prices are Token360 list prices in USD per 1M tokens, input / output.
- Rule: per step, the cheapest model within about 5 points of Sonnet. Where a slightly dearer
  model is clearly better at a negligible cost per campaign, that is noted.
- LLM spend for this run: **$0.94** (Sonnet $0.52 of it). Glasser spend: $0.05 (deep-dive
  evidence and discovery searches, shared by all models).

## Choice per step

| step | model | $/1M in / out | quality vs reference | runner-up |
|---|---|---|---|---|
| relevance scoring (per item, high volume) | `minimax-m3.1-flash` | 0.15 / 0.60 | Spearman with the reports 0.50 (Sonnet 0.49) | `deepseek-v4.1-flash` 0.46 |
| A / B / drop tiering | `glm-5.3-flash` | 0.15 / 0.50 | agrees with the reports 82% (Sonnet 80%) | `glm-5.3` 82% at 9× the price |
| pitch angles | `minimax-m3.1-flash` | 0.15 / 0.60 | blind judge 7.2 / 10 (Sonnet's own angles 5.9) | `glm-5.3-flash` 6.1 |
| deep-dive write-up | `deepseek-v4.1-flash` | 0.30 / 1.20 | 9 quotes kept, 0 dropped as ungrounded (Sonnet 10 / 0) | `glm-5.3-flash` 9 / 1 |
| fallback discovery extraction | `deepseek-v4.1-flash` | 0.30 / 1.20 | overlap with Sonnet 0.77 (Jaccard), best candidate | `minimax-m3` 0.73 |

Notes:

- **Pitch:** by the strict cheapest-within-5-points rule this would be `glm-5.3-flash`
  (6.1 vs Sonnet's 5.9). `minimax-m3.1-flash` has the same input price and +$0.10 per 1M output
  tokens, about $0.01 more per campaign, and scored 1.1 points higher, so it is the default.
- **Deep-dive:** "quotes dropped" counts quotes the model wrote that were not found in the
  evidence. They are removed before the report, but a model that invents fewer is safer.
  `deepseek-v4.1-flash` was the only candidate with zero, like Sonnet. Only 3 creators were
  tested, so treat this as a small sample.
- **Relevance:** Sonnet itself agrees with the old reports at only 0.49, because those reports
  were scored by a different model. Spearman with Sonnet is also shown below.

## Full results

### Relevance scoring (48 report items)

| model | $/1M in / out | Spearman vs report | Spearman vs reference | mean abs diff vs ref | failed |
|---|---|---|---|---|---|
| glm-5.3-flash | $0.15 / $0.50 | 0.20 | 0.70 | 12.8 | 0 |
| glm-5.3 | $1.40 / $4.40 | 0.31 | 0.63 | 14.0 | 0 |
| **minimax-m3.1-flash** | $0.15 / $0.60 | **0.50** | 0.69 | 12.5 | 0 |
| minimax-m3 | $0.60 / $2.40 | 0.34 | 0.55 | 20.2 | 0 |
| deepseek-v4.1-flash | $0.30 / $1.20 | 0.46 | 0.68 | 12.6 | 0 |
| deepseek-v4-pro | $1.32 / $3.96 | 0.39 | 0.52 | 21.7 | 0 |
| claude-sonnet-4-6 (reference) | $3.00 / $15.00 | 0.49 | 1.00 | 0.0 | 0 |

### A / B / drop tiering (40 report creators, half A, half B)

| model | $/1M in / out | agrees with report | agrees with reference | dropped |
|---|---|---|---|---|
| **glm-5.3-flash** | $0.15 / $0.50 | **82%** | 78% | 1 |
| glm-5.3 | $1.40 / $4.40 | 82% | 80% | 1 |
| minimax-m3.1-flash | $0.15 / $0.60 | 75% | 70% | 2 |
| minimax-m3 | $0.60 / $2.40 | 80% | 70% | 1 |
| deepseek-v4.1-flash | $0.30 / $1.20 | 70% | 80% | 3 |
| deepseek-v4-pro | $1.32 / $3.96 | 68% | 65% | 3 |
| claude-sonnet-4-6 (reference) | $3.00 / $15.00 | 80% | 100% | 3 |

### Pitch angles (8 creators, blind judge = Sonnet)

| model | $/1M in / out | judge score (1-10) | angles per creator | empty |
|---|---|---|---|---|
| glm-5.3-flash | $0.15 / $0.50 | 6.1 | 2.9 | 0 |
| glm-5.3 | $1.40 / $4.40 | 6.8 | 3.0 | 0 |
| **minimax-m3.1-flash** | $0.15 / $0.60 | **7.2** | 2.9 | 0 |
| minimax-m3 | $0.60 / $2.40 | 7.1 | 3.0 | 0 |
| deepseek-v4.1-flash | $0.30 / $1.20 | 5.6 | 3.0 | 0 |
| deepseek-v4-pro | $1.32 / $3.96 | 6.1 | 2.9 | 0 |
| claude-sonnet-4-6 (reference) | $3.00 / $15.00 | 5.9 | 2.2 | 2 |

### Deep-dive write-up (3 creators, same Glasser evidence for every model)

| model | $/1M in / out | valid JSON | quotes kept | quotes dropped as ungrounded | themes | pitch hook | LinkedIn/X |
|---|---|---|---|---|---|---|---|
| glm-5.3-flash | $0.15 / $0.50 | 3/3 | 9 | 1 | 5.0 | 3/3 | 2/3 |
| glm-5.3 | $1.40 / $4.40 | 3/3 | 6 | 4 | 5.0 | 3/3 | 3/3 |
| minimax-m3.1-flash | $0.15 / $0.60 | 3/3 | 8 | 4 | 5.0 | 3/3 | 1/3 |
| minimax-m3 | $0.60 / $2.40 | 3/3 | 10 | 1 | 5.0 | 3/3 | 1/3 |
| **deepseek-v4.1-flash** | $0.30 / $1.20 | 3/3 | 9 | **0** | 5.3 | 3/3 | 3/3 |
| deepseek-v4-pro | $1.32 / $3.96 | 3/3 | 3 | 5 | 5.0 | 3/3 | 1/3 |
| claude-sonnet-4-6 (reference) | $3.00 / $15.00 | 3/3 | 10 | 0 | 5.0 | 3/3 | 2/3 |

### Fallback discovery extraction (2 launch briefs, same Glasser results)

| model | $/1M in / out | creators returned | overlap with reference (Jaccard) |
|---|---|---|---|
| glm-5.3-flash | $0.15 / $0.50 | 7 | 0.64 |
| glm-5.3 | $1.40 / $4.40 | 9 | 0.54 |
| minimax-m3.1-flash | $0.15 / $0.60 | 10 | 0.62 |
| minimax-m3 | $0.60 / $2.40 | 8 | 0.73 |
| **deepseek-v4.1-flash** | $0.30 / $1.20 | 12 | **0.77** |
| deepseek-v4-pro | $1.32 / $3.96 | 16 | 0.69 |
| claude-sonnet-4-6 (reference) | $3.00 / $15.00 | 11 | 1.00 |

### Tokens and cost

| model | calls | input tokens | output tokens | cost |
|---|---|---|---|---|
| claude-sonnet-4-6 | 119 | 112,029 | 12,469 | $0.5231 |
| deepseek-v4-pro | 65 | 66,816 | 10,677 | $0.1305 |
| deepseek-v4.1-flash | 65 | 66,816 | 11,339 | $0.0337 |
| glm-5.3 | 65 | 67,156 | 11,819 | $0.1460 |
| glm-5.3-flash | 65 | 67,156 | 11,313 | $0.0157 |
| minimax-m3 | 65 | 75,950 | 9,092 | $0.0674 |
| minimax-m3.1-flash | 65 | 77,611 | 18,384 | $0.0227 |

Sonnet made 54 more calls than the others because it was also the pitch judge. The chosen models list at 1/10 to 1/25 of Sonnet's price.

## Re-run

```bash
set -a; . ./.env; set +a          # TOKEN360_API_KEY, GLASSER_API_KEY
python scripts/benchmark_llm.py "<reports folder>" --max-spend 3
```

`--half` halves the samples; `--models` and `--stages` narrow the run. The script stops calling
the LLM once spend, computed from real token usage at list prices, reaches `--max-spend`.
