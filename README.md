<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="docs/hero.svg" alt="Creator Finder" width="100%" />
</p>

<p align="center">
  <strong>Creator Relationship Intelligence</strong>
</p>

<p align="center">
  <img alt="verification" src="https://img.shields.io/badge/verification-80_tests_passing-20c997?style=flat-square" />
  <img alt="runtime" src="https://img.shields.io/badge/runtime-Python_3.11-111827?style=flat-square" />
  <img alt="search" src="https://img.shields.io/badge/search-Glasser-2563eb?style=flat-square" />
  <img alt="license" src="https://img.shields.io/badge/license-MIT-6b7280?style=flat-square" />
</p>

> All data (search, page fetch, LinkedIn) comes from [Glasser](https://glasser.ai), one key for many data providers. The LLM runs on [Token360](https://www.token360.ai), with a benchmarked inexpensive model for each step. Contact lookup covers LinkedIn and X by default. See [Core stack](#core-stack).

# Creator Finder

> Find creators who already care about your category, have a real audience and are worth building a long-term relationship with.

| Input | Intelligence engine | Output |
|---|---|---|
| Brand positioning, themes, competitors and target platforms | Web discovery, content retrieval, relevance scoring, independence checks and LinkedIn / X lookup | Tier A/B creator list, recent work, pitch angles, LinkedIn / X |

For a product launch, Creator Finder discovers the newsletters, podcasts, YouTube channels and independent blogs most worth pitching. It produces a tiered list with LinkedIn / X, recent content and specific outreach angles.

> **Verification scope:** 78 automated tests pass locally. Glasser and LLM calls are mocked, so default CI makes no network calls. Every step's endpoint and model was benchmarked live against earlier reports ([benchmarks/](benchmarks/)), and one full campaign was run live with the defaults. Confirm the brand input, deep-dive limit and budget before running a live campaign.

---

## What it solves

Manual creator research is slow and inconsistent:

- It is difficult to know where to find creators who genuinely match the topic.
- A large candidate list does not distinguish independent thought leaders from content farms, competitors or commercial properties.
- Even a good match is not actionable without a contact path and a relevant angle.

Creator Finder automates the funnel: **discover → score → tier → verify → report**. One command produces an outreach-ready report in HTML, CSV and Markdown.

## Who it is for

Founder-led GTM, creator marketing, partnerships and communications teams. Each brand uses a reusable configuration file.

---

## Input

The only required input is `brands/<brand>.yaml`.

| Field | Purpose |
|---|---|
| `brand` | Brand name and report identifier |
| `one_liner` / `positioning` | Product definition and positioning used for scoring and classification |
| `themes` | Ordered discovery topics; put the most important first |
| `competitors` | Competitors and owned properties that should be excluded |
| `do_not` | Claims or angles the system must not invent |
| `platforms` | Target sources such as Substack, blogs, podcasts and YouTube |
| `contacts.email` | Default `false`: LinkedIn and X only. Set `true` to also look for emails |

Copy `brands/example.yaml` and fill it from approved brand materials. The brand files under `examples/brands/` are examples only.

### Writing a good brand file

The brand file is the whole brief, so its quality decides the result. Each field feeds a different step:

| Field | Used by | Write it like this |
|---|---|---|
| `one_liner` | scoring, tiering, pitch angles | One factual sentence: what it is and the result it gives. No slogans. |
| `positioning` | scoring, tiering, pitch angles | 4–8 sentences: the problem, who it is for, what is different and why, and the concrete domains it serves. This is what the LLM reads to judge whether a creator fits. |
| `themes` | discovery search queries | 6–10 short phrases a creator would actually write about, most important first. **Only the first `discovery.per_platform_queries` themes (default 4) are searched**, so order matters. Mix the category ("AI for science"), the technique ("test-time reasoning") and the outcome ("hallucination-free deep research"). |
| `competitors` | tiering (drop) | Direct competitors and their owned blogs or podcasts, so their own channels are dropped instead of pitched. |
| `do_not` | pitch angles | Claims you cannot back: metrics, customers, roadmap. The model will not invent them. |
| `platforms` | discovery | Only the channels you want: `substack`, `blog`, `podcast`, `youtube`. |

**Example: Apodex** (full file: [examples/brands/apodex.yaml](examples/brands/apodex.yaml))

```yaml
one_liner: "Apodex — Self-Evolving Heavy-Duty Solver. ... does the deep research to find one
  and checks every step so you can trust the result."
positioning: >
  A model that thinks, verifies, and rewrites itself ... Three pillars: Verified Reasoning,
  Causal Discovery, Self Evolution. Built for high-stakes domains: scientific research
  (biomedical, clinical reasoning, materials science, genomics) and enterprise
  (finance and risk, legal and compliance, software engineering).
themes:            # first 4 are searched by default
  - verifiable AI
  - heavy-duty solver
  - AI for science
  - self-evolving AI
  - post-training
  - reinforcement learning from verifiable rewards
  - test-time reasoning
competitors: [OpenAI o3 research, Gemini thinking, Kimi k2 thinking, axiommath.ai]
do_not: [fabricated benchmark numbers or percentages, named customers or logos]
```

Why it works: the positioning names concrete domains, so the tiering model can tell a biomedical-AI newsletter (relevant) from a generic AI-news roundup (weaker fit). The themes read like newsletter topics, not marketing taglines.

Common mistakes:

- **Themes that are slogans** ("the future of trustworthy AI"): nobody writes posts with that phrase, so search finds little. Use the words creators use.
- **Themes that are too broad** ("AI"): thousands of generic results crowd out the niche creators who matter.
- **A thin positioning** (one sentence): scoring has nothing to compare against, and tiering becomes noisy.
- **No competitors**: competitor-owned blogs and podcasts end up in Tier A.
- **Raise `per_platform_queries`** (for example to 6) if your best themes sit further down the list; each extra theme adds under $0.01 of search.

## Run a campaign

```bash
creatorfinder campaign brands/<brand>.yaml
```

`pitchfinder` remains available as a compatibility command; new documentation and automation should use `creatorfinder`.

Use `--budget 5` to cap deep dives or `--skip-discovery` to reuse an existing candidate set.

## How the funnel works

```text
1. Discover    Search the web through Glasser (Brave index merged with Google via Serper),
               then resolve candidate RSS feeds. Podcasts come from iTunes.
2. Retrieve    Pull each creator's recent first-party content, typically covering 90 days.
3. Score       Score each item for relevance and aggregate results by creator.
4. Classify    Assign Tier A, Tier B or drop.
   Contacts    Find LinkedIn and X for every A/B creator: first from the creator's own pages
               (Substack author data, links on the /about page or YouTube About tab; free),
               then, only if LinkedIn is still missing, a Glasser search for LinkedIn posts by
               the person behind the channel (~$0.002). The exact-name author behind most of
               the posts is taken as that person. X comes from free sources only; a
               publication's own X account is tagged as such.
5. Deep-dive   For top Tier-A creators: Glasser searches and page fetches become evidence;
               an LLM writes themes, quotes, stance, pitch hook and LinkedIn / X
               from that evidence only. Quotes and contacts not found in the evidence are dropped.
```

The classifier removes content farms, competitors and brand-owned commercial properties so the final list focuses on independent third parties.

## Core stack

Each step's endpoint and model was chosen by benchmarking against four earlier reports (details in [benchmarks/glasser-search.md](benchmarks/glasser-search.md) and [benchmarks/llm-models.md](benchmarks/llm-models.md)). All data comes from Glasser and every LLM call goes to Token360. Sonnet is only the reference in the benchmark, never a default.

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

## Output

Each campaign generates `reports/<brand>-<date>.html`, `.csv` and `.md` with the same core information:

- A Tier A/B list, with Tier A shown first and dropped candidates excluded
- A card for each creator explaining the fit, relevant recent work, contact path (LinkedIn > X) and two to three tailored pitch angles
- **Verified context (Glasser web search + LLM)** for selected high-priority creators: recent themes, sourced quotes, a pitch hook
- A flat CSV that can be moved directly into a spreadsheet or outreach workflow

## Example reports

Four real reports from earlier campaigns, viewable online:

| brand | creators (Tier A / B) | report |
|---|---|---|
| Apodex | 98 (42 / 56) | [view report](https://beizhangnina.github.io/creator-finder/examples/reports/apodex/report.html) · [source](examples/reports/apodex/report.html) |
| BlockRun | 145 (56 / 89) | [view report](https://beizhangnina.github.io/creator-finder/examples/reports/blockrun/report.html) · [source](examples/reports/blockrun/report.html) |
| Chen Institute | 156 (51 / 105) | [view report](https://beizhangnina.github.io/creator-finder/examples/reports/chen-institute/report.html) · [source](examples/reports/chen-institute/report.html) |
| Sonilo | 67 (12 / 55) | [view report](https://beizhangnina.github.io/creator-finder/examples/reports/sonilo/report.html) · [source](examples/reports/sonilo/report.html) |

They are masked for publication: emails and phone numbers are removed, LinkedIn and X handles are shortened to their first letter (for example `linkedin.com/in/j•••`, `@a•••`) and are not links, and each creator shows only the first pitch angle. Creator names, channels, tiers, scores, recent work and sourced quotes are as generated. A real run shows the full contacts and all angles.

---

## Individual commands

| Command | Purpose |
|---|---|
| `discover-web "<themes>" [--brand b.yaml]` | Discover creators and write candidate YAML; sources without a key are skipped |
| `load <yaml>` / `refresh` | Import creators and refresh their feeds |
| `search "<description>" [--output x.csv]` | Score and rank results, with CSV/HTML/Markdown export |
| `classify <search_id> --brand b.yaml` | Assign Tier A/B/drop automatically |
| `enrich-contacts <search_id> [--with-email] [--no-web-search]` | Find LinkedIn / X for A/B creators (`--with-email` adds email lookup) |
| `tier <search_id> <creator_id> <A\|B\|drop>` | Apply a persistent manual override |
| `deep-dive <search_id> --only <ids>` | Deeply verify selected creators |
| `discover-creators "<description>"` | Expand the seed library with Glasser semantic search + an LLM |
| `show <search_id> --output x.html` | Re-render a report based on the output extension |

## Configuration and keys

```bash
cp .env.example .env

GLASSER_API_KEY=        # Data: search, page fetch, LinkedIn. https://app.glasser.ai/keys
TOKEN360_API_KEY=       # LLM: scoring, tiering, pitch angles, deep-dive write-up. https://www.token360.ai
```

Optional settings (all have defaults; see `.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `GLASSER_SEARCH_PROVIDER` / `GLASSER_SEARCH_ENDPOINT` | `anyapi` / `/brave.search` | Primary search |
| `GLASSER_DISCOVERY_SUPPLEMENT` | `serper:/search` | Second index merged into discovery |
| `GLASSER_SEARCH_FALLBACK` | `serper:/search` | Used when the primary returns nothing; empty disables it |
| `GLASSER_FETCH_ENDPOINT` | `firecrawl:/v2/scrape` | Page fetch for deep-dive evidence |
| `GLASSER_LINKEDIN_SEARCH` | `scrapecreators:/v1/linkedin/search/posts` | LinkedIn lookup when free sources find none |
| `PITCHFINDER_RELEVANCE_MODEL` / `_CLASSIFY_` / `_PITCH_` / `_DEEPDIVE_` / `_DISCOVERY_MODEL` | see Core stack | Model per step |
| `OPENROUTER_API_KEY` / `LLM_API_KEY` + `LLM_BASE_URL` | empty | Use OpenRouter or any OpenAI-compatible gateway instead of Token360 |

In the brand file, `contacts.paid_linkedin` sets which tiers get the paid LinkedIn lookup: `AB` (default), `A` or `off`.

Store keys locally and never paste them into chat. `.env` is ignored by Git.

## Benchmark summary

Details in [benchmarks/glasser-search.md](benchmarks/glasser-search.md)): we tested 10 Glasser search endpoints. Using the creator lists from four earlier reports as the reference, `anyapi:/brave.search` had the best recall of any single endpoint. Merging it with `serper:/search` raises Tier-A recall from 15% to 19% for about $0.002 per query. Name-based LinkedIn / X web search is weak on every provider, so contacts now come from the creator's own pages first. That raised X matches against the reports from 1 of 8 to 4 of 8 at no search cost. For LinkedIn, the person behind the channel is found first (23 of 28 creators), then a search for LinkedIn posts by that name: the exact-name author behind most posts is that person. 9 of 23 matched the reports and none of the 4 differences was clearly wrong, at ~$0.002 per creator. Page fetch uses `firecrawl:/v2/scrape` (5/5 pages, about $0.001 each). Re-run the benchmark on new reports with `scripts/benchmark_search.py <reports folder>`.

## Cost

One live campaign with the defaults (`examples/brands/evermind.yaml`, `--budget 2`, 17 minutes) found 147 candidates, tiered A 24 / B 37, found LinkedIn for 20 and X for 12, and deep-dived 2.

| part | measured cost |
|---|---|
| Glasser: discovery, LinkedIn post search, deep-dive evidence | $0.13 |
| Token360: relevance scoring (`minimax-m3.1-flash`, 3,765 items; the bulk) | $0.63 |
| Token360: tiering, pitch angles, deep-dive write-up | $0.02 |
| **total** | **about $0.78** |

The LLM cost is computed from token usage at Token360 list prices and printed at the end of every campaign. Cost grows roughly with the number of content items fetched; each extra deep-dive adds about $0.02. With Sonnet for tiering, pitch and deep-dive, the same run would cost about $1–1.5.

## Test

```bash
uv pip install -e ".[dev]"
pytest
```

## License

MIT; see [LICENSE](LICENSE).
