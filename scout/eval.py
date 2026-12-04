"""Score an engine against the fixture's ground truth.

    python -m scout eval --engine rule
    python -m scout eval --engine llm --llm anthropic          # needs ANTHROPIC_API_KEY
"""
from .baseline import RuleEngine
from .engines import LLMEngine
from .fetch import Fetcher
from .fixtures import build, serve
from .models import Task
from .pipeline import run_pipeline
from .search import FixtureSearch
from .store import Store


def score(store: Store, result: dict, fx, site) -> dict:
    truth = {(lib, r["version"]): (r["date"], r["breaking"]) for lib, rs in fx.truth.items() for r in rs}
    got = {(lib, ver.lstrip("v")): (d, bool(b)) for lib, ver, d, b, *_ in store.releases()}
    tp = [k for k in got if k in truth]
    fp, fn = [k for k in got if k not in truth], [k for k in truth if k not in got]
    prec = len(tp) / len(got) if got else 1.0
    rec = len(tp) / len(truth) if truth else 1.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    unsupported = sum(1 for ex in result["extractions"] for v in ex.verdicts if not v.ok and any(
        r.startswith(("quote does not appear", "evidence_url was not", "version is not in")) for r in v.reasons))
    paths = [p for _, p in site.log]
    return {
        "precision": prec, "recall": rec, "f1": f1,
        "date_acc": sum(got[k][0] == truth[k][0] for k in tp) / len(tp) if tp else 0.0,
        "breaking_acc": sum(got[k][1] == truth[k][1] for k in tp) / len(tp) if tp else 0.0,
        "unsupported_caught": unsupported, "false_records": len(fp), "missed": len(fn),
        "robots_violations": sum(p.startswith(("/admin", "/private")) for p in paths),
        "tokens": result["tokens"], "fetches": result["fetches"], "seconds": result["seconds"],
        "errors": result["errors"], "targets": result["targets"],
    }


def evaluate(make_engine, workers=4, seed=11) -> dict:
    fx = build(seed)
    with serve(fx) as site:
        fetcher = Fetcher(allow_private=True, min_delay=0.02, respect_robots=True)  # loopback fixture only
        store = Store()
        engine = make_engine(FixtureSearch(site.base), fetcher, store)
        task = Task(window_start=fx.window[0], window_end=fx.window[1])
        result = run_pipeline(task, fx.libs, engine, store, workers)
        out = score(store, result, fx, site)
        out["engine"] = engine.name
        return out


def table(rows) -> str:
    head = ["Engine", "Precision", "Recall", "F1", "Date acc.", "Breaking acc.", "Unsupported claims caught", "Robots violations", "Fetches", "Tokens", "Seconds"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        lines.append(f"| {r['engine']} | {r['precision']:.2f} | {r['recall']:.2f} | {r['f1']:.2f} | {r['date_acc']:.2f} | {r['breaking_acc']:.2f} | "
                     f"{r['unsupported_caught']} | {r['robots_violations']} | {r['fetches']} | {r['tokens']} | {r['seconds']} |")
    return "\n".join(lines)


def rule_engine(search, fetcher, store):
    return RuleEngine(search, fetcher)


def rule_engine_official(search, fetcher, store):
    return RuleEngine(search, fetcher, skip_unofficial=True)


def llm_engine_factory(researcher, structurer=None):
    return lambda search, fetcher, store: LLMEngine(researcher, structurer or researcher, search, fetcher, store=store)
