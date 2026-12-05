"""Contact enrichment — give every creator a reachable channel, cheaply.

Default scope: LinkedIn and X/Twitter only (report priority LinkedIn > X > about page).
Email discovery (RSS owner email, about-page mailto, personal-site crawl) is kept but
OFF unless `with_email=True` (`enrich-contacts --with-email`, or `contacts: {email: true}`
in the brand config), so no web-search spend goes to it by default.

PRECISION OVER RECALL — a wrong contact is worse than none. Contacts come ONLY
from trusted / structured places, never a blind scan of the page body (that pulls
in embedded third-party / ad / footer links):
  - podcast : RSS itunes:owner/email
  - substack: window._preloads JSON → pub.twitter_screen_name / support_email /
              author_bio (author-authored)
  - blog    : /about /contact → mailto, kept only if the email domain matches the
              site (or a web-search-found personal site)
  - fallback: web search (Glasser) "<name> contact" → personal site → same-domain mailto
  - social  : the creator's own site first (free): LinkedIn /in/ and X links on its
              /about page (or YouTube channel About), name-validated. LinkedIn still
              missing → the person behind the channel (Substack author, Apple Podcasts
              artist, a name in the title) is looked up in a LinkedIn people search
              through Glasser (~$0.01); an exact name match is required. X has no paid
              fallback: name search returned more wrong accounts than right ones
              (benchmarks/glasser-search.md). An X account that belongs to the
              publication rather than the person is tagged "x:publication" in `source`.

Email check: format + MX (dnspython, socket fallback) + role/denylist; no SMTP probe.
"""
from __future__ import annotations

import json
import re
import socket
from urllib.parse import unquote, urlparse

import feedparser
import httpx

from pitchfinder import glasser
from pitchfinder.discovery import BROWSER_UA
from pitchfinder.web_discovery import web_search

try:
    import dns.resolver
    _HAVE_DNS = True
except ImportError:
    _HAVE_DNS = False

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
MAILTO_RE = re.compile(r"mailto:([^\"'>?\s]+)", re.I)
TW_RE = re.compile(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})", re.I)
LK_RE = re.compile(r"linkedin\.com/(?:in|company)/([A-Za-z0-9\-_%.]+)", re.I)
PRELOADS_RE = re.compile(r'window\._preloads\s*=\s*JSON\.parse\((".*?")\)\s*</script>', re.S)
# Substack's current pages: <script id="preloads-json" type="application/json">{...}</script>
PRELOADS_JSON_RE = re.compile(r'<script[^>]*id="preloads-json"[^>]*>(.*?)</script>', re.S)

_JUNK = ("example.", "sentry.", "wixpress.", "schema.org", "w3.org", "godaddy",
         "domain.com", "email.com", "yourdomain", ".png", ".jpg", ".gif", ".svg",
         ".webp", "@2x", "yoursite", "company.com", "cloudflare", "substackcdn",
         "reachinbox")
_BAD_LOCAL = {"billing", "noreply", "no-reply", "donotreply", "do-not-reply",
              "abuse", "postmaster", "mailer-daemon", "root", "wordpress",
              "sentry", "notifications", "notification", "unsubscribe", "bounce"}
_ROLE = {"info", "hello", "contact", "team", "press", "hi", "podcast", "production",
         "support", "admin", "editor", "media", "hey", "newsletter", "inquiries",
         "partnerships", "podcasts", "show", "pr", "sponsors", "mail"}
_TW_SKIP = {"intent", "share", "home", "substack", "hashtag", "search", "i",
            "privacy", "tos", "settings", "compose", "messages", "explore", "login",
            "youtube", "wordpress", "ghost", "medium", "beehiiv", "buttondown", "github"}
