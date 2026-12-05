"""Deep-dive enrichment for ranked creators: search → fetch → synthesize.

Replaces the old Apodex deep-research model. For each creator:
  1. Glasser web searches (channel, recent posts, contact, LinkedIn, X).
  2. Glasser fetches the text of the channel/about page + the top 3-4 result pages.
  3. An OpenRouter model fills the same JSON schema as before, using ONLY that
     evidence (URLs included); quotes and contacts not found in the evidence are
     dropped after the call.

The payload shape is unchanged so pipeline.py rendering keeps working. Without a
GLASSER_API_KEY (or when no evidence comes back) it degrades to the old best-effort
prompt and labels the result as "no live search".
"""

from __future__ import annotations

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from pitchfinder import glasser
from pitchfinder.llm import _call_json, model_for

logger = logging.getLogger("pitchfinder.research")

METHOD_GLASSER = "glasser_search+llm"
METHOD_LLM_ONLY = "llm_only"

# Empty/default payload returned on any failure so the renderer never crashes.
EMPTY_PAYLOAD = {
    "verified_active": None,
    "recent_themes": [],
    "sharp_quotes": [],
    "current_stance": "",
    "pitch_hook": "",
    "contact": {
        "email": "",
        "twitter": "",
        "linkedin": "",
        "contact_form": "",
        "preferred_channel": "",
        "notes": "",
    },
    "error": None,
}

# Pages we never fetch as evidence: people-data brokers, social networks the fetcher
# cannot read, and aggregators that add nothing over the creator's own pages.
_SKIP_FETCH = ("linkedin.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
               "tiktok.com", "zoominfo.com", "contactout.com", "rocketreach.co", "spokeo.com",
               "fastpeoplesearch.com", "wiza.co", "apollo.io", "signalhire.com", "lusha.com",
               "muckrack.com", "reddit.com", "youtube.com/watch")
_SOCIAL = ("linkedin.com", "x.com", "twitter.com")

PAGE_CHARS = 6000          # per fetched page
MAX_FETCH = 4              # pages fetched per creator (plus nothing else is paid)


def deep_research_model() -> str:
    return model_for("deepdive")


def _norm_model(model: str | None) -> str:
    """Deep-dive model: explicit > PITCHFINDER_DEEPDIVE_MODEL > provider default.
    Retired apodex-* ids and ids from another provider's namespace are ignored."""
    return model_for("deepdive", model)


# ---------- evidence ----------

def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _queries(name: str, url: str) -> list[str]:
    year = datetime.now(timezone.utc).year
    host = _host(url)
    qs = [f'"{name}" newsletter OR podcast OR youtube',
          f"{name} {year} latest posts",
          f"{name} linkedin",
          f"{name} twitter OR x.com"]
    if host and not any(s in host for s in ("youtube.com", "apple.com", "spotify.com")):
        qs.insert(1, f"site:{host} {name}")
    return qs


def gather_evidence(creator_name: str, creator_url: str, max_fetch: int = MAX_FETCH) -> dict:
    """Search + fetch through Glasser. Returns {"results": [...], "pages": [...]}.

    results: [{title, url, snippet, query}] (deduped by URL)
    pages:   [{url, title, text}] (text truncated to PAGE_CHARS)
    Never raises; empty lists when Glasser is unavailable.
    """
    if not glasser.available():
        return {"results": [], "pages": []}
    queries = _queries(creator_name, creator_url)
    with ThreadPoolExecutor(max_workers=len(queries)) as ex:
        batches = list(ex.map(lambda q: (q, glasser.search(q, 8)), queries))
    seen: set[str] = set()
    results: list[dict] = []
    for q, rows in batches:
        for r in rows:
            u = r.get("url") or ""
            if u and u not in seen:
                seen.add(u)
                results.append({**r, "query": q})

    # Fetch the creator's own channel first, then the best non-social, non-broker results.
    to_fetch: list[str] = []
    own = creator_url.rstrip("/") if creator_url else ""
    if own and not any(s in own for s in _SKIP_FETCH):
        to_fetch.append(own + "/about" if "substack.com" in own else own)
    own_host = _host(own)
    ranked = sorted(results, key=lambda r: (0 if own_host and _host(r["url"]) == own_host else 1))
    for r in ranked:
        u = r["url"]
        if len(to_fetch) >= max_fetch:
            break
        if any(s in u for s in _SKIP_FETCH) or u.rstrip("/") in {x.rstrip("/") for x in to_fetch}:
            continue
        to_fetch.append(u)
    pages: list[dict] = []
    if to_fetch:
        with ThreadPoolExecutor(max_workers=len(to_fetch)) as ex:
            for page in ex.map(lambda u: glasser.fetch(u, max_chars=PAGE_CHARS), to_fetch):
                if page:
                    pages.append(page)
    return {"results": results, "pages": pages}


