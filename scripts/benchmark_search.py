"""Benchmark Glasser search providers against earlier Creator Finder reports.

Earlier campaign reports (HTML from `creatorfinder show/campaign`) are the reference
set: for each report this script re-runs the discovery queries the pipeline would
make for that report's themes through every candidate search provider, and measures

  discovery  how many of the report's Tier-A / Tier-A+B creators (substack, blog,
             youtube; podcasts come from iTunes, not web search) each provider's
             results recover, plus how many other creator candidates it surfaces;
  contacts   for Tier-A creators whose report lists a LinkedIn or X profile, whether
             "<name> linkedin" / "<name> twitter OR x.com" through each provider,
             after the pipeline's own name check (_pick_social), returns the same
             profile, a different one, or nothing;
  pipeline   (--pipeline-contacts) the same creators through the real contact step
             (contacts.enrich_creator): free sources only (Substack data + links on
             the creator's own site), then with the paid search fallback;
  linkedin   (--linkedin-sources) every report creator with a listed LinkedIn: find the
             person behind the channel from free sources, then compare LinkedIn people
             search endpoints on Glasser against the report's profile;
  evidence   (optional) for a few creators, whether the deep-dive evidence
             (research.gather_evidence) contains the report's LinkedIn / X profile.

Output is aggregate numbers only (markdown on stdout). Report files, creator names
and contact details are never printed or written, so the output is safe to commit.

Usage:
  GLASSER_API_KEY=... python scripts/benchmark_search.py "sample reports" \
      [--themes 3] [--contact-n 10] [--evidence-n 3] [--max-spend 1.50] [--dry-run]
      [--skip-discovery] [--contact-providers ""] [--pipeline-contacts]

Rough cost per run with the defaults (4 reports): discovery ≈ $0.90, contacts ≈ $0.25,
evidence ≈ $0.03. --dry-run prints the plan and the estimate without calling Glasser.
"""

from __future__ import annotations

import argparse
import html as htmllib
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

from pitchfinder import glasser
from pitchfinder.contacts import (_people_rows, linkedin_from_posts, _pick_social, enrich_creator, parse_substack,
                                  person_name, pick_linkedin_person)
from pitchfinder.contacts import _fetch as fetch_page
from pitchfinder.web_discovery import _normalize, _queries

# Candidate search endpoints and their list price per call at 10 results (USD).
# brave:/web/search returns the same index as anyapi:/brave.search at ~5x the price, and
# the GTM web_research solution routes to serper by default, so neither is repeated here.
PROVIDERS: dict[str, Decimal] = {
    "anyapi:/brave.search": Decimal("0.000935"),
    "anyapi:/google.search": Decimal("0.0005"),
    "serper:/search": Decimal("0.001"),
    "exa:/search?type=instant": Decimal("0.004"),
    "tinyfish:/search": Decimal("0.005"),
    "firecrawl:/v2/search": Decimal("0.005"),
    "tavily:/search": Decimal("0.008"),
}
CONTACT_PROVIDERS = ["anyapi:/brave.search", "serper:/search", "exa:/search?type=instant", "tinyfish:/search"]
WEB_PLATFORMS = ("substack", "blog", "youtube")


# ---------- report parsing ----------

@dataclass
class Creator:
    name: str
    tier: str
    platform: str
    url: str
    linkedin: str = ""     # slug, lowercase
    twitter: str = ""      # handle, lowercase
    deep_dived: bool = False


@dataclass
class Report:
    label: str
    themes: list[str]
    creators: list[Creator] = field(default_factory=list)


def _text(s: str) -> str:
    return htmllib.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def parse_report(path: Path, label: str) -> Report:
    s = path.read_text(errors="ignore")
    themes = [_text(t) for t in re.findall(r'<span class="chip">([^<]+)</span>', s)]
    rep = Report(label=label, themes=themes)
    for card in s.split('<div class="creator ')[1:]:
        tier = card.split('"', 1)[0].strip()
        h3 = re.search(r"<h3>(.*?)</h3>", card, re.S)
        if not h3:
            continue
        name = _text(re.sub(r'<span class="(rk|badge)[^"]*">.*?</span>', "", h3.group(1)))
        plat = re.search(r'badge platform">([^<]+)<', card)
        chan = re.search(r'Channel: <a href="([^"]+)"', card)
        block = card.split('class="angles', 1)[0]
        li = re.search(r'linkedin\.com/in/([A-Za-z0-9\-_%.]+)', block)
        tw = re.search(r"Twitter/X:\s*@?([A-Za-z0-9_]{1,15})", block) or \
            re.search(r'(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})', block)
        rep.creators.append(Creator(
            name=name, tier=tier, platform=(plat.group(1) if plat else ""),
            url=htmllib.unescape(chan.group(1)) if chan else "",
            linkedin=li.group(1).rstrip("/").lower() if li else "",
            twitter=tw.group(1).lower() if tw else "",
            deep_dived='class="dd"' in card,
        ))
    return rep