SOCIAL_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(x\.com|twitter\.com|linkedin\.com)/([^\s\"'<>)\]\\]+)", re.I)
_SOCIAL_HOSTS = ("twitter.com", "x.com", "linkedin.com", "facebook.com", "instagram.com",
                 "youtube.com", "youtu.be", "tiktok.com", "apple.com", "spotify.com",
                 "substack.com", "podcasts.apple.com", "amazon.", "google.", "medium.com",
                 "github.com", "reddit.com", "t.co", "bit.ly", "patreon.com")

_mx_cache: dict[str, bool] = {}


def _contact_search(q: str, n: int = 5) -> list[dict]:
    """Glasser first, legacy Brave (only if BRAVE_API_KEY is set) second."""
    return web_search(q, n)


def _reg(host: str) -> str:
    parts = (host or "").lower().lstrip("www.").split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else (host or "")


def _same_org(email: str, *urls: str) -> bool:
    edom = _reg(email.split("@")[-1])
    if edom in ("substack.com", "gmail.com", "googlemail.com"):
        return False
    return any(u and _reg(urlparse(u).hostname or "") == edom for u in urls)


def _domain_ok(domain: str) -> bool:
    if domain in _mx_cache:
        return _mx_cache[domain]
    ok = False
    if _HAVE_DNS:
        try:
            ok = len(dns.resolver.resolve(domain, "MX", lifetime=5)) > 0
        except Exception:
            ok = False
    if not ok:
        try:
            socket.gethostbyname(domain)
            ok = True
        except Exception:
            ok = False
    _mx_cache[domain] = ok
    return ok


def _clean_emails(cands) -> list[str]:
    out = []
    for raw in cands:
        e = str(raw).lower().strip().strip(".")
        if e.count("@") != 1 or any(j in e for j in _JUNK) or len(e) > 70:
            continue
        if e.split("@")[0] in _BAD_LOCAL:
            continue
        out.append(e)
    return list(dict.fromkeys(out))


def _tw(text: str) -> list[str]:
    return list(dict.fromkeys(h for h in TW_RE.findall(text or "") if h.lower() not in _TW_SKIP))


def _lk(text: str) -> list[str]:
    return list(dict.fromkeys(h for h in LK_RE.findall(text or "")
                              if h.lower() not in ("sharing", "sharearticle", "company")))


def _fetch(url: str) -> str:
    try:
        r = httpx.get(url, headers={"User-Agent": BROWSER_UA}, follow_redirects=True, timeout=12)
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return ""


def parse_substack(html: str) -> dict:
    """Author socials from the trusted _preloads.pub object (not page body)."""
    try:
        if m := PRELOADS_JSON_RE.search(html or ""):
            data = json.loads(m.group(1))
        elif m := PRELOADS_RE.search(html or ""):
            data = json.loads(json.loads(m.group(1)))      # older pages: JSON.parse("<escaped>")
        else:
            return {}
        pub = (data or {}).get("pub") or {}
    except Exception:
        return {}
    bio = pub.get("author_bio") or ""
    emails = [e for e in (pub.get("support_email"), pub.get("email_from")) if e]
    emails += EMAIL_RE.findall(bio)
    tw = ([pub.get("twitter_screen_name")] if pub.get("twitter_screen_name") else []) + _tw(bio)
    return {
        "emails": _clean_emails(emails),
        "twitter": [h for h in dict.fromkeys(tw) if h and h.lower() not in _TW_SKIP],
        "linkedin": _lk(bio),
        "author": str(pub.get("author_name") or "").strip(),
    }


def _name_matches_host(name: str, host: str) -> bool:
    """A search-found 'personal site' is only trusted if its domain carries part of the
    creator name — guards against grabbing an unrelated site's email.

    Matches a shared word (lambert.dev ↔ "Nathan Lambert") or a name word of ≥4 letters
    inside a run-together domain label (natolambert.com, eugeneyan.com)."""
    reg = _reg(host)
    htoks = set(re.findall(r"[a-z]{3,}", reg))
    ntoks = set(re.findall(r"[a-z]{3,}", (name or "").lower()))
    if htoks & ntoks:
        return True
    label = re.sub(r"[^a-z0-9]", "", reg.split(".")[0])
    return any(len(t) >= 4 and t in label for t in ntoks)


def _personal_site(results: list[dict], name: str) -> str:
    for r in results:
        host = (urlparse(r.get("url", "")).hostname or "").lower()
        if host and not any(s in host for s in _SOCIAL_HOSTS) and _name_matches_host(name, host):
            return f"https://{host}"
    return ""


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _belongs(cand: str, name: str) -> bool:
    """Strict name check: the handle/slug and the creator name, run together, contain one
    another (≥4 chars). A generic name ("AI Music Unmuted") never matches @MusicStarAI."""
    hc, ncomp = _compact(cand), _compact(name)
    return len(hc) >= 4 and len(ncomp) >= 4 and (hc in ncomp or ncomp in hc)


def _pick_social(results: list[dict], name: str) -> tuple[str, str]:
    """从搜索结果里抽 LinkedIn /in/<slug> 与 X handle，名字校验后返回 (li_slug, tw_handle)。

    纯函数(不触网，可单测)。用严格的 _belongs：handle/slug 连写与 creator 名连写一方完整
    包含另一方(≥4 字符)。creator 名常是节目/机构名，对不上就丢 —— 宁缺勿编。
    """
    li, tw = "", ""
    for r in results:
        url = r.get("url", "") or ""
        if not li:
            m = re.search(r"linkedin\.com/in/([A-Za-z0-9\-_%.]+)", url, re.I)
            if m:
                slug = m.group(1).rstrip("/")
                if _belongs(slug, name):
                    li = slug
        if not tw:
            m = re.search(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})", url, re.I)
            if m:
                h = m.group(1)
                if h.lower() not in _TW_SKIP and _belongs(h, name):
                    tw = h
        if li and tw:
            break
    return li, tw


