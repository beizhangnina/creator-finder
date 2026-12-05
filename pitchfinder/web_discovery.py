"""Cheap, broad creator discovery via web search (Glasser).

Why: the rest of discovery only finds creators that already have a known RSS feed
(seed library + LLM fallback). This sweeps the open web for newsletters / blogs /
YouTube channels on the launch themes, resolves their feeds, and emits seed-loadable
candidates — the wide top of the funnel before scoring + tiering + deep-dive.

Providers (all normalized to [{"title","url","snippet"}]):
  glasser            : Glasser primary search (default anyapi:/brave.search; falls back to
                       GLASSER_SEARCH_FALLBACK when empty). See pitchfinder/glasser.py.
  glasser-supplement : second index merged with the primary (default serper:/search,
                       GLASSER_DISCOVERY_SUPPLEMENT) — the best-recall pair against earlier
                       reports (benchmarks/glasser-search.md).
  glasser-exa        : Glasser semantic search (exa:/search?type=instant), optional.
  brave        : legacy direct Brave API, only if BRAVE_API_KEY is set.
  GET  {BRAVE_SEARCH_URL}?q=..&count=N   header X-Subscription-Token
       -> {"web": {"results": [{"title","url","description"}]}}

Env-gated: a provider with no key is silently skipped.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional
from urllib.parse import urlparse

import threading
import time

import feedparser
import httpx

from pitchfinder import glasser
from pitchfinder.discovery import HTTP_TIMEOUT, _slugify, resolve_feed_url, search_podcasts

logger = logging.getLogger("pitchfinder.web_discovery")


def feed_title(feed_url: str) -> Optional[str]:
    """The feed's own <title> = the publication/channel name (not a post title).
    Web search results are often individual posts, so prefer this for naming."""
    if not feed_url:
        return None
    try:
        parsed = feedparser.parse(feed_url)
        t = (parsed.feed.get("title") or "").strip() if parsed and parsed.feed else ""
        # strip trailing " | Substack" / " - YouTube" noise
        t = t.split(" | ")[0].split(" - YouTube")[0].strip()
        return t or None
    except Exception:
        return None


# ---------- provider clients ----------

def _glasser_search(query: str, count: int = 10) -> list[dict[str, Any]]:
    return glasser.search(query, count)


def _glasser_supplement_search(query: str, count: int = 10) -> list[dict[str, Any]]:
    return glasser.search(query, count, spec=glasser.supplement_spec())


def _glasser_semantic_search(query: str, count: int = 10) -> list[dict[str, Any]]:
    return glasser.search(query, count, spec=glasser.SEMANTIC_SEARCH)


def _brave_search(query: str, count: int = 10) -> list[dict[str, Any]]:
    key = os.getenv("BRAVE_API_KEY") or os.getenv("BRAVE_SEARCH_API_KEY")
    if not key:
        return []
    url = os.getenv("BRAVE_SEARCH_URL", "https://api.search.brave.com/res/v1/web/search")
    try:
        r = httpx.get(
            url,
            params={"q": query, "count": min(max(count, 1), 20)},
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        results = (r.json().get("web") or {}).get("results") or []
        return [{"title": x.get("title", ""), "url": x.get("url", ""),
                 "snippet": x.get("description", "")} for x in results]
    except Exception as exc:
        logger.warning("Brave search failed (%r): %s", query, exc)
        return []


_PROVIDERS = {"glasser": _glasser_search, "glasser-supplement": _glasser_supplement_search,
              "glasser-exa": _glasser_semantic_search, "brave": _brave_search}
DEFAULT_PROVIDERS = ["glasser", "glasser-supplement"]
# Names from older brand configs. Querit is gone; "brave" still works as a legacy provider.
_RETIRED = {"querit"}


def _brave_key() -> Optional[str]:
    return os.getenv("BRAVE_API_KEY") or os.getenv("BRAVE_SEARCH_API_KEY")


def providers_available() -> list[str]:
    avail = []
    if glasser.available():
        avail += ["glasser", "glasser-supplement", "glasser-exa"]
    if _brave_key():
        avail.append("brave")
    return avail


def resolve_providers(requested: Optional[list[str]]) -> list[str]:
    """Requested provider names -> the ones usable now. Retired names are dropped; if an
    old config names only retired/keyless providers, fall back to the Glasser defaults."""
    avail = providers_available()
    req = [p for p in (requested or DEFAULT_PROVIDERS) if p not in _RETIRED]
    use = [p for p in req if p in avail]
    if not use:
        use = [p for p in DEFAULT_PROVIDERS if p in avail]
    return use


_brave_lock = threading.Lock()
_brave_last = [0.0]


def web_search(query: str, count: int = 5) -> list[dict[str, Any]]:
    """One web search for contact lookups: Glasser first, legacy Brave (if keyed) second.
    Brave's free tier allows ~1 req/s, so the legacy path is throttled."""
    rows = glasser.search(query, count)
    if rows or not _brave_key():
        return rows
    with _brave_lock:
        dt = time.monotonic() - _brave_last[0]
        if dt < 1.2:
            time.sleep(1.2 - dt)
        _brave_last[0] = time.monotonic()
    return _brave_search(query, count)


# ---------- URL → creator normalization ----------