# ---------- identity ----------

def creator_key(url: str) -> str:
    """Stable key for 'same creator': substack subdomain / youtube handle / site host.
    Independent of which query pattern found the URL."""
    if not url:
        return ""
    n = _normalize(url, "blog")
    if n:
        return f"{n[0]}:{n[2]}"
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if host == "medium.com":
        seg = urlparse(url).path.strip("/").split("/")[0].lower()
        return f"medium:{seg}" if seg else ""
    return ""


def result_keys(rows: list[dict]) -> set[str]:
    return {k for r in rows for k in [creator_key(r.get("url", ""))] if k}


# ---------- runs ----------

def _search(spec: str, q: str, n: int) -> tuple[list[dict], float]:
    t = time.monotonic()
    rows = glasser.search(q, n, spec=spec)
    return rows, time.monotonic() - t


def discovery_bench(reports: list[Report], n_themes: int, providers: list[str]):
    jobs = []
    for rep in reports:
        for hint, q in _queries(rep.themes[:n_themes], list(WEB_PLATFORMS), n_themes):
            for p in providers:
                jobs.append((rep.label, p, hint, q))
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda j: (j, _search(j[1], j[3], 10)), jobs))
    found: dict[tuple[str, str], set[str]] = defaultdict(set)    # (report, provider) -> keys
    lat: dict[str, list[float]] = defaultdict(list)
    empty: dict[str, int] = defaultdict(int)
    for (label, p, hint, _q), (rows, sec) in res:
        found[(label, p)] |= result_keys(rows)
        lat[p].append(sec)
        empty[p] += not rows
    return found, lat, empty, len(jobs) // max(len(providers), 1)


def _baseline(rep: Report, tiers: tuple[str, ...]) -> set[str]:
    return {k for c in rep.creators if c.tier in tiers and c.platform in WEB_PLATFORMS
            for k in [creator_key(c.url)] if k}


def contact_picks(reports: list[Report], n: int) -> list[Creator]:
    return [c for rep in reports for c in rep.creators if c.tier == "A" and (c.linkedin or c.twitter)][:n]


def _tally(out: dict, c: Creator, li: str, tw: str) -> None:
    for kind, want, got in (("li", c.linkedin, li), ("x", c.twitter, tw)):
        if not want:
            continue
        out[f"{kind}_n"] += 1
        out[f"{kind}_{'match' if got == want else 'other' if got else 'none'}"] += 1


def pipeline_contact_bench(picked: list[Creator]) -> dict[str, dict]:
    """The real contact step on each creator: free sources only, then with search."""
    out = {"free": defaultdict(int), "full": defaultdict(int)}

    def slug(url: str) -> str:
        return url.rstrip("/").rsplit("/", 1)[-1].lower() if url else ""

    def one(c: Creator):
        base = {"name": c.name, "platform": c.platform, "url": c.url}
        return c, enrich_creator(base, use_web_search=False), enrich_creator(base, use_web_search=True)

    with ThreadPoolExecutor(4) as ex:
        for c, free, full in ex.map(one, picked):
            _tally(out["free"], c, slug(free["linkedin"]), slug(free["twitter"]))
            _tally(out["full"], c, slug(full["linkedin"]), slug(full["twitter"]))
    return out


LINKEDIN_SOURCES = {
    # name: (provider, endpoint, price per call)
    "apify linkedin-profile-search-by-name": ("apify", "/harvestapi/linkedin-profile-search-by-name", 0.01),
    "social_research linkedin search (posts)": ("solution", "gtm/social_research", 0.002),
    "anyapi linkedin.search_profiles_thin": ("anyapi", "/linkedin.search_profiles_thin", 0.032),
    "social_research posts, dominant author (+ profile_thin check)": ("posts", "", 0.003),
}


def _solution(path: str, body: dict) -> dict:
    import uuid
    import httpx
    r = httpx.post(f"{glasser._base_url()}/v1/solutions/{path}", json=body, timeout=120,
                   headers={"Authorization": f"Bearer {glasser.api_key()}", "idempotency-key": str(uuid.uuid4())})
    r.raise_for_status()
    j = r.json()
    glasser._add_spend(j.get("charge_usd"))
    return j