def _evidence_block(ev: dict) -> str:
    lines = ["SEARCH RESULTS (title — url — snippet):"]
    for r in ev["results"][:40]:
        lines.append(f"- {r.get('title', '')[:160]} — {r['url']} — {r.get('snippet', '')[:300]}")
    for i, p in enumerate(ev["pages"], 1):
        lines.append(f"\nPAGE {i}: {p['url']}\nTITLE: {p.get('title', '')}\n{p['text']}")
    return "\n".join(lines)


def _research_prompt_evidence(creator_name: str, creator_url: str, launch_description: str,
                              evidence: str, today: str) -> str:
    return f"""You are doing deep research on an AI/tech creator to inform a personalized pitch.
Today is {today}. You have NO web access: use ONLY the EVIDENCE below, gathered by a live
web search a moment ago. Every fact must come from the evidence; if the evidence does not
show something, leave that field empty. Never guess.

CREATOR: {creator_name}
CHANNEL: {creator_url}

LAUNCH WE'RE PITCHING:
{launch_description}

Tasks:
1. verified_active: true only if the evidence shows a post/episode/video dated within the last
   6 months; false if the evidence shows the newest work is older; null if no dates are shown.
2. 3-5 dominant themes they have covered recently (from the evidence).
3. 2-3 sharp quotes or arguments that connect to the launch's problem space. Each "quote" must be
   copied VERBATIM from the evidence text, and "source" must be one of the evidence URLs.
4. Their current stance on the launch's topic area, 2-4 sentences, grounded in the evidence.
5. The single best opening line for a cold pitch email, referencing one specific piece of their
   work that appears in the evidence.
6. Their PUBLIC LinkedIn profile URL and X/Twitter handle as they appear in the evidence. The
   profile must belong to this creator (a different person with the same name does not count).
   Leave "email" empty — email is not collected. A contact form URL is fine if one appears.

EVIDENCE:
{evidence}

Return JSON only, no prose, no markdown fences:
{{
  "verified_active": true,
  "recent_themes": ["theme 1", "theme 2", "..."],
  "sharp_quotes": [
    {{"quote": "exact words from the evidence", "source": "https://... (an evidence URL)", "date": "2026-04"}}
  ],
  "current_stance": "one paragraph summary",
  "pitch_hook": "one-line cold-email opener",
  "contact": {{
    "email": "name@domain.com or empty",
    "twitter": "@handle or empty",
    "linkedin": "https://linkedin.com/in/... or empty",
    "contact_form": "https://... or empty",
    "preferred_channel": "e.g. 'Twitter DM, replies fastest there' or empty",
    "notes": "e.g. 'No public email; pitch via podcast inquiry form' or empty"
  }}
}}"""


