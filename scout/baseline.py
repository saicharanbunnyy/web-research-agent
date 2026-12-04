"""A no-LLM comparison point: keyword search, fetch the top pages, parse two known layouts with regexes.
Its records go through the same verifier as the agent's, so the comparison is fair."""
import re
import time
from datetime import date, datetime

from .engines import Extraction
from .fetch import FetchError
from .agent import verify
from .models import Release, Task

LINE_A = re.compile(r"^(?:##\s*)?v(\d+\.\d+\.\d+)\s*\((\d{4}-\d{2}-\d{2})\)")
ROW_B = re.compile(r"^(\d+\.\d+\.\d+)\s*\|\s*(\d{1,2} [A-Z][a-z]{2} \d{4})\s*\|\s*Breaking:\s*(yes|no)", re.I)


class RuleEngine:
    def __init__(self, search, fetcher, top=5, skip_unofficial=False):
        self.search, self.fetcher, self.top, self.skip_unofficial = search, fetcher, top, skip_unofficial
        self.name = "rule baseline, skips unofficial pages" if skip_unofficial else "rule baseline, trusts top results"

    def extract(self, task: Task, target: str) -> Extraction:
        started, ex, pages, records = time.monotonic(), Extraction(target), {}, []
        for hit in self.search.search(f"{target} release notes")[: self.top]:
            try:
                page = self.fetcher.fetch(hit.url)
            except FetchError as e:
                ex.blocked.append(hit.url)
                ex.steps.append(("fetch", hit.url, f"failed: {str(e)[:50]}"))
                continue
            ex.fetches += 1
            if self.skip_unofficial and re.search(r"unofficial|mirror", page.text, re.I):
                ex.steps.append(("skip", hit.url, "marked unofficial"))
                continue
            pages[hit.url] = page.text
            lines = page.text.splitlines()
            for i, line in enumerate(lines):
                line = line.strip()
                m, row = LINE_A.match(line), ROW_B.match(line)
                try:
                    if m:
                        block = "\n".join(lines[i + 1:i + 4])
                        d, ver, brk = date.fromisoformat(m.group(2)), m.group(1), "BREAKING" in block.split("## ")[0]
                    elif row:
                        d, ver, brk = datetime.strptime(row.group(2), "%d %b %Y").date(), row.group(1), row.group(3).lower() == "yes"
                    else:
                        continue
                    if len(line) >= 15:
                        records.append(Release(library=target, version=ver, release_date=d, breaking_changes=brk, summary="rule-extracted",
                                               evidence_url=hit.url, evidence_quote=line[:600], confidence=0.5))
                except ValueError:
                    continue
        ex.verdicts = verify(records, {_n(u): t for u, t in pages.items()}, task, target)
        ex.seconds = round(time.monotonic() - started, 2)
        return ex


def _n(u):
    from .fetch import norm_url
    return norm_url(u)
