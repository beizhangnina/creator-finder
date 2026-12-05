"""Pick the cheapest LLM per pipeline stage that stays close to a strong reference.

Earlier Creator Finder reports (HTML) are the ground truth where they have one:

  relevance  re-score items shown in the reports; Spearman rank correlation with the
             report's own scores and with the reference model's scores
  classify   re-tier report creators (A / B / drop); agreement with the report's tier
             and with the reference model
  pitch      pitch angles for report creators; a blind judge (the reference model)
             scores every set 1-10 for specificity, accuracy and usefulness
  deepdive   deep-dive JSON from the same Glasser evidence; valid JSON, quotes that
             survive grounding, fabricated quotes removed, LinkedIn / X found
  discovery  creator extraction from the same Glasser results; overlap with the
             reference model's picks

Every model sees identical inputs. Output is aggregate numbers only (markdown on
stdout): no creator names, report contents or keys are printed.

Usage:
  python scripts/benchmark_llm.py "sample reports" [--models a,b,c] [--reference m]
      [--max-spend 1.00] [--dry-run]
Needs TOKEN360_API_KEY (or another LLM key) and, for deepdive/discovery, GLASSER_API_KEY.
"""

from __future__ import annotations

import argparse
import html as htmllib
import random
import re
import statistics
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from pitchfinder import glasser, llm

PRICES = llm.LIST_PRICES
DEFAULT_MODELS = ["deepseek-v4.1-flash", "glm-5.3-flash", "minimax-m3.1-flash", "minimax-m3",
                  "deepseek-v4-pro", "glm-5.3"]
REFERENCE = "claude-sonnet-4-6"


# ---------- report parsing ----------

@dataclass
class Item:
    title: str
    score: int
    ctype: str


@dataclass
class Creator:
    name: str
    tier: str
    platform: str
    url: str
    influence: int
    items: list[Item] = field(default_factory=list)
    deep_dived: bool = False


@dataclass
class Report:
    brief: str
    creators: list[Creator]


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_report(path: Path) -> Report:
    s = path.read_text(errors="ignore")
    body = s.split("</style>")[-1]
    head = _text(body.split('<div class="creator ')[0])
    brief = head.split("The Brief", 1)[-1].strip()[:1500]
    creators = []
    for card in body.split('<div class="creator ')[1:]:
        tier = card.split('"', 1)[0].strip()
        h3 = re.search(r"<h3>(.*?)</h3>", card, re.S)
        if not h3:
            continue
        name = _text(re.sub(r'<span class="(rk|badge)[^"]*">.*?</span>', "", h3.group(1)))
        plat = re.search(r'badge platform">([^<]+)<', card)
        chan = re.search(r'Channel: <a href="([^"]+)"', card)
        infl = re.search(r"Influence:\s*(\d+)", card)
        items = [Item(_text(t), int(sc), ct) for sc, t, ct in re.findall(
            r'score-pill">(\d+)</span><a [^>]*>(.*?)</a>\s*<span[^>]*>\((\w+)', card, re.S)]
        creators.append(Creator(name, tier, plat.group(1) if plat else "",
                                htmllib.unescape(chan.group(1)) if chan else "",
                                int(infl.group(1)) if infl else 50, items, 'class="dd"' in card))
    return Report(brief, creators)


# ---------- cost guard ----------

class BudgetExceeded(Exception):
    pass


class Budget:
    def __init__(self, cap: float):
        self.cap = cap
        self.lock = threading.Lock()

    def spent(self) -> float:
        total = 0.0
        for m, u in llm.usage().items():
            pin, pout = PRICES.get(m, (3.0, 15.0))
            total += u["input_tokens"] * pin / 1e6 + u["output_tokens"] * pout / 1e6
        return total

    def check(self) -> None:
        if self.spent() > self.cap:
            raise BudgetExceeded(f"LLM spend passed --max-spend ${self.cap:.2f}; later stages skipped")

    def guard(self) -> None:
        """Refuse every LLM call once spend (from real token usage) reaches the cap.

        Calls already in flight still finish, so the overshoot is a handful of calls."""
        real = llm._call_once

        def guarded(model, prompt, max_tokens):
            if self.spent() >= self.cap:
                raise BudgetExceeded("cap reached")
            return real(model, prompt, max_tokens)
        llm._call_once = guarded


def _pmap(fn, jobs, workers=6):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, jobs))