def _uniq(xs: list[str]) -> list[str]:
    seen: set[str] = set()
    return [x for x in xs if not (x.lower() in seen or seen.add(x.lower()))]


def social_links(text: str) -> tuple[list[str], list[str]]:
    """All LinkedIn /in/ slugs and X handles linked in a page (HTML, markdown or
    YouTube's URL-encoded JSON). Share/intent links and embedded posts
    (x.com/<someone>/status/...) are skipped."""
    li: list[str] = []
    tw: list[str] = []
    for host, path in SOCIAL_URL_RE.findall(unquote(text or "")):
        segs = [p for p in re.split(r"[?#&]", path)[0].split("/") if p]
        if not segs:
            continue
        if host.lower() == "linkedin.com":
            if segs[0].lower() == "in" and len(segs) > 1:
                li.append(segs[1])
        elif (re.fullmatch(r"[A-Za-z0-9_]{1,15}", segs[0]) and segs[0].lower() not in _TW_SKIP
              and not (len(segs) > 1 and segs[1].lower() in ("status", "statuses"))):
            tw.append(segs[0])
    return _uniq(li), _uniq(tw)


def _site_match(cands: list[str], name: str) -> str:
    """Pick the creator's own profile among links on their own page. A strict match
    (_belongs) wins; otherwise a name word of ≥4 letters inside the handle
    ("Nathan Lambert" → natolambert, "Machine Learning Street Talk" → MLStreetTalk).
    No match → nothing: an unmatched link may be a guest, a co-author or a cited post."""
    for c in cands:
        if _belongs(c, name):
            return c
    words = [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if len(w) >= 4]
    for c in cands:
        hc = _compact(c)
        if any(w in hc for w in words):
            return c
    return ""


def _site_pages(plat: str, base: str) -> list[str]:
    host = (urlparse(base).hostname or "").lower()
    if not host:
        return []
    if "youtube.com" in host:
        return [base + "/about"]
    if plat == "substack" or host.endswith("substack.com"):
        return [base + "/about"]
    if any(s in host for s in _SOCIAL_HOSTS):
        return []                       # Apple Podcasts, Spotify, Medium, ...: not the creator's page
    return [base + "/about", base]


def _site_socials(plat: str, base: str, name: str, fetch=None) -> tuple[str, str, str]:
    """LinkedIn / X from the creator's own site — author-written, no search spend.

    Plain HTTP first; Glasser's page fetch (firecrawl, ~$0.001) only when every plain
    fetch failed. Returns (li_slug, tw_handle, page_path)."""
    fetch = fetch or _fetch
    pages = _site_pages(plat, base)
    texts = [(p, fetch(p)) for p in pages]
    if pages and not any(t for _, t in texts) and glasser.available():
        page = glasser.fetch(pages[0])
        texts = [(pages[0], (page or {}).get("text", ""))]
    li = tw = path = ""
    for p, text in texts:
        if not text:
            continue
        lks, tws = social_links(text)
        got_li = "" if li else _site_match(lks, name)
        got_tw = "" if tw else _site_match(tws, name)
        if got_li or got_tw:
            li, tw = li or got_li, tw or got_tw
            path = path or (urlparse(p).path or "/")
        if li and tw:
            break
    return li, tw, path


# ---------- the person behind a channel + LinkedIn people search ----------

# Words that mark a channel name as a publication rather than a person.
_PUB_WORDS = {"ai", "the", "podcast", "show", "news", "newsletter", "weekly", "daily", "digest",
              "lab", "labs", "papers", "review", "journal", "magazine", "media", "radio", "tv",
              "talk", "talks", "street", "explained", "learning", "machine", "data", "tech",
              "insights", "report", "brief", "club", "hub", "io", "blog", "notes", "times",
              "sequence", "space", "latent", "import", "towards", "medium", "substack", "inc"}