def _linkedin_rows(source: str, person: str) -> list[dict]:
    prov, ep, _ = LINKEDIN_SOURCES[source]
    first, _, last = person.partition(" ")
    try:
        if prov == "solution":
            out = _solution(ep, {"platform": "linkedin", "mode": "search", "query": person}).get("output") or {}
            return [{"name": it.get("author", ""), "headline": "",
                     "slug": (re.search(r"/in/([^/?#]+)", it.get("author_url") or "") or [None, ""])[1]}
                    for it in out.get("items") or []]
        inp = {"firstName": first, "lastName": last, "maxItems": 10} if "by-name" in ep else {"query": person}
        return _people_rows(glasser.run(prov, ep, inp, timeout=60, max_wait=180)["output"])
    except Exception as exc:
        print(f"<!-- {source} failed: {type(exc).__name__} -->", file=sys.stderr)
        return []


def linkedin_source_bench(reports: list[Report], expensive_n: int):
    """All report creators with a listed LinkedIn. Returns aggregate counts only."""
    picked = [c for rep in reports for c in rep.creators if c.linkedin]
    stats = {"creators": len(picked), "person_found": 0}
    per = {s: defaultdict(int) for s in LINKEDIN_SOURCES}

    def person_of(c: Creator) -> str:
        author = ""
        if c.platform == "substack" and c.url:
            author = parse_substack(fetch_page(c.url.rstrip("/") + "/about")).get("author", "")
        return person_name(c.name, c.platform, c.url, author)

    with ThreadPoolExecutor(6) as ex:
        persons = list(ex.map(person_of, picked))
    stats["person_found"] = sum(bool(p) for p in persons)

    def one(args):
        src, c, person = args
        if not person:
            slug = ""
        elif LINKEDIN_SOURCES[src][0] == "posts":
            slug = linkedin_from_posts(person, c.name)
        else:
            slug = pick_linkedin_person(_linkedin_rows(src, person), person, c.name)
        return src, c, slug.lower().rstrip("/")

    jobs = []
    for i, (c, person) in enumerate(zip(picked, persons)):
        for src in LINKEDIN_SOURCES:
            if LINKEDIN_SOURCES[src][2] > 0.02 and i >= expensive_n:
                continue
            if person:
                jobs.append((src, c, person))
            per[src]["n"] += 1
    with ThreadPoolExecutor(6) as ex:
        for src, c, slug in ex.map(one, jobs):
            per[src]["match" if slug == c.linkedin else "other" if slug else "none_found"] += 1
    for src in per:
        per[src]["no_person"] = per[src]["n"] - per[src]["match"] - per[src]["other"] - per[src]["none_found"]
    return stats, per


def contact_bench(reports: list[Report], n: int, providers: list[str]):
    picked = contact_picks(reports, n)
    out = {p: defaultdict(int) for p in providers}

    def one(args):
        p, c = args
        li_rows = glasser.search(f"{c.name} linkedin", 5, spec=p) if c.linkedin else []
        tw_rows = glasser.search(f"{c.name} twitter OR x.com", 5, spec=p) if c.twitter else []
        li, _ = _pick_social(li_rows, c.name)
        _, tw = _pick_social(tw_rows, c.name)
        return p, c, li.lower(), tw.lower()

    with ThreadPoolExecutor(8) as ex:
        for p, c, li, tw in ex.map(one, [(p, c) for p in providers for c in picked]):
            _tally(out[p], c, li, tw)
    return out, picked


def evidence_bench(reports: list[Report], n: int):
    from pitchfinder.research import gather_evidence

    picked = [c for rep in reports for c in rep.creators if c.deep_dived and (c.linkedin or c.twitter)][:n]
    rows = []
    for c in picked:
        ev = gather_evidence(c.name, c.url)
        raw = " ".join([r["url"] + " " + r.get("title", "") + " " + r.get("snippet", "") for r in ev["results"]] +
                       [p["text"] for p in ev["pages"]]).lower()
        rows.append({"li_want": bool(c.linkedin), "li_in": bool(c.linkedin) and c.linkedin in raw,
                     "x_want": bool(c.twitter), "x_in": bool(c.twitter) and c.twitter in raw,
                     "pages": len(ev["pages"]), "results": len(ev["results"])})
    return rows


