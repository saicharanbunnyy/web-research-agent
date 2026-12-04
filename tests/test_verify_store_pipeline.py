from datetime import date

import pytest

from scout.agent import verify
from scout.baseline import RuleEngine
from scout.engines import Extraction
from scout.eval import evaluate, rule_engine, rule_engine_official
from scout.fixtures import build
from scout.llm import KeyRing
from scout.models import Release, Task
from scout.pipeline import run_pipeline
from scout.search import FixtureSearch
from scout.store import Store

T = Task(window_start=date(2026, 1, 1), window_end=date(2026, 3, 31))
PAGES = {"http://h/a": "## v2.1.0 (2026-02-11)\n- BREAKING: removed legacy API\n## v1.0.0 (2025-01-01)\nVersion 3.0.0 shipped"}


def rel(**k):
    base = dict(library="Lib", version="2.1.0", release_date=date(2026, 2, 11), breaking_changes=True, summary="s",
                evidence_url="http://h/a", evidence_quote="## v2.1.0 (2026-02-11)", confidence=0.9)
    return Release(**{**base, **k})


@pytest.mark.parametrize("changes,reason", [
    ({}, None),
    ({"evidence_quote": "## v2.1.0 shipped on 2026-02-11 with flags"}, "quote does not appear"),
    ({"version": "2.1.1"}, "version is not in"),
    ({"version": "1.0.0", "evidence_quote": "## v11.0.0 (2026-02-11)"}, "version is not in"),
    ({"release_date": date(2025, 5, 5)}, "outside the requested window"),
    ({"evidence_url": "http://other/x"}, "was not a page the agent fetched"),
    ({"library": "Other"}, "different library"),
    ({"version": "3.0.0", "evidence_quote": "Version 3.0.0 shipped"}, None),
])
def test_verifier(changes, reason):
    v = verify([rel(**changes)], PAGES, T, "Lib")[0]
    assert v.ok == (reason is None) and (reason is None or any(reason in r for r in v.reasons))


def test_verifier_rejects_duplicates_and_tolerates_curly_quotes():
    assert [v.ok for v in verify([rel(), rel()], PAGES, T, "Lib")] == [True, False]
    pages = {"http://h/a": "Don’t miss version 2.1.0"}
    assert verify([rel(evidence_quote="Don't miss version 2.1.0")], pages, T, "Lib")[0].ok


def test_schema_rejects_bad_records():
    with pytest.raises(Exception):
        rel(evidence_quote="short")
    with pytest.raises(Exception):
        rel(confidence=1.5)


def test_promote_is_idempotent_and_logs_conflicts():
    s = Store()
    r1 = s.start_run(T)
    s.add_staging(r1, verify([rel()], PAGES, T, "Lib"))
    assert s.promote(r1)["inserted"] == 1
    assert s.promote(r1) == {"inserted": 0, "updated": 1, "conflicts": 0} and s.count("releases") == 1
    r2 = s.start_run(T)
    s.add_staging(r2, verify([rel(release_date=date(2026, 2, 12))], PAGES, T, "Lib"))
    assert s.promote(r2)["conflicts"] == 1 and s.count("conflicts") == 1
    assert s.releases()[0][2] == "2026-02-11"            # original kept, disagreement recorded


def test_unverified_records_never_reach_the_final_table():
    s = Store()
    r = s.start_run(T)
    s.add_staging(r, verify([rel(evidence_quote="## v2.1.0 shipped on 2026-02-11 with flags")], PAGES, T, "Lib"))
    s.promote(r)
    assert s.count("releases") == 0 and s.count("staging") == 1


def test_one_failing_target_does_not_sink_the_batch():
    class Flaky:
        name = "flaky"

        def extract(self, task, target):
            if target == "bad":
                raise RuntimeError("boom")
            return Extraction(target, verdicts=verify([rel(library=target)], PAGES, T, target))

    s = Store()
    out = run_pipeline(T, ["good1", "bad", "good2"], Flaky(), s, workers=3)
    assert out["errors"] == 1 and out["verified"] == 2 and s.count("releases") == 2


def test_pipeline_rerun_adds_nothing(site, fetcher):
    fx = build()
    s, eng = Store(), RuleEngine(FixtureSearch(site.base), fetcher, skip_unofficial=True)
    t = Task(window_start=fx.window[0], window_end=fx.window[1])
    first = run_pipeline(t, fx.libs, eng, s, workers=4)
    rows = s.releases()
    second = run_pipeline(t, fx.libs, eng, s, workers=4)
    assert first["inserted"] == len(rows) and second["inserted"] == 0 and s.releases() == rows and s.count("conflicts") == 0


def test_baseline_results_are_reproducible():
    naive, careful = evaluate(rule_engine), evaluate(rule_engine_official)
    assert naive["precision"] < 0.5 and naive["date_acc"] == 0.0           # the mirror fools it
    assert careful["precision"] == 1.0 and careful["recall"] == 0.75        # misses prose-format pages
    assert careful["date_acc"] == careful["breaking_acc"] == 1.0
    assert naive["robots_violations"] == careful["robots_violations"] == 0


def test_key_ring_rotates_and_handles_no_keys():
    ring = KeyRing(["a", "b", ""])
    assert [ring.next() for _ in range(4)] == ["a", "b", "a", "b"] and KeyRing([]).next() is None
