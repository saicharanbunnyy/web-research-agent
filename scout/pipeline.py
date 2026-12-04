"""Run an engine over many targets in parallel, stage the results, promote the verified ones."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from .engines import Extraction
from .models import Task
from .store import Store

log = logging.getLogger("scout")


def run_pipeline(task: Task, targets: list, engine, store: Store, workers=4) -> dict:
    started = time.monotonic()
    run_id = store.start_run(task)

    def work(target):
        try:
            return engine.extract(task, target)
        except Exception as e:                       # one bad target must not sink the batch
            log.warning("target %s failed: %s", target, type(e).__name__)
            return Extraction(target, error=f"{type(e).__name__}: {str(e)[:150]}")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(work, targets))
    for ex in results:
        store.add_staging(run_id, ex.verdicts)
    promoted = store.promote(run_id)
    verdicts = [v for ex in results for v in ex.verdicts]
    summary = {
        "run_id": run_id, "targets": len(targets), "errors": sum(1 for e in results if e.error),
        "cached": sum(1 for e in results if e.cached), "records_proposed": len(verdicts),
        "verified": sum(v.ok for v in verdicts), "rejected": sum(not v.ok for v in verdicts),
        "tokens": sum(e.tokens for e in results), "fetches": sum(e.fetches for e in results),
        "refused_or_blocked_fetches": sum(len(e.blocked) for e in results),
        "seconds": round(time.monotonic() - started, 2), **promoted,
    }
    store.finish_run(run_id, summary)
    return {**summary, "extractions": results}
