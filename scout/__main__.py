import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(prog="scout")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="research targets on the real web and store verified records")
    r.add_argument("--targets", required=True, help="comma-separated library names")
    r.add_argument("--from", dest="start", required=True, help="window start YYYY-MM-DD")
    r.add_argument("--to", dest="end", required=True, help="window end YYYY-MM-DD")
    r.add_argument("--search", required=True, help="brave | searx:<url>")
    r.add_argument("--llm", required=True, help="anthropic[:model] | openai:<model>[@url] | ollama:<model>")
    r.add_argument("--structurer", help="separate (cheaper) model for the structuring step")
    r.add_argument("--db", default="scout.db")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--min-delay", type=float, default=1.0, help="seconds between requests to one host")
    r.add_argument("--allow-domains", default="", help="comma-separated; empty = any public site")
    r.add_argument("--deny-domains", default="")

    e = sub.add_parser("eval", help="score an engine on the offline fixture website")
    e.add_argument("--engine", choices=["rule", "llm"], default="rule")
    e.add_argument("--llm", help="model for --engine llm")
    e.add_argument("--structurer")
    e.add_argument("--out")

    f = sub.add_parser("fixture", help="serve the offline test website to explore it by hand")
    f.add_argument("--port", type=int, default=8899)

    s = sub.add_parser("show", help="print the final table of a database")
    s.add_argument("--db", default="scout.db")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    if a.cmd == "fixture":
        import time
        from .fixtures import serve
        with serve(port=a.port) as site:
            print(f"Fixture site on {site.base}  (search: {site.base}/search?q=zephyrdb)  Ctrl+C to stop")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    elif a.cmd == "show":
        from .store import Store
        for row in Store(a.db).releases():
            print(" | ".join(str(c) for c in row[:4]), "|", row[5])
    elif a.cmd == "eval":
        from .eval import evaluate, llm_engine_factory, rule_engine, rule_engine_official, table
        if a.engine == "rule":
            rows = [evaluate(rule_engine), evaluate(rule_engine_official)]
        else:
            from .llm import make_llm
            if not a.llm:
                ap.error("--llm is required with --engine llm")
            rows = [evaluate(llm_engine_factory(make_llm(a.llm), make_llm(a.structurer) if a.structurer else None))]
        t = table(rows)
        print(t)
        if a.out:
            Path(a.out).write_text(t + "\n", "utf-8")
    else:
        from .agent import Config
        from .engines import LLMEngine
        from .fetch import Fetcher
        from .llm import make_llm
        from .models import Task
        from .pipeline import run_pipeline
        from .search import make_search
        from .store import Store
        task = Task(window_start=date.fromisoformat(a.start), window_end=date.fromisoformat(a.end))
        store = Store(a.db)
        fetcher = Fetcher(allow_domains=[d for d in a.allow_domains.split(",") if d], deny_domains=[d for d in a.deny_domains.split(",") if d],
                          min_delay=a.min_delay)
        llm = make_llm(a.llm)
        engine = LLMEngine(llm, make_llm(a.structurer) if a.structurer else llm, make_search(a.search), fetcher, Config(), store)
        out = run_pipeline(task, [t.strip() for t in a.targets.split(",") if t.strip()], engine, store, a.workers)
        print(json.dumps({k: v for k, v in out.items() if k != "extractions"}, indent=1))
        for ex in out["extractions"]:
            for v in ex.verdicts:
                print(("OK   " if v.ok else "REJECT"), v.record.library, v.record.version, v.record.release_date, "|", "; ".join(v.reasons) or v.record.evidence_url)
            if ex.error:
                print("ERROR", ex.target, ex.error, file=sys.stderr)


if __name__ == "__main__":
    main()