# Default LinkedIn lookup: post search by the person's name, dominant exact-name author
# (linkedin_from_posts). Alternative: anyapi:/linkedin.search_profiles_thin ($0.032/call,
# fewer hits). apify's search-by-name bills $0.01 per profile returned (~$0.10/call).
LINKEDIN_PEOPLE_SEARCH = "scrapecreators:/v1/linkedin/search/posts"   # benchmarks/glasser-search.md §3d; or "anyapi:/linkedin.search_profiles_thin"
_WRITING_WORDS = ("newsletter", "podcast", "host", "writer", "author", "substack", "youtube",
                  "creator", "blogger", "editor", "columnist", "journalist")


def _norm_name(text: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z]+", t))


def looks_like_person(name: str) -> bool:
    """"Grigory Sapunov" yes; "Towards AI", "Import AI", "ArXivIQ" no."""
    words = re.findall(r"[^\W\d_]+(?:[-'][^\W\d_]+)?\.?", name or "")
    if not 2 <= len(words) <= 4:
        return False
    if any(w.lower().strip(".") in _PUB_WORDS for w in words):
        return False
    return all(w[0].isupper() for w in words)


def _itunes_artist(url: str) -> str:
    m = re.search(r"/id(\d+)", url or "")
    if not m or "apple.com" not in (url or ""):
        return ""
    try:
        r = httpx.get("https://itunes.apple.com/lookup", params={"id": m.group(1)}, timeout=12)
        res = r.json().get("results") or []
        return str(res[0].get("artistName") or "") if res else ""
    except Exception:
        return ""


def person_name(name: str, plat: str, base: str, substack_author: str = "") -> str:
    """The person behind a channel, from free sources only: a name in parentheses in the
    title, the Substack author, the Apple Podcasts artist, or the title itself when it is
    a person's name. "" when none of them names a person."""
    cands = re.findall(r"\(([^)]+)\)", name or "") + [substack_author]
    if plat == "podcast":
        cands.append(_itunes_artist(base))
    cands.append(re.sub(r"\s*\(.*?\)\s*", " ", name or "").strip())
    for c in cands:
        c = " ".join((c or "").split(",")[0].split())     # "Jane Doe, SomeMedia" → "Jane Doe"
        if looks_like_person(c):
            return c
    return ""


def pick_linkedin_person(rows: list[dict], person: str, publication: str = "") -> str:
    """Choose the profile slug for `person` among people-search hits. Both must hold:
    the name matches exactly (accents and case ignored), and the headline mentions the
    publication or writing / podcasting. Exactly one such profile → its slug; else ""."""
    want = _norm_name(person)
    # Words of the person's own name prove nothing ("Studio Jane Doe" for publication "Jane Doe").
    pub_words = [w for w in _norm_name(publication).split()
                 if len(w) >= 4 and w not in _PUB_WORDS and w not in want.split()]
    keys = pub_words + list(_WRITING_WORDS)
    hits = [r for r in rows if r.get("slug") and _norm_name(r.get("name", "")) == want
            and any(k in (r.get("headline") or "").lower() for k in keys)]
    return hits[0]["slug"] if len({r["slug"].lower() for r in hits}) == 1 else ""


def _people_rows(output) -> list[dict]:
    """Normalize Glasser LinkedIn people-search output to [{name, headline, slug}]."""
    items = output
    if isinstance(output, dict):
        items = (((output.get("output") or {}).get("data") or {}).get("items")
                 or output.get("items") or output.get("data") or [])
    rows = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        url = it.get("linkedinUrl") or it.get("url") or ""
        m = re.search(r"linkedin\.com/in/([^/?#]+)", url)
        slug = it.get("publicIdentifier") or it.get("handle") or (m.group(1) if m else "")
        rows.append({"name": it.get("name") or " ".join(filter(None, (it.get("firstName"), it.get("lastName")))),
                     "headline": it.get("position") or it.get("headline") or "", "slug": unquote(slug or "")})
    return rows


LINKEDIN_POSTS = "scrapecreators:/v1/linkedin/search/posts"   # $0.00188/call, fixed price
LINKEDIN_PROFILE = "anyapi:/linkedin.profile_thin"