def discovery_table(reports: list[Report], n_themes: int, providers: list[str]) -> None:
    found, lat, empty, q_per_provider = discovery_bench(reports, n_themes, providers)
    print(f"\n### Discovery recall vs the reports ({n_themes} themes x 3 query patterns per report, 10 results/query)\n")
    print("| provider | Tier A recall | Tier A+B recall | other creators found | empty queries | p50 latency s | list $/call |")
    print("|---|---|---|---|---|---|---|")
    combos = {p: [p] for p in providers}
    if "anyapi:/brave.search" in providers and "serper:/search" in providers:
        combos["anyapi:/brave.search + serper:/search (default)"] = ["anyapi:/brave.search", "serper:/search"]
    if "anyapi:/brave.search" in providers and "exa:/search?type=instant" in providers:
        combos["anyapi:/brave.search + exa:/search?type=instant"] = ["anyapi:/brave.search", "exa:/search?type=instant"]
    combos["all providers (union)"] = providers
    for name, members in combos.items():
        hit_a = tot_a = hit_ab = tot_ab = other = 0
        for r in reports:
            keys = set().union(*[found[(r.label, p)] for p in members])
            ba, bab = _baseline(r, ("A",)), _baseline(r, ("A", "B"))
            hit_a += len(ba & keys); tot_a += len(ba)
            hit_ab += len(bab & keys); tot_ab += len(bab)
            other += len(keys - bab)
        if len(members) == 1:
            p = members[0]
            l = sorted(lat[p])
            extra = f"| {empty[p]}/{q_per_provider} | {l[len(l) // 2]:.1f} | {PROVIDERS.get(p, '?')} |"
        else:
            extra = "| | | |"
        print(f"| {name} | {hit_a}/{tot_a} ({100 * hit_a / max(tot_a, 1):.0f}%) | "
              f"{hit_ab}/{tot_ab} ({100 * hit_ab / max(tot_ab, 1):.0f}%) | {other} {extra}")