def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _normalize(url: str, platform_hint: str) -> Optional[tuple[str, str, str]]:
    """Return (platform, creator_root_url, handle) or None if not a usable creator URL."""
    host = _host(url)
    if not host:
        return None

    # Substack (and substack-custom domains we can't detect → only *.substack.com here)
    if host.endswith("substack.com"):
        sub = host.split(".substack.com")[0]
        if sub in ("", "www", "open", "api"):
            return None
        return ("substack", f"https://{host}", sub)

    # YouTube — only channel-rooted URLs (skip /watch, /shorts, /results)
    if "youtube.com" in host:
        path = urlparse(url).path
        for marker in ("/@", "/channel/", "/c/", "/user/"):
            if marker in path:
                seg = path.split(marker, 1)[1].split("/")[0]
                root = f"https://www.youtube.com{path[:path.find(marker)]}{marker}{seg}"
                return ("youtube", root, _slugify(seg))
        return None

    # Skip pure social / aggregator hosts (creators there have no RSS we can pull)
    skip = ("twitter.com", "x.com", "reddit.com", "linkedin.com", "facebook.com",
            "instagram.com", "tiktok.com", "medium.com", "apple.com", "spotify.com")
    if any(s in host for s in skip):
        return None

    # Everything else → treat as a blog; normalize to the domain root.
    if platform_hint == "youtube":
        return None
    return ("blog", f"https://{host}", _slugify(host.replace("www.", "")))


def _queries(themes: list[str], platforms: list[str], per_platform: int) -> list[tuple[str, str]]:
    """(platform_hint, query) pairs. per_platform caps themes used per platform."""
    out: list[tuple[str, str]] = []
    th = themes[:per_platform] if per_platform else themes
    for t in th:
        if "substack" in platforms:
            out.append(("substack", f"site:substack.com {t} newsletter"))
        if "blog" in platforms:
            out.append(("blog", f"{t} newsletter OR blog"))
        if "youtube" in platforms:
            out.append(("youtube", f"{t} youtube channel deep dive OR explained"))
    return out


def provider_label(use: list[str]) -> str:
    """Human label for reports, e.g. 'Glasser: anyapi:/brave.search + exa:/search?type=instant'."""
    parts = []
    for p in use:
        if p == "glasser":
            parts.append(glasser.search_spec())
        elif p == "glasser-supplement":
            parts.append(glasser.supplement_spec())
        elif p == "glasser-exa":
            parts.append(glasser.SEMANTIC_SEARCH)
        else:
            parts.append(f"{p} (direct)")
    parts = list(dict.fromkeys(parts))
    return ("Glasser: " + " + ".join(parts)) if parts else "n/a"


def discover_web_creators(
    themes: list[str],
    platforms: list[str],
    existing_names: Optional[set[str]] = None,
    providers: Optional[list[str]] = None,
    per_platform_queries: int = 4,
    results_per_query: int = 10,
) -> list[dict[str, Any]]:
    """Sweep the web (Glasser) for creators on the given themes; resolve feeds; dedupe.

    Returns candidate dicts in the same shape as discovery.write_candidates_yaml
    expects (name/platform/handle/url/feed_url/topics/influence_score/contact/notes).
    """
    existing = {n.lower() for n in (existing_names or set())}
    use = resolve_providers(providers)
    if not use and "podcast" not in platforms:
        logger.info("No web-search provider key set (GLASSER_API_KEY); skipping.")

    seen_handles: set[tuple[str, str]] = set()
    candidates: list[dict[str, Any]] = []

    # web search → substack / blog / youtube
    for hint, query in _queries(themes, platforms, per_platform_queries):
        rows: list[dict] = []
        for p in use:
            rows += _PROVIDERS[p](query, results_per_query)
        for res in rows:
            norm = _normalize(res.get("url", ""), hint)
            if not norm:
                continue
            platform, root, handle = norm
            if (platform, handle) in seen_handles:
                continue
            feed = resolve_feed_url(platform, root)
            # Prefer the feed's own title (publication/channel name) over the
            # search-result title, which is usually a single post's headline.
            name = feed_title(feed) if feed else None
            if not name:
                name = res.get("title", "").strip().split(" | ")[0].split(" - ")[0].strip()[:120]
            name = name or handle
            if name.lower() in existing:
                continue
            seen_handles.add((platform, handle))
            candidates.append({
                "name": name, "platform": platform, "handle": handle,
                "url": root, "feed_url": feed,
                "topics": [], "influence_score": 50,
                "contact": {"email": None, "other": None},
                "notes": f"DISCOVERED via web search ({provider_label(use)}). "
                         f"{'feed resolved' if feed else 'feed UNRESOLVED — verify'}.",
            })

    # podcasts via iTunes (web search returns un-RSS-able directory pages)
    if "podcast" in platforms:
        for t in themes[:per_platform_queries or len(themes)]:
            for c in search_podcasts(t, limit=results_per_query):
                fu = c.get("feed_url")
                name = (c.get("name") or "").strip()
                if not fu or not name or name.lower() in existing:
                    continue
                handle = _slugify(name)
                if ("podcast", handle) in seen_handles:
                    continue
                seen_handles.add(("podcast", handle))
                candidates.append({
                    "name": name, "platform": "podcast", "handle": handle,
                    "url": c.get("view_url", ""), "feed_url": fu,
                    "topics": c.get("genres", [])[:4], "influence_score": 50,
                    "contact": {"email": None, "other": None},
                    "notes": f"DISCOVERED via iTunes (term: {t}).",
                })

    logger.info("web discovery: %d candidates (providers=%s)", len(candidates), use)
    return candidates