def _profile_text(data: dict) -> str:
    """Headline-like text from a LinkedIn profile: about + current/past roles."""
    parts = [data.get("headline") or "", data.get("about") or ""]
    for e in (data.get("experience") or [])[:5]:
        if isinstance(e, dict):
            parts += [e.get("position") or "", e.get("company") or ""]
    return " ".join(p for p in parts if p)


def linkedin_from_posts(person: str, publication: str = "", max_profiles: int = 3) -> str:
    """LinkedIn slug for `person` from a LinkedIn post search on their name (ScrapeCreators,
    $0.00188). Creators post under their own name, so the profile behind most of the results
    is theirs: one exact-name author with >= 3 of the posts, and no other exact-name author
    with 2 or more, is accepted. Otherwise each exact-name author's profile is read
    (~$0.0006 each) and the strict headline check of pick_linkedin_person decides."""
    import logging
    log = logging.getLogger("pitchfinder.contacts")
    # Called directly, not through the gtm/social_research solution: the solution may
    # switch to a dearer provider when this one is slow (one call cost $0.09 that way).
    prov, ep = glasser.parse_spec(LINKEDIN_POSTS)
    try:
        out = glasser.run(prov, ep, {"query": person}, timeout=60, max_wait=120)["output"] or {}
    except Exception as exc:
        log.warning("LinkedIn post search failed for %s: %s", person, exc)
        return ""
    want, counts = _norm_name(person), {}
    for it in out.get("posts") or []:
        author = it.get("author") if isinstance(it.get("author"), dict) else {}
        m = re.search(r"linkedin\.com/in/([^/?#]+)", author.get("url") or "")
        if m and _norm_name(author.get("name") or "") == want:
            slug = unquote(m.group(1))
            counts[slug] = counts.get(slug, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    if ranked and ranked[0][1] >= 3 and not any(n >= 2 for _, n in ranked[1:]):
        return ranked[0][0]
    rows = []
    prov, ep = glasser.parse_spec(LINKEDIN_PROFILE)
    for slug, _ in ranked[:max_profiles]:
        try:
            data = ((glasser.run(prov, ep, {"url": f"https://www.linkedin.com/in/{slug}"},
                                 timeout=60, max_wait=120)["output"] or {}).get("output") or {}).get("data") or {}
        except Exception as exc:
            log.warning("LinkedIn profile read failed for %s: %s", slug, exc)
            continue
        rows.append({"name": data.get("name") or person, "headline": _profile_text(data),
                     "slug": data.get("publicIdentifier") or slug})
    return pick_linkedin_person(rows, person, publication)


def linkedin_people_search(person: str, publication: str = "", spec: str | None = None) -> str:
    """LinkedIn slug for a named person via Glasser's LinkedIn people search, or ""."""
    if not person or not glasser.available():
        return ""
    import os
    spec = spec or os.getenv("GLASSER_LINKEDIN_SEARCH") or LINKEDIN_PEOPLE_SEARCH
    if spec == LINKEDIN_POSTS:
        return linkedin_from_posts(person, publication)
    prov, ep = glasser.parse_spec(spec)
    first, _, last = person.partition(" ")
    inp = ({"firstName": first, "lastName": last, "maxItems": 10} if "by-name" in ep
           else {"query": person})
    try:
        out = glasser.run(prov, ep, inp, timeout=60, max_wait=180)["output"]
    except Exception as exc:
        import logging
        logging.getLogger("pitchfinder.contacts").warning("LinkedIn people search failed for %s: %s", person, exc)
        return ""
    return pick_linkedin_person(_people_rows(out), person, publication)


def _social_lookup(name: str) -> tuple[str, str]:
    """搜 creator 的 LinkedIn / X（Glasser 主、Brave legacy 辅），名字校验后返回 (li_slug, tw_handle)。"""
    results: list[dict] = []
    for q in (f"{name} linkedin", f"{name} twitter OR x.com"):
        results += _contact_search(q, 5)
    return _pick_social(results, name)


def enrich_creator(creator: dict, use_web_search: bool = True, with_email: bool = False,
                   linkedin_search: bool = True) -> dict:
    """Resolve a reachable contact for one creator.

    LinkedIn / X come from Substack's structured data and the creator's own site
    (both free). A paid LinkedIn people search (Glasser) runs only when LinkedIn is
    still missing, a person's name is known, and `linkedin_search` is True.
    Email is only looked for when `with_email` is True.

    Input keys: name, platform, url, feed_url. Returns:
    {email, email_status, is_general, twitter, linkedin, best_contact, contact_type, source}.
    """
    name = " ".join(str(creator.get("name", "")).split())
    plat = creator.get("platform", "")
    base = (creator.get("url") or "").rstrip("/")
    feed = creator.get("feed_url")
    emails: list[str] = []
    tw: list[str] = []
    lk: list[str] = []
    src: list[str] = []

    if with_email and plat == "podcast" and feed:
        try:
            f = feedparser.parse(feed).feed
            for key in ("itunes_owner", "publisher_detail", "author_detail"):
                v = f.get(key)
                if isinstance(v, dict) and v.get("email"):
                    emails.append(v["email"])
                    src.append("rss")
        except Exception:
            pass

    cache: dict[str, str] = {}

    def fetch(url: str) -> str:
        if url not in cache:
            cache[url] = _fetch(url)
        return cache[url]

    author = ""
    if plat == "substack" and base:
        info = parse_substack(fetch(base + "/about") or fetch(base))
        if info:
            author = info.get("author", "")
            if with_email:
                emails += info["emails"]
            tw += info["twitter"]
            lk += info["linkedin"]
            src.append("substack:_preloads")

    if with_email and plat == "blog" and base:
        for p in (base + "/about", base, base + "/contact"):
            html = fetch(p)
            if not html:
                continue
            for e in _clean_emails(MAILTO_RE.findall(html)):
                if _same_org(e, base) or e.split("@")[0] in _ROLE:
                    emails.append(e)
            if emails:
                src.append(p.replace(base, "") or "/")
                break

    if with_email and use_web_search and not _clean_emails(emails):
        site = _personal_site(_contact_search(f"{name} contact", 5), name)
        if site:
            html = _fetch(site + "/about") or _fetch(site) or _fetch(site + "/contact")
            if html:
                for e in _clean_emails(MAILTO_RE.findall(html)):
                    if _same_org(e, site):
                        emails.append(e)
                if emails:
                    src.append("web:" + (urlparse(site).hostname or ""))

    # 先读 creator 自己的网站 / YouTube About 上的 LinkedIn / X 链接（作者本人写的，免费）
    if base and (not lk or not tw):
        s_lk, s_tw, path = _site_socials(plat, base, name, fetch)
        if s_lk and not lk:
            lk.append(s_lk)
        if s_tw and not tw:
            tw.append(s_tw)
        if s_lk or s_tw:
            src.append("site:" + path)

    # LinkedIn 还缺：找到频道背后的人，再用 Glasser 的 LinkedIn 人员搜索（名字须完全一致）
    paid = use_web_search and linkedin_search and not lk
    person = person_name(name, plat, base, author) if (tw or paid) else ""
    if paid:
        slug = linkedin_people_search(person, name)
        if slug:
            lk.append(slug)
            src.append("linkedin-search")

    # X 账号属于刊物而不是个人时标出来（报告里仍可用，但联系的是刊物）
    if tw:
        if not person or not _site_match([tw[0]], person):
            src.append("x:publication")

    emails = _clean_emails(emails)
    scored = []
    for e in emails:
        mx = _domain_ok(e.split("@")[-1])
        role = e.split("@")[0] in _ROLE
        scored.append((0 if (mx and not role) else 1 if mx else 2, e, mx, role))
    scored.sort()
    best_e = scored[0] if scored else None
    tw = [h for h in dict.fromkeys(tw) if h]
    lk = list(dict.fromkeys(lk))
    twitter = f"https://x.com/{tw[0]}" if tw else ""
    linkedin = f"https://linkedin.com/in/{lk[0]}" if lk else ""

    # 优先级：LinkedIn > X(twitter) > Email(mx_ok) > Email?(no mx) > about
    if linkedin:
        best, btype = linkedin, "linkedin"
    elif twitter:
        best, btype = twitter, "twitter"
    elif best_e and best_e[2]:
        best, btype = best_e[1], "email"
    elif best_e:
        best, btype = best_e[1], "email?"
    elif base:
        best, btype = (base + "/about" if plat == "substack" else base), "about"
    else:
        best, btype = "", "none"

    return {
        "email": best_e[1] if best_e else "",
        "email_status": ("mx_ok" if best_e and best_e[2] else "no_mx" if best_e else "none"),
        "is_general": ("yes" if best_e and best_e[3] else ("no" if best_e else "")),
        "twitter": twitter, "linkedin": linkedin,
        "best_contact": best, "contact_type": btype,
        "source": ";".join(dict.fromkeys(src)),
    }