def spearman(a: list[float], b: list[float]) -> float:
    def ranks(x):
        order = sorted(range(len(x)), key=lambda i: x[i])
        r = [0.0] * len(x)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and x[order[j + 1]] == x[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    if len(a) < 3:
        return float("nan")
    ra, rb = ranks(a), ranks(b)
    try:
        return statistics.correlation(ra, rb)
    except statistics.StatisticsError:
        return float("nan")


# ---------- stages ----------

def stage_relevance(reports, models, ref, rng, n_per_report=12):
    rows = []
    for r in reports:
        items = [(c, it) for c in r.creators for it in c.items]
        rng.shuffle(items)
        rows += [(r.brief, c, it) for c, it in items[:n_per_report]]
    out = {}
    for m in models + [ref]:
        def one(row, m=m):
            brief, c, it = row
            try:
                return llm.score_relevance(brief, {"title": it.title, "summary": ""}, it.ctype, model=m)["score"]
            except Exception:
                return None
        out[m] = _pmap(one, rows)
    old = [it.score for _, _, it in rows]
    res = {}
    for m in models + [ref]:
        pairs = [(o, s, rs) for o, s, rs in zip(old, out[m], out[ref]) if s is not None and rs is not None]
        res[m] = {
            "n": len(rows), "failed": sum(s is None for s in out[m]),
            "vs_report": spearman([p[0] for p in pairs], [p[1] for p in pairs]),
            "vs_ref": spearman([p[2] for p in pairs], [p[1] for p in pairs]),
            "mad_ref": statistics.mean(abs(p[1] - p[2]) for p in pairs) if pairs else float("nan"),
        }
    return res


def stage_classify(reports, models, ref, rng, per_tier=5):
    batches = []
    for r in reports:
        a = [c for c in r.creators if c.tier == "A"]
        b = [c for c in r.creators if c.tier == "B"]
        rng.shuffle(a); rng.shuffle(b)
        picked = a[:per_tier] + b[:per_tier]
        rng.shuffle(picked)
        rows = [{"creator_id": i + 1, "name": c.name, "platform": c.platform, "url": c.url,
                 "influence_score": c.influence, "signal": " | ".join(it.title for it in c.items[:3])}
                for i, c in enumerate(picked)]
        batches.append((r.brief, rows, {i + 1: c.tier for i, c in enumerate(picked)}))
    tiers = {}
    for m in models + [ref]:
        def one(batch, m=m):
            brief, rows, _ = batch
            v = llm.classify_tiers(brief, rows, model=m, batch_size=10)
            return {k: d["tier"] for k, d in v.items()}
        tiers[m] = _pmap(one, batches, 4)
    res = {}
    for m in models + [ref]:
        n = agree_rep = agree_ref = drops = 0
        for bi, (_, rows, truth) in enumerate(batches):
            for cid, t in truth.items():
                got = tiers[m][bi].get(cid, "B")
                n += 1
                agree_rep += got == t
                agree_ref += got == tiers[ref][bi].get(cid, "B")
                drops += got == "drop"
        res[m] = {"n": n, "vs_report": agree_rep / n, "vs_ref": agree_ref / n, "drop": drops}
    return res


JUDGE = """You are reviewing pitch angles an assistant wrote for a cold outreach email.

LAUNCH:
{brief}

CREATOR: {name}
THEIR RECENT WORK (titles):
{items}

PITCH ANGLES TO REVIEW:
{angles}

Score the set 1-10 overall:
- specific: each angle builds on a concrete argument from the creator's listed work
- accurate: nothing is claimed about the creator or the launch that the material above does not support
- useful: a founder could paste it into an email; no generic "this aligns with your interests"
Return JSON only: {{"score": <int 1-10>}}"""


def stage_pitch(reports, models, ref, rng, per_report=2):
    jobs = []
    for r in reports:
        cands = [c for c in r.creators if len(c.items) >= 2]
        rng.shuffle(cands)
        jobs += [(r.brief, c) for c in cands[:per_report]]
    res = {}
    for m in models + [ref]:
        def gen(job, m=m):
            brief, c = job
            items = [{"title": it.title, "content_type": it.ctype} for it in c.items[:3]]
            return llm.generate_pitch_angles(brief, c.name, items, model=m)
        sets = _pmap(gen, jobs)

        def judge(pair):
            (brief, c), angles = pair
            if not angles:
                return 0
            p = JUDGE.format(brief=brief[:900], name=c.name,
                             items="\n".join(f"- {it.title}" for it in c.items[:3]),
                             angles="\n".join(f"{i + 1}. {a['angle']}" for i, a in enumerate(angles)))
            try:
                return int(llm._call_json(ref, p, max_tokens=60).get("score", 0))
            except Exception:
                return None
        scores = _pmap(judge, list(zip(jobs, sets)))
        ok = [s for s in scores if s is not None]
        res[m] = {"n": len(jobs), "empty": sum(not s for s in sets),
                  "angles": statistics.mean(len(s) for s in sets) if sets else 0,
                  "judge": statistics.mean(ok) if ok else float("nan")}
    return res


def stage_deepdive(reports, models, ref, n=3):
    from pitchfinder import research
    from datetime import datetime, timezone

    picked = [(r.brief, c) for r in reports for c in r.creators if c.deep_dived][:n]
    evidence = _pmap(lambda bc: research.gather_evidence(bc[1].name, bc[1].url), picked, 3)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    prompts = [research._research_prompt_evidence(c.name, c.url, brief, research._evidence_block(ev), today)
               for (brief, c), ev in zip(picked, evidence)]
    res = {}
    for m in models + [ref]:
        def one(i, m=m):
            try:
                raw = llm._call_json(m, prompts[i], max_tokens=4096)
            except Exception:
                return None
            if not isinstance(raw, dict):
                return None
            norm = research._normalize_payload(raw, m)
            q_before = len(norm.get("sharp_quotes") or [])
            g = research._ground(norm, evidence[i])
            contact = g.get("contact") or {}
            return {"q_before": q_before, "q_after": len(g.get("sharp_quotes") or []),
                    "themes": len(g.get("recent_themes") or []),
                    "hook": bool(g.get("pitch_hook")),
                    "social": bool(contact.get("twitter") or contact.get("linkedin"))}
        outs = _pmap(one, range(len(prompts)), 3)
        ok = [o for o in outs if o]
        qb = sum(o["q_before"] for o in ok)
        qa = sum(o["q_after"] for o in ok)
        res[m] = {"n": len(prompts), "valid": len(ok), "quotes_kept": qa, "quotes_dropped": qb - qa,
                  "themes": statistics.mean(o["themes"] for o in ok) if ok else 0,
                  "hook": sum(o["hook"] for o in ok), "social": sum(o["social"] for o in ok)}
    return res


def stage_discovery(reports, models, ref, n=2):
    from pitchfinder import discovery

    # Same Glasser results for every model: search once, replay from a cache.
    real_search, cache = glasser.search, {}

    def cached_search(q, count=10, spec=None):
        key = (q, count, spec)
        if key not in cache:
            cache[key] = real_search(q, count, spec=spec)
        return cache[key]
    glasser.search = cached_search
    res_hosts = {}
    for m in models + [ref]:
        hosts = []
        for r in reports[:n]:
            cands = discovery.discover_relevant_creators(r.brief[:600], [], limit=20, model=m)
            hosts.append({(urlparse(c.get("url", "")).hostname or "").removeprefix("www.") for c in cands})
        res_hosts[m] = hosts
    res = {}
    for m in models + [ref]:
        inter = sum(len(a & b) for a, b in zip(res_hosts[m], res_hosts[ref]))
        union = sum(len(a | b) for a, b in zip(res_hosts[m], res_hosts[ref]))
        res[m] = {"found": sum(len(h) for h in res_hosts[m]), "jaccard_ref": inter / union if union else float("nan")}
    glasser.search = real_search
    return res


# ---------- main ----------

def _f(x, fmt="{:.2f}"):
    return "–" if x != x else fmt.format(x)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reports", type=Path)
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS))
    ap.add_argument("--reference", default=REFERENCE)
    ap.add_argument("--stages", default="relevance,classify,pitch,deepdive,discovery")
    ap.add_argument("--max-spend", type=float, default=1.0, help="stop once LLM spend passes this (USD)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--half", action="store_true", help="half the samples per stage")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    files = sorted(a.reports.glob("*.htm*"))
    reports = [parse_report(f) for f in files]
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    stages = [s.strip() for s in a.stages.split(",")]
    print(f"<!-- {len(reports)} reports, {sum(len(r.creators) for r in reports)} creators, "
          f"{sum(len(c.items) for r in reports for c in r.creators)} scored items; models {models}; "
          f"reference {a.reference}; stages {stages} -->")
    if a.dry_run:
        return 0
    if not llm.available():
        print("no LLM key set", file=sys.stderr)
        return 2
    budget = Budget(a.max_spend)
    budget.guard()
    h = a.half
    rng = random.Random(a.seed)
    allm = models + [a.reference]

    def price(m):
        p = PRICES.get(m)
        return f"${p[0]:.2f} / ${p[1]:.2f}" if p else "?"

    try:
        if "relevance" in stages:
            r = stage_relevance(reports, models, a.reference, rng, 6 if h else 12)
            budget.check()
            print(f"\n### Relevance scoring ({r[a.reference]['n']} report items)\n")
            print("| model | $/1M in / out | Spearman vs report | Spearman vs reference | mean abs diff vs ref | failed |")
            print("|---|---|---|---|---|---|")
            for m in allm:
                d = r[m]
                print(f"| {m} | {price(m)} | {_f(d['vs_report'])} | {_f(d['vs_ref'])} | {_f(d['mad_ref'], '{:.1f}')} | {d['failed']} |")

        if "classify" in stages:
            r = stage_classify(reports, models, a.reference, rng, 3 if h else 5)
            budget.check()
            print(f"\n### A / B / drop tiering ({r[a.reference]['n']} report creators, half A, half B)\n")
            print("| model | $/1M in / out | agrees with report | agrees with reference | dropped |")
            print("|---|---|---|---|---|")
            for m in allm:
                d = r[m]
                print(f"| {m} | {price(m)} | {d['vs_report']:.0%} | {d['vs_ref']:.0%} | {d['drop']} |")

        if "pitch" in stages:
            r = stage_pitch(reports, models, a.reference, rng, 1 if h else 2)
            budget.check()
            print(f"\n### Pitch angles ({r[a.reference]['n']} creators, blind judge = {a.reference})\n")
            print("| model | $/1M in / out | judge score (1-10) | angles per creator | empty |")
            print("|---|---|---|---|---|")
            for m in allm:
                d = r[m]
                print(f"| {m} | {price(m)} | {_f(d['judge'], '{:.1f}')} | {d['angles']:.1f} | {d['empty']} |")

        if "deepdive" in stages and glasser.available():
            r = stage_deepdive(reports, models, a.reference, 2 if h else 3)
            budget.check()
            print(f"\n### Deep-dive write-up ({r[a.reference]['n']} creators, same Glasser evidence for every model)\n")
            print("| model | $/1M in / out | valid JSON | quotes kept | quotes dropped as ungrounded | themes | pitch hook | LinkedIn/X |")
            print("|---|---|---|---|---|---|---|---|")
            for m in allm:
                d = r[m]
                print(f"| {m} | {price(m)} | {d['valid']}/{d['n']} | {d['quotes_kept']} | {d['quotes_dropped']} "
                      f"| {d['themes']:.1f} | {d['hook']}/{d['n']} | {d['social']}/{d['n']} |")

        if "discovery" in stages and glasser.available():
            r = stage_discovery(reports, models, a.reference, 1 if h else 2)
            budget.check()
            print(f"\n### Fallback discovery extraction ({1 if h else 2} launch briefs, same Glasser results)\n")
            print("| model | $/1M in / out | creators returned | overlap with reference (Jaccard) |")
            print("|---|---|---|---|")
            for m in allm:
                print(f"| {m} | {price(m)} | {r[m]['found']} | {_f(r[m]['jaccard_ref'])} |")
    except BudgetExceeded as exc:
        print(f"\n_{exc}_")

    print("\n### Tokens and cost\n")
    print("| model | calls | input tokens | output tokens | cost |")
    print("|---|---|---|---|---|")
    for m, u in sorted(llm.usage().items()):
        pin, pout = PRICES.get(m, (3.0, 15.0))
        cost = u["input_tokens"] * pin / 1e6 + u["output_tokens"] * pout / 1e6
        print(f"| {m} | {u['calls']} | {u['input_tokens']:,} | {u['output_tokens']:,} | ${cost:.4f} |")
    print(f"\n_LLM spend (list prices): ${budget.spent():.3f}; Glasser spend: ${glasser.spend()}_")
    return 0


if __name__ == "__main__":
    sys.exit(main())
