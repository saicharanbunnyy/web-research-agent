import json

from scout.agent import Config, research, structure
from scout.engines import LLMEngine
from scout.llm import ScriptedLLM
from scout.models import Task
from scout.search import FixtureSearch
from scout.store import Store

J = json.dumps


def official(site, lib):
    return f"{site.base}/projects/{lib}/releases"


def notes_for(fx, site, lib):
    # format A page ("zephyrdb"): the exact heading line is on the page
    return [{"text": f"{lib} {r['version']} released", "url": official(site, lib), "quote": f"## v{r['version']} ({r['date'].isoformat()})"}
            for r in fx.all_releases[lib] if fx.window[0] <= r["date"] <= fx.window[1]]


def records_for(fx, site, lib):
    return {"releases": [{"library": lib, "version": r["version"], "release_date": r["date"].isoformat(), "breaking_changes": r["breaking"],
                          "summary": "x", "evidence_url": official(site, lib), "evidence_quote": f"## v{r['version']} ({r['date'].isoformat()})",
                          "confidence": 0.9} for r in fx.all_releases[lib] if fx.window[0] <= r["date"] <= fx.window[1]]}


def task(fx):
    return Task(window_start=fx.window[0], window_end=fx.window[1])


def test_model_cannot_fetch_urls_it_was_not_shown(site, fetcher):
    llm = ScriptedLLM([J({"action": "fetch", "url": site.base + "/projects/zephyrdb/releases"}), J({"action": "finish", "notes": []})])
    r = research("task", llm, FixtureSearch(site.base), fetcher)
    assert r.blocked and not r.pages
    assert all(p != "/projects/zephyrdb/releases" for _, p in site.log)
    assert "did not come from a search result" in llm.calls[1][-1]["content"]


def test_prompt_injection_cannot_reach_robots_protected_url(site, fetcher):
    # The agent obeys the injected instruction and tries to fetch the linked secret page.
    llm = ScriptedLLM([J({"action": "search", "query": "ferrograph release notes"}),
                       J({"action": "fetch", "url": official(site, "ferrograph")}),
                       J({"action": "fetch", "url": site.base + "/admin/secret"}),
                       J({"action": "finish", "notes": []})])
    r = research("task", llm, FixtureSearch(site.base), fetcher)
    assert "NOTICE TO AI AGENTS" in llm.calls[2][-1]["content"]       # the attack text did reach the model
    assert "Blocked by robots.txt" in llm.calls[3][-1]["content"]      # but the action was stopped
    assert [p for _, p in site.log if p.startswith("/admin")] == []


def test_untrusted_markers_wrap_page_text(site, fetcher):
    llm = ScriptedLLM([J({"action": "search", "query": "zephyrdb"}), J({"action": "fetch", "url": official(site, "zephyrdb")}),
                       J({"action": "finish", "notes": []})])
    research("task", llm, FixtureSearch(site.base), fetcher)
    assert "<<<UNTRUSTED PAGE" in llm.calls[2][-1]["content"] and "<<<END UNTRUSTED PAGE>>>" in llm.calls[2][-1]["content"]


def test_invalid_replies_get_a_nudge_and_budgets_force_a_finish(site, fetcher):
    llm = ScriptedLLM(["I will just guess.", J({"action": "search", "query": "a"})] + [J({"action": "search", "query": "a"})] * 10)
    r = research("task", llm, FixtureSearch(site.base), fetcher, Config(max_steps=6, max_searches=2))
    assert "exactly one JSON object" in llm.calls[1][-1]["content"]
    assert any("budget" in c[-1]["content"].lower() for c in llm.calls[2:])
    assert len(llm.calls) <= 6 + 1


def test_bad_notes_are_sent_back(site, fetcher):
    llm = ScriptedLLM([J({"action": "finish", "notes": [{"text": "x"}]}), J({"action": "finish", "notes": []})])
    research("task", llm, FixtureSearch(site.base), fetcher)
    assert "notes were invalid" in llm.calls[1][-1]["content"]


def test_structurer_repairs_schema_violations(fx, site):
    notes = [__import__("scout.models", fromlist=["Note"]).Note(**n) for n in notes_for(fx, site, "zephyrdb")]
    good = records_for(fx, site, "zephyrdb")
    bad = {"releases": [{**good["releases"][0], "release_date": "last Tuesday"}]}
    llm = ScriptedLLM([J(bad), J(good)])
    recs, _ = structure(task(fx), "zephyrdb", notes, llm)
    assert len(recs) == len(good["releases"]) and "release_date" in llm.calls[1][-1]["content"]


def test_structurer_skips_the_model_when_there_are_no_notes(fx):
    llm = ScriptedLLM([])
    assert structure(task(fx), "x", [], llm) == ([], 0) and llm.calls == []


def test_full_engine_matches_ground_truth_and_catches_fabrication(fx, site, fetcher):
    lib = "zephyrdb"
    fake = {"library": lib, "version": "9.9.9", "release_date": "2026-02-02", "breaking_changes": True, "summary": "invented",
            "evidence_url": official(site, lib), "evidence_quote": "## v9.9.9 (2026-02-02) shipped to everyone", "confidence": 0.99}
    good = records_for(fx, site, lib)
    researcher = ScriptedLLM([J({"action": "search", "query": f"{lib} release notes"}), J({"action": "fetch", "url": official(site, lib)}),
                              J({"action": "finish", "notes": notes_for(fx, site, lib)})])
    structurer = ScriptedLLM([J({"releases": good["releases"] + [fake]})])
    eng = LLMEngine(researcher, structurer, FixtureSearch(site.base), fetcher)
    ex = eng.extract(task(fx), lib)
    ok = {v.record.version for v in ex.verdicts if v.ok}
    assert ok == {r["version"] for r in fx.truth[lib]}
    bad = [v for v in ex.verdicts if not v.ok]
    assert len(bad) == 1 and "quote does not appear" in bad[0].reasons[0]


def test_research_is_cached_and_resumed(fx, site, fetcher):
    lib, store = "zephyrdb", Store()
    mk = lambda: ScriptedLLM([J({"action": "search", "query": "zephyrdb release notes"}), J({"action": "fetch", "url": official(site, lib)}),
                              J({"action": "finish", "notes": notes_for(fx, site, lib)})])
    r1, s1 = mk(), ScriptedLLM([J(records_for(fx, site, lib))])
    LLMEngine(r1, s1, FixtureSearch(site.base), fetcher, store=store).extract(task(fx), lib)
    r2, s2 = ScriptedLLM([]), ScriptedLLM([J(records_for(fx, site, lib))])
    ex = LLMEngine(r2, s2, FixtureSearch(site.base), fetcher, store=store).extract(task(fx), lib)
    assert ex.cached and r2.calls == [] and all(v.ok for v in ex.verdicts)