def _squash(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _ground(out: dict, ev: dict) -> dict:
    """Drop quotes / contacts that do not appear in the evidence (anti-hallucination)."""
    urls = {r["url"].rstrip("/") for r in ev["results"]} | {p["url"].rstrip("/") for p in ev["pages"]}
    corpus = _squash(" ".join([p["text"] for p in ev["pages"]] +
                              [f"{r.get('title', '')} {r.get('snippet', '')}" for r in ev["results"]]))
    raw = " ".join([p["text"] for p in ev["pages"]] +
                   [f"{r['url']} {r.get('title', '')} {r.get('snippet', '')}" for r in ev["results"]]).lower()
    kept = []
    for q in out["sharp_quotes"]:
        src_ok = q["source"].rstrip("/") in urls
        text = _squash(q["quote"])
        if src_ok and text and text in corpus:
            kept.append(q)
    out["sharp_quotes"] = kept
    c = out["contact"]
    if c.get("email") and c["email"].lower() not in raw:
        c["email"] = ""
    tw = (c.get("twitter") or "").lstrip("@").lower()
    if tw and tw not in raw:
        c["twitter"] = ""
    li = (c.get("linkedin") or "").lower()
    if li:
        slug = li.rstrip("/").rsplit("/", 1)[-1]
        if not slug or slug not in raw:
            c["linkedin"] = ""
    if c.get("contact_form") and c["contact_form"].rstrip("/") not in urls and c["contact_form"].lower() not in raw:
        c["contact_form"] = ""
    return out


def _normalize_payload(result: dict, chosen_model: str) -> dict:
    out = dict(EMPTY_PAYLOAD)
    out["verified_active"] = bool(result.get("verified_active", True)) if result.get("verified_active") is not None else None
    out["recent_themes"] = [str(t) for t in result.get("recent_themes", []) if t][:8]
    quotes_raw = result.get("sharp_quotes", []) or []
    cleaned_quotes: list[dict] = []
    for q in quotes_raw:
        if isinstance(q, dict) and q.get("quote"):
            cleaned_quotes.append(
                {
                    "quote": str(q["quote"])[:600],
                    "source": str(q.get("source", "")),
                    "date": str(q.get("date", ""))[:7],
                }
            )
    out["sharp_quotes"] = cleaned_quotes[:5]
    out["current_stance"] = str(result.get("current_stance", ""))[:1200]
    out["pitch_hook"] = str(result.get("pitch_hook", ""))[:400]

    contact_in = result.get("contact") or {}
    out["contact"] = dict(EMPTY_PAYLOAD["contact"])
    if isinstance(contact_in, dict):
        out["contact"] = {
            "email": str(contact_in.get("email", ""))[:200],
            "twitter": str(contact_in.get("twitter", ""))[:80],
            "linkedin": str(contact_in.get("linkedin", ""))[:300],
            "contact_form": str(contact_in.get("contact_form", ""))[:500],
            "preferred_channel": str(contact_in.get("preferred_channel", ""))[:300],
            "notes": str(contact_in.get("notes", ""))[:400],
        }
    out["_source_model"] = chosen_model
    return out


def deep_dive_creator(
    creator_name: str,
    creator_url: str,
    launch_description: str,
    max_tokens: int = 4096,
    model: str | None = None,
) -> dict:
    """Run a deep-research pass on a single creator.

    With Glasser evidence: grounded synthesis (`_method` = glasser_search+llm).
    Without it: best-effort from training data (`_method` = llm_only), honest about
    what cannot be verified.

    Returns a dict matching EMPTY_PAYLOAD's shape plus `_source_model`, `_method`,
    `_evidence_urls`. Never raises — failures return EMPTY_PAYLOAD with `error` populated.
    """
    chosen_model = _norm_model(model)
    ev = gather_evidence(creator_name, creator_url)
    has_evidence = bool(ev["pages"] or ev["results"])
    method = METHOD_GLASSER if has_evidence else METHOD_LLM_ONLY
    if has_evidence:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        prompt = _research_prompt_evidence(creator_name, creator_url, launch_description,
                                           _evidence_block(ev), today)
    else:
        prompt = _research_prompt_best_effort(creator_name, creator_url, launch_description)

    def _fail(msg: str) -> dict:
        payload = dict(EMPTY_PAYLOAD)
        payload["error"] = msg
        payload["_source_model"] = chosen_model
        payload["_method"] = method
        return payload

    try:
        result = _call_json(chosen_model, prompt, max_tokens=max_tokens)
    except Exception as exc:
        logger.warning("deep_dive_creator failed for %s (model=%s): %s", creator_name, chosen_model, exc)
        return _fail(f"{type(exc).__name__}: {exc}")
    if not isinstance(result, dict):
        return _fail("non-dict response")

    out = _normalize_payload(result, chosen_model)
    if has_evidence:
        out = _ground(out, ev)
        out["_evidence_urls"] = [p["url"] for p in ev["pages"]]
    out["_method"] = method
    return out


def _research_prompt_best_effort(creator_name: str, creator_url: str, launch_description: str) -> str:
    return f"""You are helping prepare a pitch to an AI/tech creator. You do NOT have live web search — answer from your training data and be honest about uncertainty. Leave any field empty rather than fabricate.

CREATOR: {creator_name}
CHANNEL: {creator_url}

LAUNCH WE'RE PITCHING:
{launch_description}

Based ONLY on what you reliably know about this creator from your training:
1. Do you remember whether they were still active recently? (Set verified_active to true if you have strong evidence, null/missing if uncertain.)
2. What 3-5 dominant themes do they typically cover?
3. If you can recall any specific argument or position they have made that connects to the launch's problem space, list it as a quote. Do NOT fabricate quotes. If unsure, leave sharp_quotes as an empty array.
4. Summarize their general stance on the launch's topic area in one paragraph (based on training data).
5. Suggest the single best opening line for a cold pitch email to them, referencing the kind of work they do.
6. Public contact info you reliably know (e.g. well-known Twitter handle, public email if widely known). NEVER guess emails. Leave fields empty if uncertain.

Return JSON only, no prose, no markdown fences:
{{
  "verified_active": true,
  "recent_themes": ["theme 1", "theme 2", "..."],
  "sharp_quotes": [
    {{"quote": "exact words in quotes", "source": "https://...", "date": "2026-04"}}
  ],
  "current_stance": "one paragraph summary",
  "pitch_hook": "one-line cold-email opener",
  "contact": {{
    "email": "name@domain.com or empty",
    "twitter": "@handle or empty",
    "linkedin": "https://linkedin.com/in/... or empty",
    "contact_form": "https://... or empty",
    "preferred_channel": "e.g. 'Twitter DM, replies fastest there' or empty",
    "notes": "Mark anything uncertain. E.g. 'no public email known'"
  }}
}}"""


def time_deep_dive(creator_name: str, creator_url: str, launch_description: str) -> tuple[dict, float]:
    """Self-test helper: returns (payload, seconds)."""
    t0 = time.time()
    payload = deep_dive_creator(creator_name, creator_url, launch_description)
    return payload, time.time() - t0
