"""Glasser client + the Glasser-backed search / contacts / deep-dive paths (all mocked, no network)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest

from pitchfinder import glasser
from pitchfinder.config import load_brand_config

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("GLASSER_API_KEY", "test-key")
    for k in ("GLASSER_SEARCH_PROVIDER", "GLASSER_SEARCH_ENDPOINT", "GLASSER_SEARCH_FALLBACK", "GLASSER_DISCOVERY_SUPPLEMENT",
              "GLASSER_FETCH_ENDPOINT", "GLASSER_BASE_URL", "BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY"):
        monkeypatch.delenv(k, raising=False)


def _run_body(output, status="COMPLETED", http_status=200, charge="0.001", error=None):
    return {"id": "run_1", "status": status, "output": output, "charge_usd": charge,
            "provider_response": {"http_status": http_status, "error": error}}


# ---------- run() ----------

def test_run_sends_auth_and_fresh_idempotency_key_and_tracks_spend():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json=_run_body({"ok": 1}, charge="0.0025"))

    before = glasser.spend()
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        r1 = glasser.run("serper", "/search", {"q": "x"}, client=c)
        glasser.run("serper", "/search", {"q": "x"}, client=c)
    assert r1["output"] == {"ok": 1}
    assert seen[0].headers["authorization"] == "Bearer test-key"
    keys = [r.headers["idempotency-key"] for r in seen]
    assert len(set(keys)) == 2 and all(uuid.UUID(k) for k in keys)
    assert json.loads(seen[0].content) == {"provider": "serper", "endpoint": "/search", "input": {"q": "x"}}
    from decimal import Decimal
    assert glasser.spend() - before == Decimal("0.005")


def test_run_polls_async_202(monkeypatch):
    monkeypatch.setattr(glasser, "POLL_INTERVAL", 0)
    calls = {"get": 0}

    def handler(req: httpx.Request):
        if req.method == "POST":
            return httpx.Response(202, json={"id": "run_9", "status": "RUNNING", "charge_usd": None})
        calls["get"] += 1
        assert req.url.path == "/v1/runs/run_9"
        if calls["get"] < 2:
            return httpx.Response(200, json={"id": "run_9", "status": "RUNNING"})
        return httpx.Response(200, json=_run_body({"done": True}))

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert glasser.run("tinyfish", "/fetch", {"urls": ["https://a.b"]}, client=c)["output"] == {"done": True}
    assert calls["get"] == 2


@pytest.mark.parametrize("resp", [
    httpx.Response(402, json={"error": {"code": "insufficient_balance", "message": "top up"}}),
    httpx.Response(200, json=_run_body(None, http_status=429, error={"msg": "rate"})),
    httpx.Response(200, json=_run_body(None, status="FAILED")),
])
def test_run_errors_raise(resp):
    with httpx.Client(transport=httpx.MockTransport(lambda req: resp)) as c:
        with pytest.raises(glasser.GlasserError):
            glasser.run("serper", "/search", {"q": "x"}, client=c)


def test_run_without_key_raises(monkeypatch):
    monkeypatch.delenv("GLASSER_API_KEY")
    with pytest.raises(glasser.GlasserError):
        glasser.run("serper", "/search", {"q": "x"})


# ---------- search() ----------

OUTPUTS = {
    "anyapi:/brave.search": {"output": {"data": {"items": [{"url": "https://u", "title": "T", "snippet": "S"}]}}},
    "anyapi:/google.search": {"output": {"data": {"results": [{"link": "https://u", "title": "T", "snippet": "S"}]}}},
    "brave:/web/search": {"web": {"results": [{"url": "https://u", "title": "T", "description": "S"}]}},
    "exa:/search": {"results": [{"url": "https://u", "title": "T"}]},
    "exa:/search?type=instant": {"results": [{"url": "https://u", "title": "T"}]},
    "tinyfish:/search": {"results": [{"url": "https://u", "title": "T", "snippet": "S"}]},
    "firecrawl:/v2/search": {"data": {"web": [{"url": "https://u", "title": "T", "description": "S"}]}},
    "serper:/search": {"organic": [{"link": "https://u", "title": "T", "snippet": "S"}]},
    "tavily:/search": {"results": [{"url": "https://u", "title": "T", "content": "S"}]},
}


@pytest.mark.parametrize("spec", sorted(OUTPUTS))
def test_search_normalizes_every_supported_endpoint(monkeypatch, spec):
    monkeypatch.setattr(glasser, "run", lambda p, e, i, **k: {"output": OUTPUTS[f"{p}:{e}"]})
    rows = glasser.search("q", 5, spec=spec)
    assert rows and rows[0]["url"] == "https://u" and rows[0]["title"] == "T"
    assert set(rows[0]) == {"title", "url", "snippet"}


def test_all_supported_endpoints_have_test_fixtures():
    assert set(glasser.search_endpoints()) == set(OUTPUTS)


def test_search_default_primary_then_fallback_on_empty(monkeypatch):
    called = []

    def fake_run(p, e, i, **k):
        called.append(f"{p}:{e}")
        if p == "anyapi":
            return {"output": {"output": {"data": {"items": []}}}}
        return {"output": OUTPUTS["serper:/search"]}

    monkeypatch.setattr(glasser, "run", fake_run)
    assert glasser.search("q")[0]["url"] == "https://u"
    assert called == ["anyapi:/brave.search", "serper:/search"]


def test_search_fallback_after_error_and_disabled_fallback(monkeypatch):
    def boom(p, e, i, **k):
        if p == "anyapi":
            raise glasser.GlasserError("down")
        return {"output": OUTPUTS["serper:/search"]}

    monkeypatch.setattr(glasser, "run", boom)
    assert glasser.search("q")                       # fell back to serper
    monkeypatch.setenv("GLASSER_SEARCH_FALLBACK", "")
    assert glasser.search("q") == []                  # fallback disabled, error swallowed


def test_search_env_override_and_explicit_spec_never_falls_back(monkeypatch):
    called = []
    monkeypatch.setattr(glasser, "run", lambda p, e, i, **k: called.append(f"{p}:{e}") or {"output": {}})
    monkeypatch.setenv("GLASSER_SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("GLASSER_SEARCH_ENDPOINT", "/search")
    glasser.search("q")
    assert called[0] == "serper:/search"
    called.clear()
    glasser.search("q", spec="tavily:/search")
    assert called == ["tavily:/search"]


def test_search_without_key_makes_no_call(monkeypatch):
    monkeypatch.delenv("GLASSER_API_KEY")
    monkeypatch.setattr(glasser, "run", lambda *a, **k: pytest.fail("should not call"))
    assert glasser.search("q") == []
    assert glasser.fetch("https://x.y") is None


def test_parse_spec():
    assert glasser.parse_spec("exa:/search?type=instant") == ("exa", "/search?type=instant")
    with pytest.raises(ValueError):
        glasser.parse_spec("exa/search")


# ---------- fetch() ----------

def test_fetch_firecrawl_truncates(monkeypatch):
    seen = {}

    def fake_run(p, e, i, **k):
        seen.update(p=p, e=e, i=i)
        return {"output": {"data": {"markdown": "x" * 50, "metadata": {"title": "About"}}}}

    monkeypatch.setattr(glasser, "run", fake_run)
    page = glasser.fetch("https://a.b/about", max_chars=10)
    assert page == {"url": "https://a.b/about", "title": "About", "text": "x" * 10}
    assert seen["i"]["storeInCache"] is False and seen["i"]["formats"] == ["markdown"]


def test_fetch_empty_or_error_is_none(monkeypatch):
    monkeypatch.setattr(glasser, "run", lambda *a, **k: {"output": {"data": {"markdown": "  "}}})
    assert glasser.fetch("https://a.b") is None
    monkeypatch.setattr(glasser, "run", lambda *a, **k: (_ for _ in ()).throw(glasser.GlasserError("x")))
    assert glasser.fetch("https://a.b") is None


# ---------- web discovery providers ----------

def test_resolve_providers_defaults_and_retired(monkeypatch):
    from pitchfinder.web_discovery import resolve_providers

    assert resolve_providers(None) == ["glasser", "glasser-supplement"]
    assert resolve_providers(["querit", "brave"]) == ["glasser", "glasser-supplement"]   # no Brave key → defaults
    assert resolve_providers(["glasser", "glasser-exa"]) == ["glasser", "glasser-exa"]
    monkeypatch.setenv("BRAVE_API_KEY", "b")
    assert resolve_providers(["querit", "brave"]) == ["brave"]
    monkeypatch.delenv("GLASSER_API_KEY")
    monkeypatch.delenv("BRAVE_API_KEY")
    assert resolve_providers(None) == []


def test_web_search_prefers_glasser_then_legacy_brave(monkeypatch):
    from pitchfinder import web_discovery as wd

    monkeypatch.setattr(wd.glasser, "search", lambda q, n: [])
    monkeypatch.setattr(wd, "_brave_search", lambda q, n: [{"url": "https://brave"}])
    assert wd.web_search("q") == []                     # no Brave key → no legacy call
    monkeypatch.setenv("BRAVE_API_KEY", "b")
    monkeypatch.setattr(wd, "_brave_last", [0.0])
    assert wd.web_search("q") == [{"url": "https://brave"}]


# ---------- contacts ----------

def test_personal_site_matches_run_together_domains():
    from pitchfinder.contacts import _name_matches_host, _personal_site

    assert _name_matches_host("Eugene Yan", "eugeneyan.com")
    assert _name_matches_host("Nathan Lambert", "www.natolambert.com")
    assert not _name_matches_host("Nathan Lambert", "zoominfo.com")
    assert not _name_matches_host("Al Li", "allison.com")      # name words < 4 letters don't substring-match
    rows = [{"url": "https://www.linkedin.com/in/x"}, {"url": "https://eugeneyan.com/about"}]
    assert _personal_site(rows, "Eugene Yan") == "https://eugeneyan.com"


def test_enrich_creator_default_is_linkedin_and_x_only(monkeypatch):
    from pitchfinder import contacts

    fetched, searched = [], []
    monkeypatch.setattr(contacts, "web_search", lambda q, n=5: pytest.fail("no web search for socials"))
    monkeypatch.setattr(contacts, "_fetch", lambda url: fetched.append(url) or "")
    monkeypatch.setattr(contacts, "linkedin_people_search",
                        lambda person, pub="": searched.append(person) or "eugeneyan")
    monkeypatch.setattr(contacts.glasser, "available", lambda: False)
    out = contacts.enrich_creator({"name": "Eugene Yan", "platform": "blog", "url": "https://eugeneyan.com"})
    # site has no links → LinkedIn people search for the person; no /contact page (email-only)
    assert fetched == ["https://eugeneyan.com/about", "https://eugeneyan.com"]
    assert searched == ["Eugene Yan"]
    assert out["linkedin"] == "https://linkedin.com/in/eugeneyan" and out["twitter"] == ""
    assert out["contact_type"] == "linkedin" and out["email"] == ""
    assert "linkedin-search" in out["source"]


def test_enrich_creator_with_email_runs_contact_search(monkeypatch):
    from pitchfinder import contacts

    queries = []
    monkeypatch.setattr(contacts, "web_search", lambda q, n=5: queries.append(q) or [])
    monkeypatch.setattr(contacts, "_fetch", lambda url: "")
    contacts.enrich_creator({"name": "Eugene Yan", "platform": "blog", "url": "https://eugeneyan.com"},
                            with_email=True)
    assert "Eugene Yan contact" in queries


# ---------- LinkedIn / X from the creator's own site ----------

ABOUT_HTML = """<html><body>
<a href="https://twitter.com/natolambert">X</a>
<a href="https://www.linkedin.com/in/natolambert/">LinkedIn</a>
<a href="https://x.com/interconnectsai">pub</a>
<a href="https://www.linkedin.com/company/interconnects-ai">company</a>
<a href="https://x.com/srush_nlp/status/1822758544191479838">embedded post</a>
<a href="https://twitter.com/intent/tweet?text=hi">share</a>
<a href="https://www.linkedin.com/in/someguest">guest</a>
</body></html>"""


def test_social_links_skips_share_company_and_embedded_posts():
    from pitchfinder.contacts import social_links

    li, tw = social_links(ABOUT_HTML)
    assert li == ["natolambert", "someguest"]
    assert tw == ["natolambert", "interconnectsai"]


def test_social_links_reads_youtube_encoded_redirects():
    from pitchfinder.contacts import social_links

    yt = '"url":"https://www.youtube.com/redirect?q=https%3A%2F%2Ftwitter.com%2FMLStreetTalk&v=1"'
    assert social_links(yt) == ([], ["MLStreetTalk"])


def test_site_match_needs_the_name():
    from pitchfinder.contacts import _site_match

    assert _site_match(["someguest", "natolambert"], "Nathan Lambert") == "natolambert"
    assert _site_match(["natolambert", "interconnectsai"], "Interconnects") == "interconnectsai"
    assert _site_match(["MLStreetTalk"], "Machine Learning Street Talk") == "MLStreetTalk"
    assert _site_match(["someguest"], "Nathan Lambert") == ""          # unmatched link is never taken


def test_enrich_creator_prefers_site_links_and_skips_search(monkeypatch):
    from pitchfinder import contacts

    monkeypatch.setattr(contacts, "web_search", lambda q, n=5: pytest.fail("no paid search when the site has both"))
    monkeypatch.setattr(contacts, "_fetch", lambda url: ABOUT_HTML if url.endswith("/about") else "")
    out = contacts.enrich_creator({"name": "Nathan Lambert", "platform": "blog",
                                   "url": "https://www.interconnects.ai"})
    assert out["linkedin"] == "https://linkedin.com/in/natolambert"
    assert out["twitter"] == "https://x.com/natolambert"
    assert out["source"] == "site:/about"


def test_enrich_creator_people_search_only_when_linkedin_missing(monkeypatch):
    from pitchfinder import contacts

    monkeypatch.setattr(contacts, "_fetch", lambda url: '<a href="https://x.com/eugeneyan">x</a>')
    monkeypatch.setattr(contacts, "linkedin_people_search", lambda person, pub="": "eugeneyan")
    out = contacts.enrich_creator({"name": "Eugene Yan", "platform": "blog", "url": "https://eugeneyan.com"})
    assert out["twitter"] == "https://x.com/eugeneyan" and out["linkedin"] == "https://linkedin.com/in/eugeneyan"
    assert out["source"] == "site:/about;linkedin-search"                 # personal X: no publication tag

    monkeypatch.setattr(contacts, "linkedin_people_search", lambda *a: pytest.fail("LinkedIn already found"))
    monkeypatch.setattr(contacts, "_fetch", lambda url: ABOUT_HTML if url.endswith("/about") else "")
    contacts.enrich_creator({"name": "Nathan Lambert", "platform": "blog", "url": "https://www.interconnects.ai"})


def test_enrich_creator_paid_linkedin_can_be_switched_off(monkeypatch):
    from pitchfinder import contacts

    monkeypatch.setattr(contacts, "_fetch", lambda url: "")
    monkeypatch.setattr(contacts, "linkedin_people_search", lambda *a: pytest.fail("paid search is off"))
    out = contacts.enrich_creator({"name": "Eugene Yan", "platform": "blog", "url": "https://eugeneyan.com"},
                                  linkedin_search=False)
    assert out["linkedin"] == ""


def test_linkedin_from_posts_dominant_author_then_headline_check(monkeypatch):
    from pitchfinder import contacts, glasser

    def post(name, slug):
        return {"author": {"name": name, "url": f"https://www.linkedin.com/in/{slug}?trk=x"}}
    reads, posts = [], []

    def fake_run(prov, ep, inp, **kw):
        if ep == "/v1/linkedin/search/posts":
            return {"output": {"posts": posts}}
        reads.append(inp["url"].rsplit("/", 1)[-1])
        about = "Writer on ML systems" if reads[-1] == "eugeneyan" else "Sales lead"
        return {"output": {"output": {"data": {"name": "Eugene Yan", "publicIdentifier": reads[-1], "about": about}}}}
    monkeypatch.setattr(glasser, "run", fake_run)
    monkeypatch.setattr(glasser, "available", lambda: True)

    # 1) one exact-name author behind most posts: accepted without a profile read
    posts[:] = [post("Eugene Yan", "eugeneyan")] * 3 + [post("Eugene Yang", "eyang"), post("Eugene Yan", "eyan2")]
    assert contacts.linkedin_people_search("Eugene Yan", "x", spec=contacts.LINKEDIN_POSTS) == "eugeneyan"
    assert reads == []

    # 2) no dominant author: read each exact-name profile, keep the one whose text mentions writing
    posts[:] = [post("Eugene Yan", "eugeneyan"), post("Eugene Yan", "eyan2"), post("Eugene Yang", "eyang")]
    assert contacts.linkedin_people_search("Eugene Yan", "x", spec=contacts.LINKEDIN_POSTS) == "eugeneyan"
    assert sorted(reads) == ["eugeneyan", "eyan2"]


def test_person_name_drops_company_suffix_and_own_name_is_no_proof():
    from pitchfinder import contacts

    assert contacts.person_name("Talking Tokens", "podcast", "", substack_author="Jane Doe, SomeMedia") == "Jane Doe"
    rows = [{"name": "Jane Doe", "headline": "Studio Jane Doe", "slug": "jd-studio"}]
    assert contacts.pick_linkedin_person(rows, "Jane Doe", "Jane Doe") == ""


def test_enrich_creator_tags_publication_x(monkeypatch):
    from pitchfinder import contacts

    monkeypatch.setattr(contacts, "_fetch", lambda url: '<a href="https://x.com/towards_AI">x</a>')
    monkeypatch.setattr(contacts, "linkedin_people_search", lambda person, pub="": "")
    out = contacts.enrich_creator({"name": "Towards AI", "platform": "blog", "url": "https://pub.towardsai.net"})
    assert out["twitter"] == "https://x.com/towards_AI" and "x:publication" in out["source"]


def test_person_name_and_looks_like_person(monkeypatch):
    from pitchfinder import contacts

    assert contacts.looks_like_person("Grigory Sapunov") and contacts.looks_like_person("Cameron R. Wolfe")
    for pub in ("Towards AI - Medium", "Import AI", "ArXivIQ", "Machine Learning Street Talk", "Best AI papers explained"):
        assert not contacts.looks_like_person(pub), pub
    assert contacts.person_name("TheSequence (Jesús Rodriguez)", "substack", "") == "Jesús Rodriguez"
    assert contacts.person_name("ArXivIQ", "substack", "", substack_author="Grigory Sapunov") == "Grigory Sapunov"
    monkeypatch.setattr(contacts, "_itunes_artist", lambda url: "Yun Wu")
    assert contacts.person_name("Learning GenAI via SOTA Papers", "podcast", "https://podcasts.apple.com/x/id1") == "Yun Wu"
    assert contacts.person_name("Towards AI", "blog", "https://pub.towardsai.net") == ""


def test_pick_linkedin_person_needs_exact_and_unambiguous_name():
    from pitchfinder.contacts import _people_rows, pick_linkedin_person

    apify = [{"name": "Grigory Sapunov", "position": "CTO | Author of Deep Learning with JAX",
              "publicIdentifier": "grigorysapunov"}]
    assert pick_linkedin_person(_people_rows(apify), "Grigory Sapunov", "ArXivIQ") == "grigorysapunov"
    no_writing = [{"name": "Grigory Sapunov", "position": "CTO at Intento", "publicIdentifier": "x"}]
    assert pick_linkedin_person(_people_rows(no_writing), "Grigory Sapunov", "ArXivIQ") == ""   # headline must fit
    anyapi = {"output": {"data": {"items": [{"name": "Jesus Rodriguez", "headline": "CEO", "handle": "a"},
                                            {"name": "Jesús Rodríguez", "headline": "Author of TheSequence newsletter",
                                             "url": "https://www.linkedin.com/in/jesusmrv"}]}}}
    rows = _people_rows(anyapi)
    assert pick_linkedin_person(rows, "Jesús Rodriguez", "TheSequence") == "jesusmrv"   # headline breaks the tie
    two = [{"name": "Yun Wu", "position": "Engineer", "publicIdentifier": "a"},
           {"name": "Yun Wu", "position": "Designer", "publicIdentifier": "b"}]
    assert pick_linkedin_person(_people_rows(two), "Yun Wu", "Learning GenAI") == ""     # ambiguous → nothing
    assert pick_linkedin_person(_people_rows([{"name": "Yun Wuu", "publicIdentifier": "c"}]), "Yun Wu") == ""


def test_site_socials_uses_glasser_fetch_only_when_plain_http_fails(monkeypatch):
    from pitchfinder import contacts

    calls = []
    monkeypatch.setattr(contacts.glasser, "available", lambda: True)
    monkeypatch.setattr(contacts.glasser, "fetch",
                        lambda url, **k: calls.append(url) or {"text": "[X](https://x.com/eugeneyan)"})
    assert contacts._site_socials("blog", "https://eugeneyan.com", "Eugene Yan", lambda u: "") == \
        ("", "eugeneyan", "/about")
    assert calls == ["https://eugeneyan.com/about"]
    calls.clear()
    contacts._site_socials("blog", "https://eugeneyan.com", "Eugene Yan", lambda u: "<html></html>")
    assert calls == []                                                   # page loaded: no paid fetch
    assert contacts._site_pages("podcast", "https://podcasts.apple.com/us/podcast/x/id1") == []


# ---------- config migration ----------

def test_old_apodex_querit_config_keys_migrate(tmp_path):
    p = tmp_path / "old.yaml"
    p.write_text(
        "brand: old\n"
        "discovery: {providers: [querit, brave], apodex_fallback_min: 40, apodex_model: apodex-1-0-deepresearch-mini}\n"
        "deepdive: {tier: A, top_n: 3, model: apodex-1-0-deepresearch}\n"
    )
    cfg = load_brand_config(p)
    assert cfg.discovery.providers == ["brave"]
    assert cfg.discovery.fallback_min == 40 and cfg.discovery.fallback_model == ""
    assert cfg.deepdive.model == "" and cfg.deepdive.top_n == 3
    assert cfg.contacts.email is False


def test_example_brand_configs_use_glasser():
    for f in (REPO / "examples" / "brands").glob("*.yaml"):
        cfg = load_brand_config(f)
        assert cfg.discovery.providers == ["glasser", "glasser-supplement"], f.name
        assert not cfg.deepdive.model.startswith("apodex")


# ---------- deep-dive (search → fetch → synthesize) ----------

EVIDENCE = {
    "results": [{"url": "https://x.com/eugeneyan", "title": "Eugene Yan (@eugeneyan) / X", "snippet": "", "query": "q"},
                {"url": "https://www.linkedin.com/in/eugeneyan", "title": "Eugene Yan - LinkedIn", "snippet": "", "query": "q"}],
    "pages": [{"url": "https://eugeneyan.com/about", "title": "About",
               "text": "I write about RecSys and LLM evals. Evals are the moat for AI products."}],
}


def test_deep_dive_grounds_quotes_and_contacts(monkeypatch):
    from pitchfinder import research

    monkeypatch.setattr(research, "gather_evidence", lambda n, u: EVIDENCE)
    captured = {}

    def fake_llm(model, prompt, max_tokens=0):
        captured["prompt"] = prompt
        return {
            "verified_active": True,
            "recent_themes": ["LLM evals"],
            "sharp_quotes": [
                {"quote": "Evals are the moat for AI products.", "source": "https://eugeneyan.com/about", "date": "2026-10"},
                {"quote": "A made-up line.", "source": "https://eugeneyan.com/about", "date": "2026-10"},
                {"quote": "Evals are the moat for AI products.", "source": "https://elsewhere.com", "date": ""},
            ],
            "current_stance": "s", "pitch_hook": "h",
            "contact": {"email": "eugene@invented.com", "twitter": "@eugeneyan",
                        "linkedin": "https://www.linkedin.com/in/eugeneyan", "contact_form": "https://made.up/form"},
        }

    monkeypatch.setattr(research, "_call_json", fake_llm)
    out = research.deep_dive_creator("Eugene Yan", "https://eugeneyan.com", "launch", model="apodex-1-0-deepresearch")
    assert out["_method"] == research.METHOD_GLASSER
    assert out["_source_model"] == research.deep_research_model()          # apodex id retired
    assert [q["quote"] for q in out["sharp_quotes"]] == ["Evals are the moat for AI products."]
    assert out["contact"]["twitter"] == "@eugeneyan"
    assert out["contact"]["linkedin"].endswith("/in/eugeneyan")
    assert out["contact"]["email"] == "" and out["contact"]["contact_form"] == ""
    assert "https://eugeneyan.com/about" in captured["prompt"] and "use ONLY the EVIDENCE" in captured["prompt"]
    assert out["_evidence_urls"] == ["https://eugeneyan.com/about"]


def test_deep_dive_without_evidence_is_labelled_llm_only(monkeypatch):
    from pitchfinder import research

    monkeypatch.setattr(research, "gather_evidence", lambda n, u: {"results": [], "pages": []})
    monkeypatch.setattr(research, "_call_json", lambda *a, **k: {"recent_themes": ["x"]})
    out = research.deep_dive_creator("Someone", "", "launch")
    assert out["_method"] == research.METHOD_LLM_ONLY


def test_deep_dive_llm_failure_returns_empty_payload(monkeypatch):
    from pitchfinder import research

    monkeypatch.setattr(research, "gather_evidence", lambda n, u: EVIDENCE)
    monkeypatch.setattr(research, "_call_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    out = research.deep_dive_creator("Eugene Yan", "", "launch")
    assert out["error"] and out["recent_themes"] == [] and out["_method"] == research.METHOD_GLASSER


def test_gather_evidence_skips_brokers_and_social(monkeypatch):
    from pitchfinder import research

    queries = []

    def fake_search(q, n=10, spec=None):
        queries.append(q)
        return [{"url": "https://www.zoominfo.com/p/x", "title": "", "snippet": ""},
                {"url": "https://www.linkedin.com/in/x", "title": "", "snippet": ""},
                {"url": "https://www.interconnects.ai/", "title": "", "snippet": ""},
                {"url": "https://interconnects.ai/p/post", "title": "", "snippet": ""}]

    fetched = []
    monkeypatch.setattr(research.glasser, "search", fake_search)
    monkeypatch.setattr(research.glasser, "fetch", lambda u, max_chars=0: fetched.append(u) or {"url": u, "title": "", "text": "t"})
    ev = research.gather_evidence("Nathan Lambert", "https://www.interconnects.ai")
    assert not any("contact" in q for q in queries)                     # email path off
    assert any("linkedin" in q for q in queries) and any("x.com" in q for q in queries)
    assert fetched[0] == "https://www.interconnects.ai"
    assert not any("zoominfo" in u or "linkedin" in u for u in fetched)
    assert len(ev["results"]) == 4
    assert fetched.count("https://www.interconnects.ai") == 1 and "https://www.interconnects.ai/" not in fetched


def test_report_label_for_glasser_deep_dive():
    from pitchfinder.pipeline import _render_html

    creators = [{"creator_id": 1, "name": "C", "platform": "blog", "url": "https://c.dev", "tier": "A",
                 "top_score": 90, "influence_score": 60, "top_items": [], "angles": [],
                 "contact_email": "", "twitter": "", "linkedin": "",
                 "deep_dive": {"_method": "glasser_search+llm", "_source_model": "anthropic/claude-sonnet-4.6",
                               "recent_themes": ["t"], "sharp_quotes": [], "contact": {}}}]
    html = _render_html("desc", creators, 1, None)
    assert "Verified context (Glasser web search + LLM)" in html
    assert "Apodex" not in html and "Querit" not in html


# ---------- fallback discovery (Glasser semantic search + LLM extraction) ----------

def test_discover_relevant_creators_keeps_only_grounded_urls(monkeypatch):
    from pitchfinder import discovery
    import pitchfinder.llm as llm

    monkeypatch.setattr(glasser, "search", lambda q, n=10, spec=None: [
        {"url": "https://agentmemory.substack.com/p/1", "title": "Agent Memory", "snippet": ""}])
    monkeypatch.setattr(llm, "_call_json", lambda *a, **k: [
        {"name": "Agent Memory", "platform": "substack", "url": "https://agentmemory.substack.com", "influence_score": 60},
        {"name": "Invented", "platform": "blog", "url": "https://not-in-results.dev"},
    ])
    out = discovery.discover_relevant_creators("memory for agents", [], themes=["agent memory"])
    assert [c["name"] for c in out] == ["Agent Memory"]


def test_parse_substack_reads_current_preloads_json_script():
    from pitchfinder.contacts import parse_substack

    html = ('<script id="preloads-json" type="application/json">'
            '{"pub": {"author_bio": "Writer.", "twitter_screen_name": "jackclarkSF"}}</script>')
    assert parse_substack(html)["twitter"] == ["jackclarkSF"]


# ---------- LLM provider / per-stage models ----------

_LLM_ENVS = ("LLM_API_KEY", "LLM_BASE_URL", "TOKEN360_API_KEY", "TOKEN360_BASE_URL", "OPENROUTER_API_KEY",
             "PITCHFINDER_RELEVANCE_MODEL", "PITCHFINDER_CLASSIFY_MODEL", "PITCHFINDER_PITCH_MODEL",
             "PITCHFINDER_DEEPDIVE_MODEL", "PITCHFINDER_DISCOVERY_MODEL")


def _clear_llm_env(monkeypatch):
    for k in _LLM_ENVS:
        monkeypatch.delenv(k, raising=False)


def test_llm_provider_order_and_base_url(monkeypatch):
    from pitchfinder import llm

    _clear_llm_env(monkeypatch)
    assert llm.provider() == "" and not llm.available()
    with pytest.raises(RuntimeError, match="TOKEN360_API_KEY"):
        llm.require()
    monkeypatch.setenv("OPENROUTER_API_KEY", "or")
    assert llm.provider() == "openrouter"
    monkeypatch.setenv("TOKEN360_API_KEY", "t3")
    assert llm.provider() == "token360"                      # Token360 wins over OpenRouter
    client = llm._client_for_model("x")
    assert str(client.base_url).rstrip("/") == "https://api.token360.ai/v1"
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_BASE_URL", "https://gw.example/v1")
    assert llm.provider() == "custom"
    assert str(llm._client_for_model("x").base_url).rstrip("/") == "https://gw.example/v1"


def test_model_for_stage_defaults_overrides_and_foreign_ids(monkeypatch):
    from pitchfinder import llm

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("TOKEN360_API_KEY", "t3")
    for stage in llm.STAGE_ENV:
        m = llm.model_for(stage)
        assert m == llm.DEFAULT_MODELS["token360"][stage] and "/" not in m
        assert "sonnet" not in m and "opus" not in m          # no expensive model by default
    monkeypatch.setenv("PITCHFINDER_PITCH_MODEL", "glm-5.3-flash")
    assert llm.model_for("pitch") == "glm-5.3-flash"
    assert llm.model_for("pitch", "minimax-m3") == "minimax-m3"            # explicit beats env
    # an OpenRouter-style id or a retired apodex id in an old config falls back to the default
    assert llm.model_for("classify", "anthropic/claude-sonnet-4.6") == llm.DEFAULT_MODELS["token360"]["classify"]
    assert llm.model_for("deepdive", "apodex-1-0-deepresearch") == llm.DEFAULT_MODELS["token360"]["deepdive"]
    monkeypatch.delenv("TOKEN360_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or")
    assert llm.model_for("classify", "anthropic/claude-sonnet-4.6") == "anthropic/claude-sonnet-4.6"


def test_call_once_turns_thinking_off_and_falls_back(monkeypatch):
    from types import SimpleNamespace as NS
    from pitchfinder import llm

    calls = []

    class FakeCompletions:
        def create(self, **kw):
            r = (kw.get("extra_body") or {}).get("reasoning")
            calls.append((r, kw["max_tokens"]))
            if r == {"enabled": False}:
                raise RuntimeError("Error code: 400 - Model does not support disabling thinking.")
            return NS(choices=[NS(message=NS(content='<think>hmm</think>{"score": 7}'))],
                      usage=NS(prompt_tokens=10, completion_tokens=5))

    fake = NS(chat=NS(completions=FakeCompletions()))
    monkeypatch.setattr(llm, "_client_for_model", lambda m: fake)
    monkeypatch.setattr(llm, "_reasoning", {})
    assert llm._call_once("glm-x", "p", 256) == '{"score": 7}'                 # <think> stripped
    assert calls == [({"enabled": False}, 256), ({"effort": "low"}, 256 + llm.REASONING_HEADROOM)]
    calls.clear()
    llm._call_once("glm-x", "p", 256)
    assert calls == [({"effort": "low"}, 256 + llm.REASONING_HEADROOM)]        # remembered per model


def test_llm_cost_estimate_from_usage(monkeypatch):
    from pitchfinder import llm

    monkeypatch.setattr(llm, "usage", lambda: {"glm-5.3-flash": {"calls": 1, "input_tokens": 1_000_000, "output_tokens": 1_000_000}})
    assert abs(llm.cost_estimate() - 0.65) < 1e-9
    monkeypatch.setattr(llm, "usage", lambda: {"some-unpriced-model": {"calls": 1, "input_tokens": 1, "output_tokens": 1}})
    assert llm.cost_estimate() is None


def test_solution_waits_on_202_with_the_same_idempotency_key(monkeypatch):
    import httpx
    from pitchfinder import glasser

    monkeypatch.setenv("GLASSER_API_KEY", "test")
    monkeypatch.setattr(glasser, "POLL_INTERVAL", 0)
    keys, answers = [], [httpx.Response(202, json={"status": "RUNNING"}),
                         httpx.Response(200, json={"output": {"items": []}, "charge_usd": "0.002"})]

    def fake_post(url, json, timeout, headers):
        keys.append(headers["idempotency-key"])
        return answers.pop(0)
    monkeypatch.setattr(httpx, "post", fake_post)
    out = glasser.solution("gtm/social_research", {"platform": "linkedin"})
    assert out["output"] == {"items": []} and len(keys) == 2 and keys[0] == keys[1]
