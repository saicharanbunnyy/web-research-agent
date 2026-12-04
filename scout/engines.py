"""An engine turns (task, target) into verified records. The LLM engine is the real agent;
the rule engine (baseline.py) is a no-LLM comparison point."""
import time
from dataclasses import dataclass, field

from .agent import Config, research, structure, verify
from .models import Note, Task


@dataclass
class Extraction:
    target: str
    verdicts: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    tokens: int = 0
    fetches: int = 0
    blocked: list = field(default_factory=list)
    cached: bool = False
    error: str | None = None
    seconds: float = 0.0


class LLMEngine:
    def __init__(self, researcher, structurer, search, fetcher, cfg: Config | None = None, store=None):
        self.researcher, self.structurer = researcher, structurer
        self.search, self.fetcher, self.cfg, self.store = search, fetcher, cfg or Config(), store
        self.name = f"llm({getattr(researcher, 'name', '?')})"

    def extract(self, task: Task, target: str) -> Extraction:
        started = time.monotonic()
        ex = Extraction(target)
        hit = self.store.cache_get(task, target) if self.store else None
        if hit:                                         # resume: research is the expensive part
            notes, pages, ex.steps, ex.tokens, ex.cached = [Note(**n) for n in hit["notes"]], hit["pages"], hit["steps"], 0, True
        else:
            r = research(task.instructions(target), self.researcher, self.search, self.fetcher, self.cfg)
            notes, pages, ex.steps, ex.tokens, ex.blocked = r.notes, r.pages, r.steps, r.tokens, r.blocked
            if self.store:
                self.store.cache_put(task, target, [n.model_dump() for n in notes], pages, ex.steps, ex.tokens)
        ex.fetches = sum(1 for s in ex.steps if s[0] == "fetch" and s[2] == "ok")
        records, t2 = structure(task, target, notes, self.structurer, self.cfg)
        ex.tokens += t2
        ex.verdicts = verify(records, pages, task, target)
        ex.seconds = round(time.monotonic() - started, 2)
        return ex