# ---------- main ----------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reports", type=Path, help="folder of earlier report .html files")
    ap.add_argument("--themes", type=int, default=3, help="themes per report (x3 query patterns)")
    ap.add_argument("--providers", default=",".join(PROVIDERS))
    ap.add_argument("--contact-n", type=int, default=10, help="Tier-A creators for the contact check")
    ap.add_argument("--contact-providers", default=",".join(CONTACT_PROVIDERS))
    ap.add_argument("--evidence-n", type=int, default=3, help="creators for the deep-dive evidence check (0 = skip)")
    ap.add_argument("--max-spend", type=Decimal, default=Decimal("1.50"), help="refuse to start above this estimate")
    ap.add_argument("--skip-discovery", action="store_true", help="only the contact / evidence checks")
    ap.add_argument("--pipeline-contacts", action="store_true",
                    help="also run the real contact step (own-site links first, search fallback)")
    ap.add_argument("--linkedin-sources", action="store_true",
                    help="compare LinkedIn people-search endpoints on every creator with a listed LinkedIn")
    ap.add_argument("--linkedin-expensive-n", type=int, default=6,
                    help="run endpoints above $0.02/call on only this many creators")
    ap.add_argument("--linkedin-only", default="",
                    help="comma-separated substrings: keep only matching LinkedIn sources")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.linkedin_only:
        keep = [k.strip() for k in a.linkedin_only.split(",") if k.strip()]
        for name in list(LINKEDIN_SOURCES):
            if not any(k in name for k in keep):
                del LINKEDIN_SOURCES[name]

    files = sorted(a.reports.glob("*.htm*"))
    if not files:
        print(f"no .html reports in {a.reports}", file=sys.stderr)
        return 2
    reports = [parse_report(f, f"report {chr(65 + i)}") for i, f in enumerate(files)]
    providers = [p.strip() for p in a.providers.split(",") if p.strip()]
    cproviders = [p.strip() for p in a.contact_providers.split(",") if p.strip()]

    n_q = 0 if a.skip_discovery else \
        sum(len(_queries(r.themes[:a.themes], list(WEB_PLATFORMS), a.themes)) for r in reports)
    est = n_q * sum(PROVIDERS.get(p, Decimal("0.008")) for p in providers)
    n_c = min(a.contact_n, sum(1 for r in reports for c in r.creators if c.tier == "A" and (c.linkedin or c.twitter)))
    est += n_c * 2 * sum(PROVIDERS.get(p, Decimal("0.008")) for p in cproviders)
    est += a.evidence_n * Decimal("0.012")
    if a.pipeline_contacts:   # ≤ 1 LinkedIn people search and maybe one page fetch per creator
        est += n_c * Decimal("0.012")
    if a.linkedin_sources:
        n_l = sum(1 for r in reports for c in r.creators if c.linkedin)
        est += sum(Decimal(str(p)) * (min(n_l, a.linkedin_expensive_n) if p > 0.02 else n_l)
                   for _, _, p in LINKEDIN_SOURCES.values())
    print(f"<!-- plan: {len(reports)} reports, {n_q} discovery queries x {len(providers)} providers, "
          f"{n_c} creators x 2 contact queries x {len(cproviders)} providers, {a.evidence_n} evidence runs; "
          f"estimated ${est:.2f} -->")
    if a.dry_run:
        return 0
    if est > a.max_spend:
        print(f"estimate ${est:.2f} exceeds --max-spend ${a.max_spend}; lower --themes / --contact-n", file=sys.stderr)
        return 3
    if not glasser.available():
        print("GLASSER_API_KEY is not set", file=sys.stderr)
        return 2

    print("\n### Reference reports\n")
    print("| report | creators | Tier A | web Tier A (substack/blog/youtube) | web Tier A+B | listed LinkedIn | listed X |")
    print("|---|---|---|---|---|---|---|")
    for r in reports:
        print(f"| {r.label} | {len(r.creators)} | {sum(c.tier == 'A' for c in r.creators)} | {len(_baseline(r, ('A',)))} "
              f"| {len(_baseline(r, ('A', 'B')))} | {sum(bool(c.linkedin) for c in r.creators)} | {sum(bool(c.twitter) for c in r.creators)} |")

    if not a.skip_discovery:
        discovery_table(reports, a.themes, providers)

    if a.contact_n and (cproviders or a.pipeline_contacts):
        picked = contact_picks(reports, a.contact_n)
        print(f"\n### LinkedIn / X lookup vs the reports ({len(picked)} Tier-A creators with a listed profile)\n")
        print("Each cell: same profile as the report / a different profile / none, after the pipeline's name check.\n")
        print("| lookup | LinkedIn | X |")
        print("|---|---|---|")
        rows: dict[str, dict] = {}
        if cproviders:
            cres, _ = contact_bench(reports, a.contact_n, cproviders)
            rows.update({f"search only: {p}": cres[p] for p in cproviders})
        if a.pipeline_contacts:
            pres = pipeline_contact_bench(picked)
            rows["pipeline, free sources only (Substack data + own-site links)"] = pres["free"]
            rows["pipeline, free sources then search fallback (default)"] = pres["full"]
        for label, d in rows.items():
            print(f"| {label} | {d['li_match']}/{d['li_other']}/{d['li_none']} of {d['li_n']} "
                  f"| {d['x_match']}/{d['x_other']}/{d['x_none']} of {d['x_n']} |")

    if a.linkedin_sources:
        stats, per = linkedin_source_bench(reports, a.linkedin_expensive_n)
        print(f"\n### LinkedIn people search ({stats['creators']} report creators with a listed LinkedIn)\n")
        print(f"The person behind the channel was found from free sources for {stats['person_found']} of "
              f"{stats['creators']} (Substack author, Apple Podcasts artist, a name in the title).\n")
        print("Each cell: same profile as the report / a different profile / nothing / no person name to search.\n")
        print("| endpoint | $/call | result |")
        print("|---|---|---|")
        for src, (_, _, price) in LINKEDIN_SOURCES.items():
            d = per[src]
            print(f"| {src} | {price} | {d['match']} / {d['other']} / {d['none_found']} / {d['no_person']} of {d['n']} |")

    if a.evidence_n:
        ev = evidence_bench(reports, a.evidence_n)
        li_w = sum(r["li_want"] for r in ev); li_i = sum(r["li_in"] for r in ev)
        x_w = sum(r["x_want"] for r in ev); x_i = sum(r["x_in"] for r in ev)
        print(f"\n### Deep-dive evidence ({len(ev)} deep-dived creators)\n")
        print("Does the evidence the new deep-dive hands to the LLM contain the report's profile?\n")
        print(f"- LinkedIn present: {li_i}/{li_w}")
        print(f"- X present: {x_i}/{x_w}")
        print(f"- average pages fetched: {sum(r['pages'] for r in ev) / max(len(ev), 1):.1f}, "
              f"search results: {sum(r['results'] for r in ev) / max(len(ev), 1):.0f}")

    print(f"\n_Glasser spend for this run: ${glasser.spend()}_")
    return 0


if __name__ == "__main__":
    sys.exit(main())
