<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <img src="docs/hero.svg" alt="Creator Finder" width="100%" />
</p>

<p align="center">
  <strong>创作者关系情报 · Creator Relationship Intelligence</strong>
</p>

<p align="center">
  <img alt="verification" src="https://img.shields.io/badge/verification-80_tests_passing-20c997?style=flat-square" />
  <img alt="runtime" src="https://img.shields.io/badge/runtime-Python_3.11-111827?style=flat-square" />
  <img alt="search" src="https://img.shields.io/badge/search-Glasser-2563eb?style=flat-square" />
  <img alt="license" src="https://img.shields.io/badge/license-MIT-6b7280?style=flat-square" />
</p>

> 数据（搜索、抓页、LinkedIn）全部走 [Glasser](https://glasser.ai)，一个 key 用多家数据源；LLM 走 [Token360](https://www.token360.ai)，每一步用实测选出的低价模型；联系方式默认找 LinkedIn 和 X。见下文[核心技术栈](#核心技术栈)。

# Creator Finder

> 找到那些已经在关注你的品类、拥有真实受众且值得建立长期关系的 creator。

| 输入 | Intelligence engine | 输出 |
|---|---|---|
| 品牌定位、主题、竞品与平台范围 | 全网发现、内容抓取、相关性评分、独立性核验、LinkedIn / X 查找 | A/B 分层 creator list、近期作品、pitch angle、LinkedIn / X |

给一个产品发布，自动找出**最值得 pitch 的 newsletter / podcast / YouTuber / 博客**，并产出带 LinkedIn / X、近期作品和 pitch angle 的分层名单。

> **Verification scope**：本地已通过 78 项自动化测试（Glasser 与 LLM 调用全部 mock，不在默认 CI 中联网）。每一步的接口和模型都在旧报告上做过真实测评（[benchmarks/](benchmarks/)），并用默认配置真实跑过一次完整 campaign。正式 campaign 前应确认品牌输入、深验数量和预算。

---

## 这是做什么的 / 解决什么问题

发布一个新产品时,你想找媒体/创作者帮你传播。手工找的痛点是:

- 不知道**去哪找**对题的独立创作者;
- 找到一堆,但分不清谁是**真·中立 thought leader**,谁是内容农场 / 竞品 / 自家带货的商业站;
- 找到了也不知道**怎么联系**、**该说什么**。

Creator Finder 把这件事自动化：**全网发现 → 打分 → 分层 → 深度核验 → 出名单**。一条命令产出可以直接拿去建联的 A/B 分层报告（HTML + CSV + Markdown）。

## 谁用

你自己(或同事)——给任意一个产品/品牌跑一次,拿到一份 outreach 名单。每个品牌一个配置文件,可重复复用。

---

## 你要给的 input

只有一个:**一个品牌配置文件 `brands/<brand>.yaml`**。里面写清楚:

| 字段 | 说明 |
|---|---|
| `brand` | 品牌名(报告文件名用) |
| `one_liner` / `positioning` | 产品是做什么的、怎么定位(喂给打分和分层) |
| `themes` | 关键词主题(全网发现就按这些去搜,前几个最重要) |
| `competitors` | 竞品名(分层时会自动 drop 掉竞品及其自营媒体) |
| `do_not` | 红线(pitch angle 里不能编造的东西) |
| `platforms` | 要找的平台:substack / blog / podcast / youtube |
| `contacts.email` | 默认 `false`:只找 LinkedIn / X;设为 `true` 才找邮箱 |

复制 `brands/example.yaml`，根据你的品牌材料填写；`examples/brands/` 下的品牌配置仅作参考。

> 一次性配置:把 API key 填进 `.env`(见下文)。

### 怎样写好品牌配置

品牌配置就是全部的需求说明，写得好不好直接决定结果。每个字段影响不同的步骤：

| 字段 | 用在哪一步 | 怎么写 |
|---|---|---|
| `one_liner` | 打分、分层、pitch | 一句事实描述：产品是什么、带来什么结果。不要写口号。 |
| `positioning` | 打分、分层、pitch | 4–8 句：解决什么问题、给谁用、哪里不同以及为什么、具体服务哪些领域。LLM 靠它判断一个创作者是否对题。 |
| `themes` | 发现阶段的搜索词 | 6–10 个创作者真的会写的短语，最重要的放前面。**默认只搜前 `discovery.per_platform_queries` 个（默认 4 个）**，所以顺序很重要。混合品类（"AI for science"）、技术（"test-time reasoning"）和效果（"hallucination-free deep research"）。 |
| `competitors` | 分层（drop） | 直接竞品，以及它们自营的博客或播客，这样它们的渠道会被 drop，而不是被当成 pitch 对象。 |
| `do_not` | pitch | 你拿不出证据的说法：数字、客户、路线图。模型不会编造这些。 |
| `platforms` | 发现 | 只写你要的渠道：`substack`、`blog`、`podcast`、`youtube`。 |

**示例：Apodex**（完整文件：[examples/brands/apodex.yaml](examples/brands/apodex.yaml)）

```yaml
one_liner: "Apodex — Self-Evolving Heavy-Duty Solver. ... does the deep research to find one
  and checks every step so you can trust the result."
positioning: >
  A model that thinks, verifies, and rewrites itself ... Three pillars: Verified Reasoning,
  Causal Discovery, Self Evolution. Built for high-stakes domains: scientific research
  (biomedical, clinical reasoning, materials science, genomics) and enterprise
  (finance and risk, legal and compliance, software engineering).
themes:            # 默认只搜前 4 个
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

好在哪里：positioning 写出了具体领域，分层模型就能分清一个生物医药 AI 的 newsletter（对题）和一个泛 AI 新闻汇总（不太对题）。themes 读起来像 newsletter 的选题，而不是广告语。

常见问题：

- **themes 写成口号**（"the future of trustworthy AI"）：没人会用这种说法写文章，搜不到什么。要用创作者自己会用的词。
- **themes 太宽**（"AI"）：大量泛泛的结果会把真正重要的垂直创作者挤掉。
- **positioning 太单薄**（只有一句）：打分没有参照，分层结果会很乱。
- **不写 competitors**：竞品自营的博客和播客会混进 A 档。
- **最好的 themes 排在后面**时，把 `per_platform_queries` 调大（比如 6）；每多一个 theme，搜索多花不到 $0.01。

## 一条命令跑完

```bash
creatorfinder campaign brands/<brand>.yaml
```

`pitchfinder` 作为兼容命令保留；新的文档和自动化建议使用 `creatorfinder`。

想省钱/提速:`--budget 5`(限制深验数量)、`--skip-discovery`(复用已有库)。

## 中间发生了什么(5 步)

```
1. 发现   discover-web —— 通过 Glasser 全网搜(Brave 索引 + Google/Serper 合并),
            按 themes 捞候选创作者,解析出他们的 RSS feed;podcast 走 iTunes
2. 抓取   refresh —— 拉每个创作者自己 feed 的近 90 天真实发文
3. 打分   search —— 给每篇内容打 0-100 相关性分,聚合到创作者
4. 分层   classify —— 判 A / B / drop:
            · drop 内容农场、竞品、自家带货的商业站(只留中立第三方)
            · A = 强烈推荐建联,B = 可以建联
   联系   enrich-contacts —— 给每个 A/B 找 LinkedIn 和 X:先读创作者自己的页面
            (Substack 作者数据、/about 页或 YouTube About 上的链接,免费),
            LinkedIn 还缺时,用 Glasser 搜这个人名字的 LinkedIn 帖子(约 $0.002/人),
            同名作者发了其中大部分帖子的就是本人;X 只用免费来源,
            刊物自己的官方号会标出来
5. 深验   deep-dive —— 对 Tier-A 头部:Glasser 搜索 + 抓取页面作为证据,
            再由 LLM 只根据证据写近期主题、原话、立场、pitch hook、LinkedIn / X;
            证据里找不到的引语和联系方式会被丢掉
```

## 核心技术栈

每一步用的具体接口和模型，都以 4 份旧报告为基准测出来（详见 [benchmarks/glasser-search.md](benchmarks/glasser-search.md) 和 [benchmarks/llm-models.md](benchmarks/llm-models.md)）。数据全走 Glasser，LLM 全走 Token360；Sonnet 只在测评里当参照，不做默认。

| 步骤 | 默认方案 | 价格 | 测评结果 |
|---|---|---|---|
| 全网搜索 | Brave + Serper 合并 | $0.002 / 次 | Tier-A 召回 19%（单个接口最高 15%） |
| 补充发现 | Exa + `deepseek-v4.1-flash` | $0.007 / 次 | 和 Sonnet 重合 0.77 |
| 相关性打分 | `minimax-m3.1-flash` | $0.15 / $0.60 | 排序相关 0.50（Sonnet 0.49） |
| A / B / drop 分层 | `glm-5.3-flash` | $0.15 / $0.50 | 一致率 82%（Sonnet 80%） |
| pitch angle | `minimax-m3.1-flash` | $0.15 / $0.60 | 盲评 7.2 / 10（Sonnet 5.9） |
| LinkedIn / X | 先用免费来源，再搜 LinkedIn 帖子 | $0–0.002 / 人 | LinkedIn 9 / 23，X 4 / 8 一致 |
| 深验取证 | Glasser 搜索 + Firecrawl | $0.01 / 人 | 5 / 5 页面成功 |
| 深验汇总 | `deepseek-v4.1-flash` | $0.30 / $1.20 | 无出处的引语 0 条（Sonnet 0） |

LLM 价格是每 1M token 的输入 / 输出（美元）。

具体接口和备选：

- **全网搜索：** `anyapi:/brave.search` + `serper:/search`；主搜索没结果时只用 `serper:/search`。
- **补充发现：** `exa:/search?type=instant`；模型可用 `PITCHFINDER_DISCOVERY_MODEL` 改。
- **打分 / 分层 / pitch / 深验汇总的备选模型：** 依次为 `deepseek-v4.1-flash`、`glm-5.3`、`glm-5.3-flash`、`glm-5.3-flash`。
- **LinkedIn / X：** 先读 Substack 作者数据和创作者自己的页面（免费）；LinkedIn 还缺时用 `scrapecreators:/v1/linkedin/search/posts`；备选 `anyapi:/linkedin.search_profiles_thin`（$0.032，命中更低）。LinkedIn 没有明显找错的。
- **深验取证：** `firecrawl:/v2/scrape`；备选 `anyapi:/web.scrape`。

## 你拿到的 output

`reports/<brand>-<日期>.html` / `.csv` / `.md` 三份同内容:

- **A/B 分层名单**(A 在前,drop 的不出现);
- 每个创作者一张卡片:为什么选他 → 匹配的近期作品(带链接)→ 怎么联系(LinkedIn > X)→ 2-3 条贴你产品的 pitch angle;
- 头部若干个带 **Verified context (Glasser web search + LLM)**:近期主题、带来源的原话、pitch hook;
- **CSV** 是扁平表,直接拖进 Google Sheet 跟进 outreach。

---

## 示例报告

之前几次真实 campaign 生成的四份报告(可以直接在线打开):

| 品牌 | 创作者(Tier A / B) | 报告 |
|---|---|---|
| Apodex | 98(42 / 56) | [打开报告](https://beizhangnina.github.io/creator-finder/examples/reports/apodex/report.html) · [源文件](examples/reports/apodex/report.html) |
| BlockRun | 145(56 / 89) | [打开报告](https://beizhangnina.github.io/creator-finder/examples/reports/blockrun/report.html) · [源文件](examples/reports/blockrun/report.html) |
| Chen Institute | 156(51 / 105) | [打开报告](https://beizhangnina.github.io/creator-finder/examples/reports/chen-institute/report.html) · [源文件](examples/reports/chen-institute/report.html) |
| Sonilo | 67(12 / 55) | [打开报告](https://beizhangnina.github.io/creator-finder/examples/reports/sonilo/report.html) · [源文件](examples/reports/sonilo/report.html) |

公开版做了遮盖:删除了邮箱和电话;LinkedIn 和 X 账号只保留首字母(如 `linkedin.com/in/j•••`、`@a•••`),且不可点击;每位创作者只显示第一条 pitch 角度。创作者名称、频道、分级、分数、近期作品和带出处的引用保持原样。真实运行会给出完整联系方式和全部角度。

## 单独命令(也可不跑整条 campaign)

| 命令 | 作用 |
|---|---|
| `discover-web "<themes>" [--brand b.yaml]` | 全网发现创作者,产候选 YAML(没有 key 的来源自动跳过) |
| `load <yaml>` / `refresh` | 入库 / 拉 feed |
| `search "<描述>" [--output x.csv]` | 打分排序,可直接导 CSV/HTML/MD |
| `classify <search_id> --brand b.yaml` | 自动分 A/B/drop |
| `enrich-contacts <search_id> [--with-email] [--no-web-search]` | 给 A/B 找 LinkedIn / X(加 `--with-email` 才找邮箱) |
| `tier <search_id> <creator_id> <A\|B\|drop>` | 人工调档(不会被自动分层覆盖) |
| `deep-dive <search_id> --only <ids>` | 对指定创作者做深度核验 |
| `discover-creators "<描述>"` | 用 Glasser 语义搜索 + LLM 扩充种子库 |
| `show <search_id> --output x.html` | 重新渲染报告(html/csv/md 按后缀) |

## 配置 / Key(一次性,填进 `.env`)

```bash
cp .env.example .env   # 然后在 .env 里填:
GLASSER_API_KEY=        # 数据:搜索、抓页、LinkedIn。https://app.glasser.ai/keys
TOKEN360_API_KEY=       # LLM:打分、分层、pitch angle、深验汇总。https://www.token360.ai
```

可选项(都有默认值,见 `.env.example`):

| 变量 | 默认 | 作用 |
|---|---|---|
| `GLASSER_SEARCH_PROVIDER` / `GLASSER_SEARCH_ENDPOINT` | `anyapi` / `/brave.search` | 主搜索 |
| `GLASSER_DISCOVERY_SUPPLEMENT` | `serper:/search` | 发现阶段合并的第二个索引 |
| `GLASSER_SEARCH_FALLBACK` | `serper:/search` | 主搜索没结果时用;留空则关闭 |
| `GLASSER_FETCH_ENDPOINT` | `firecrawl:/v2/scrape` | 深验抓页 |
| `GLASSER_LINKEDIN_SEARCH` | `scrapecreators:/v1/linkedin/search/posts` | LinkedIn 还缺时的查找方式 |
| `PITCHFINDER_RELEVANCE_MODEL` / `_CLASSIFY_` / `_PITCH_` / `_DEEPDIVE_` / `_DISCOVERY_MODEL` | 见上面核心技术栈 | 每一步的模型 |
| `OPENROUTER_API_KEY` / `LLM_API_KEY` + `LLM_BASE_URL` | 空 | 不用 Token360 时,换成 OpenRouter 或任意 OpenAI 兼容网关 |

品牌配置里 `contacts.paid_linkedin` 决定哪些档位做付费 LinkedIn 查找:`AB`(默认)、`A` 或 `off`。

> key 在 Terminal 里填,别贴进聊天。`.env` 已 gitignore。

## 基准测试摘要

详见 [benchmarks/glasser-search.md](benchmarks/glasser-search.md)):测了 Glasser 上 10 个搜索接口。以 4 份旧报告的创作者名单为参照,单个接口里 `anyapi:/brave.search` 召回最高,和 `serper:/search` 合并后 Tier-A 召回从 15% 升到 19%,每次查询约 $0.002。按名字搜 LinkedIn / X,所有接口效果都一般,所以现在先从创作者自己的页面读:对照旧报告,X 的命中从 8 个里 1 个升到 4 个,不花搜索费。LinkedIn 先找到频道背后的人(28 个里找到 23 个),再搜这个人名字的 LinkedIn 帖子,同名作者发了大部分帖子的就是本人:23 人里 9 人和报告一致,不一致的 4 个逐个核对后没有明显找错,每人约 $0.002。抓页用 `firecrawl:/v2/scrape`,5/5 成功,约 $0.001/页。可以用 `scripts/benchmark_search.py <报告文件夹>` 对新的报告重跑。

## 成本

用默认配置真实跑了一轮(`examples/brands/evermind.yaml`,`--budget 2`,17 分钟):发现 147 个候选,分出 A 24 / B 37,LinkedIn 找到 20 个、X 12 个,深验 2 人。

| 部分 | 实测花费 |
|---|---|
| Glasser:发现、LinkedIn 帖子搜索、深验取证 | $0.13 |
| Token360:打分(`minimax-m3.1-flash`,3,765 篇内容,占大头) | $0.63 |
| Token360:分层、pitch、深验汇总 | $0.02 |
| **合计** | **约 $0.78** |

LLM 花费按 token 用量和 Token360 标价算,campaign 结束时会打印出来。花费大致随抓到的内容篇数线性增长,深验每多一人约加 $0.02。如果分层、pitch 和深验都用 Sonnet,同样一轮约 $1–1.5。

## 测试

```bash
uv pip install -e ".[dev]"
pytest
```

## License

MIT,见 [LICENSE](LICENSE)。
