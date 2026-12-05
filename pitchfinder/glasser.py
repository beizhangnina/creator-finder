"""Glasser client — one key for paid web search / page fetch providers.

Glasser (https://glasser.ai) runs Provider endpoints through one HTTP API:

  POST {GLASSER_BASE_URL}/v1/runs   {"provider", "endpoint", "input"}
       headers: Authorization: Bearer <GLASSER_API_KEY>, idempotency-key: <uuid>
       -> 200 finished Run, or 202 still running (poll GET /v1/runs/{id})
  Run: {id, status, output (provider-native JSON), provider_response{http_status,error}, charge_usd}

Defaults come from benchmarks/glasser-search.md:
  search      anyapi:/brave.search       (Brave index, ~$0.0009/call; best recall vs earlier reports)
  supplement  serper:/search             (Google index, ~$0.001/call; merged into discovery, best pair)
  fallback    serper:/search             (used when the primary returns nothing)
  semantic    exa:/search?type=instant   (natural-language fallback discovery, ~$0.004/call)
  fetch       firecrawl:/v2/scrape       (~$0.001/page)

Contract for search()/fetch(): never raise. No key, a refused request, a provider error or
a timeout logs a warning and returns [] / None — same as the old Brave/Querit clients.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from decimal import Decimal
from typing import Any, Callable, Optional

import httpx

logger = logging.getLogger("pitchfinder.glasser")

DEFAULT_BASE_URL = "https://api.glasser.ai"
DEFAULT_SEARCH = "anyapi:/brave.search"
DEFAULT_FALLBACK = "serper:/search"
DEFAULT_SUPPLEMENT = "serper:/search"
DEFAULT_FETCH = "firecrawl:/v2/scrape"
# Semantic index for natural-language discovery queries (fallback discovery, "glasser-exa").
SEMANTIC_SEARCH = "exa:/search?type=instant"

HTTP_TIMEOUT = 130.0      # above the slowest sync endpoint window we use (firecrawl 120s)
MAX_WAIT = 180.0          # cap on polling an async (202) Run
POLL_INTERVAL = 1.5


class GlasserError(RuntimeError):
    """A Run was refused, failed, or the Provider returned an error."""


# ---------- config ----------

def api_key() -> Optional[str]:
    return os.getenv("GLASSER_API_KEY") or None


def available() -> bool:
    return bool(api_key())


def _base_url() -> str:
    return (os.getenv("GLASSER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def parse_spec(spec: str) -> tuple[str, str]:
    """'provider:/endpoint' -> (provider, endpoint). The endpoint may contain ':' or '?'."""
    provider, sep, endpoint = (spec or "").partition(":")
    if not sep or not provider or not endpoint.startswith("/"):
        raise ValueError(f"bad Glasser endpoint spec {spec!r}; expected 'provider:/endpoint'")
    return provider.strip(), endpoint.strip()


def search_spec() -> str:
    """Primary search endpoint. GLASSER_SEARCH_PROVIDER + GLASSER_SEARCH_ENDPOINT override it."""
    p, e = os.getenv("GLASSER_SEARCH_PROVIDER"), os.getenv("GLASSER_SEARCH_ENDPOINT")
    return f"{p}:{e}" if p and e else DEFAULT_SEARCH


def fallback_spec() -> Optional[str]:
    """Used only when the primary returns nothing. Set GLASSER_SEARCH_FALLBACK='' to disable."""
    v = os.getenv("GLASSER_SEARCH_FALLBACK")
    if v is None:
        return DEFAULT_FALLBACK
    return v.strip() or None


def supplement_spec() -> str:
    """Second index merged into web discovery (provider "glasser-supplement")."""
    return os.getenv("GLASSER_DISCOVERY_SUPPLEMENT") or DEFAULT_SUPPLEMENT


def fetch_spec() -> str:
    return os.getenv("GLASSER_FETCH_ENDPOINT") or DEFAULT_FETCH


# ---------- spend accounting (process-wide, for logs and benchmarks) ----------

_spend_lock = threading.Lock()
_spend = [Decimal("0")]


def _add_spend(charge: Any) -> None:
    if charge in (None, ""):
        return
    try:
        with _spend_lock:
            _spend[0] += Decimal(str(charge))
    except Exception:
        pass


def spend() -> Decimal:
    """Total charge_usd of Runs made by this process."""
    with _spend_lock:
        return _spend[0]


# ---------- runs ----------

def run(provider: str, endpoint: str, input: dict, *, timeout: float = HTTP_TIMEOUT,
        max_wait: float = MAX_WAIT, client: Optional[httpx.Client] = None) -> dict:
    """Execute one Glasser Run and return {"output", "charge_usd", "id", "status"}.

    Raises GlasserError when there is no key, the request is refused, the Run fails, or the
    Provider answers with a non-2xx status (a COMPLETED Run can still carry a Provider error).
    """
    key = api_key()
    if not key:
        raise GlasserError("GLASSER_API_KEY is not set")
    base = _base_url()
    auth = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    body = {"provider": provider, "endpoint": endpoint, "input": input}
    # One idempotency key per intended execution: a retry with the same key and body
    # returns the original Run instead of charging a second one.
    headers = {**auth, "idempotency-key": str(uuid.uuid4())}
    own = client is None
    c = client or httpx.Client(timeout=timeout)
    try:
        resp = None
        for attempt in range(2):
            try:
                resp = c.post(f"{base}/v1/runs", json=body, headers=headers, timeout=timeout)
                break
            except httpx.TransportError as exc:
                if attempt:
                    raise GlasserError(f"{provider}{endpoint}: {type(exc).__name__}: {exc}") from exc
        assert resp is not None
        if resp.status_code not in (200, 202):
            raise GlasserError(f"{provider}{endpoint}: HTTP {resp.status_code}: {_error_text(resp)}")
        data = resp.json()
        deadline = time.monotonic() + max_wait
        while data.get("status") in ("QUEUED", "RUNNING"):
            if time.monotonic() > deadline:
                raise GlasserError(f"{provider}{endpoint}: run {data.get('id')} still {data.get('status')} after {max_wait:.0f}s")
            time.sleep(POLL_INTERVAL)
            r = c.get(f"{base}/v1/runs/{data['id']}", headers=auth, timeout=timeout)
            if r.status_code != 200:
                raise GlasserError(f"{provider}{endpoint}: get run HTTP {r.status_code}: {_error_text(r)}")
            data = r.json()
    finally:
        if own:
            c.close()

    _add_spend(data.get("charge_usd"))
    status = data.get("status")
    if status != "COMPLETED":
        failure = data.get("failure") or {}
        raise GlasserError(f"{provider}{endpoint}: run {status}: {failure.get('kind', '')} {failure.get('message', '')}".strip())
    pr = data.get("provider_response") or {}
    http_status = pr.get("http_status") or 200
    if http_status >= 300:
        raise GlasserError(f"{provider}{endpoint}: provider HTTP {http_status}: {str(pr.get('error'))[:300]}")
    return {"output": data.get("output"), "charge_usd": data.get("charge_usd"),
            "id": data.get("id"), "status": status}


def solution(path: str, body: dict, *, timeout: float = 120, max_wait: float = 120) -> dict:
    """Call a Glasser Solution (POST /v1/solutions/<path>), e.g. gtm/social_research."""
    key = api_key()
    if not key:
        raise GlasserError("GLASSER_API_KEY is not set")
    # 202 = still running. Re-sending with the same idempotency key returns the original
    # call (charged once) instead of starting a new one, so wait and ask again.
    headers = {"Authorization": f"Bearer {key}", "idempotency-key": str(uuid.uuid4())}
    deadline = time.monotonic() + max_wait
    while True:
        r = httpx.post(f"{_base_url()}/v1/solutions/{path}", json=body, timeout=timeout, headers=headers)
        if r.status_code != 202 or time.monotonic() > deadline:
            break
        time.sleep(POLL_INTERVAL)
    if r.status_code not in (200, 201):
        raise GlasserError(f"solution {path}: HTTP {r.status_code}: {_error_text(r)}")
    data = r.json()
    _add_spend(data.get("charge_usd"))
    return data


def _error_text(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error")
        if isinstance(err, dict):
            return f"{err.get('code', '')} {err.get('message', '')}".strip()[:300]
        return str(err)[:300]
    except Exception:
        return resp.text[:300]


# ---------- search: per-endpoint input builders + output normalizers ----------

def _dig(obj: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(k)
    return obj


def _rows(items: Any, url: str, title: str, snippet: str) -> list[dict[str, str]]:
    out = []
    for x in items or []:
        if isinstance(x, dict) and x.get(url):
            out.append({"title": str(x.get(title) or ""), "url": str(x[url]),
                        "snippet": str(x.get(snippet) or "")})
    return out


_Builder = Callable[[str, int], dict]
_Normalizer = Callable[[Any], list]

# (provider, endpoint) -> (input builder, output normalizer). Shapes verified against live Runs.
_SEARCH: dict[tuple[str, str], tuple[_Builder, _Normalizer]] = {
    ("anyapi", "/brave.search"): (
        lambda q, n: {"query": q, "limit": min(max(n, 1), 20)},
        lambda o: _rows(_dig(o, "output", "data", "items"), "url", "title", "snippet")),
    ("anyapi", "/google.search"): (
        lambda q, n: {"query": q, "limit": min(max(n, 1), 100)},
        lambda o: _rows(_dig(o, "output", "data", "results"), "link", "title", "snippet")),
    ("brave", "/web/search"): (
        lambda q, n: {"q": q, "count": min(max(n, 1), 20)},
        lambda o: _rows(_dig(o, "web", "results"), "url", "title", "description")),
    ("exa", "/search"): (
        lambda q, n: {"query": q, "numResults": min(max(n, 1), 100)},
        lambda o: _rows(_dig(o, "results"), "url", "title", "text")),
    ("exa", "/search?type=instant"): (
        lambda q, n: {"query": q, "numResults": min(max(n, 1), 100)},
        lambda o: _rows(_dig(o, "results"), "url", "title", "text")),
    ("tinyfish", "/search"): (
        lambda q, n: {"query": q},
        lambda o: _rows(_dig(o, "results"), "url", "title", "snippet")),
    ("firecrawl", "/v2/search"): (
        lambda q, n: {"query": q, "limit": min(max(n, 1), 100), "sources": ["web"]},
        lambda o: _rows(_dig(o, "data", "web"), "url", "title", "description")),
    ("serper", "/search"): (
        lambda q, n: {"q": q, "num": min(max(n, 1), 20)},
        lambda o: _rows(_dig(o, "organic"), "link", "title", "snippet")),
    ("tavily", "/search"): (
        lambda q, n: {"query": q, "max_results": min(max(n, 0), 20)},
        lambda o: _rows(_dig(o, "results"), "url", "title", "content")),
}


def search_endpoints() -> list[str]:
    """Supported 'provider:/endpoint' specs for GLASSER_SEARCH_* settings."""
    return [f"{p}:{e}" for p, e in _SEARCH]


def _search_once(spec: str, query: str, count: int) -> list[dict[str, str]]:
    provider, endpoint = parse_spec(spec)
    entry = _SEARCH.get((provider, endpoint))
    if not entry:
        raise ValueError(f"unsupported Glasser search endpoint {spec!r}; supported: {search_endpoints()}")
    build, normalize = entry
    res = run(provider, endpoint, build(query, count))
    return normalize(res["output"])[:count]


def search(query: str, count: int = 10, spec: Optional[str] = None) -> list[dict[str, str]]:
    """Web search through Glasser -> [{title, url, snippet}].

    With no explicit spec: the configured primary, then the fallback if the primary
    returns nothing or errors. An explicit spec never falls back. Never raises.
    """
    if not available():
        return []
    chain = [spec] if spec else [search_spec(), fallback_spec()]
    for s in [x for x in chain if x]:
        try:
            rows = _search_once(s, query, count)
        except Exception as exc:
            logger.warning("Glasser search %s failed (%r): %s", s, query, exc)
            continue
        if rows:
            return rows
    return []


# ---------- fetch ----------

def _fetch_input(provider: str, endpoint: str, url: str) -> dict:
    if (provider, endpoint) == ("firecrawl", "/v2/scrape"):
        # firecrawl requires these exact values on Glasser (no cache writes, main content only)
        return {"url": url, "formats": ["markdown"], "onlyMainContent": True,
                "parsers": [], "storeInCache": False}
    if (provider, endpoint) == ("anyapi", "/web.scrape"):
        return {"url": url, "formats": ["markdown"], "onlyMainContent": True}
    if (provider, endpoint) == ("tinyfish", "/fetch"):
        return {"urls": [url], "format": "markdown"}
    raise ValueError(f"unsupported Glasser fetch endpoint {provider}:{endpoint}")


def _fetch_output(provider: str, output: Any) -> tuple[str, str]:
    """-> (title, text)."""
    if provider == "firecrawl":
        data = _dig(output, "data") or {}
        return str(_dig(data, "metadata", "title") or ""), str(data.get("markdown") or "")
    if provider == "anyapi":
        data = _dig(output, "output", "data") or {}
        return str(data.get("title") or _dig(data, "metadata", "title") or ""), str(data.get("markdown") or "")
    if provider == "tinyfish":
        first = (_dig(output, "results") or [{}])[0] or {}
        return str(first.get("title") or ""), str(first.get("text") or first.get("markdown") or "")
    return "", ""


def fetch(url: str, max_chars: int = 12000, spec: Optional[str] = None) -> Optional[dict[str, str]]:
    """Fetch one page as text -> {url, title, text} or None. Never raises."""
    if not available() or not url:
        return None
    try:
        provider, endpoint = parse_spec(spec or fetch_spec())
        res = run(provider, endpoint, _fetch_input(provider, endpoint, url))
        title, text = _fetch_output(provider, res["output"])
    except Exception as exc:
        logger.warning("Glasser fetch failed (%s): %s", url, exc)
        return None
    text = text.strip()
    if not text:
        return None
    return {"url": url, "title": title, "text": text[:max_chars]}
