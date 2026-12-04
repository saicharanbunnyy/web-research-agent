"""SQLite persistence: research cache, staging, final table (idempotent), conflicts."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, started TEXT, finished TEXT, task TEXT, window TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS research_cache (task TEXT, target TEXT, win TEXT, notes TEXT, pages TEXT, steps TEXT,
  tokens INTEGER, created TEXT, PRIMARY KEY (task, target, win));
CREATE TABLE IF NOT EXISTS staging (id INTEGER PRIMARY KEY, run_id INTEGER, library TEXT, version TEXT, release_date TEXT,
  breaking INTEGER, summary TEXT, evidence_url TEXT, evidence_quote TEXT, confidence REAL, verified INTEGER, reasons TEXT);
CREATE TABLE IF NOT EXISTS releases (library TEXT, version TEXT, release_date TEXT, breaking INTEGER, summary TEXT,
  evidence_url TEXT, evidence_quote TEXT, confidence REAL, first_run INTEGER, last_run INTEGER, PRIMARY KEY (library, version));
CREATE TABLE IF NOT EXISTS conflicts (id INTEGER PRIMARY KEY, run_id INTEGER, library TEXT, version TEXT, field TEXT, old TEXT, new TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path=":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.conn.executescript(SCHEMA)

    # ---------- runs ----------
    def start_run(self, task) -> int:
        with self.lock:
            cur = self.conn.execute("INSERT INTO runs (started, task, window) VALUES (?,?,?)",
                                    (now(), task.name, f"{task.window_start}/{task.window_end}"))
            self.conn.commit()
            return cur.lastrowid

    def finish_run(self, run_id, summary: dict):
        with self.lock:
            self.conn.execute("UPDATE runs SET finished=?, summary=? WHERE id=?", (now(), json.dumps(summary), run_id))
            self.conn.commit()

    # ---------- cache (so a crashed or repeated run does not pay for research twice) ----------
    @staticmethod
    def _key(task, target):
        return task.name, target.lower(), f"{task.window_start}/{task.window_end}"

    def cache_get(self, task, target):
        with self.lock:
            row = self.conn.execute("SELECT notes, pages, steps, tokens FROM research_cache WHERE task=? AND target=? AND win=?",
                                    self._key(task, target)).fetchone()
        return None if row is None else {"notes": json.loads(row[0]), "pages": json.loads(row[1]),
                                         "steps": json.loads(row[2]), "tokens": row[3]}

    def cache_put(self, task, target, notes, pages, steps, tokens):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO research_cache VALUES (?,?,?,?,?,?,?,?)",
                              (*self._key(task, target), json.dumps(notes), json.dumps(pages), json.dumps(steps), tokens, now()))
            self.conn.commit()

    # ---------- staging and promotion ----------
    def add_staging(self, run_id, verdicts):
        with self.lock:
            self.conn.executemany(
                "INSERT INTO staging (run_id, library, version, release_date, breaking, summary, evidence_url, evidence_quote,"
                " confidence, verified, reasons) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(run_id, v.record.library, v.record.version, v.record.release_date.isoformat(), int(v.record.breaking_changes),
                  v.record.summary, v.record.evidence_url, v.record.evidence_quote, v.record.confidence, int(v.ok),
                  "; ".join(v.reasons)) for v in verdicts])
            self.conn.commit()

    def promote(self, run_id) -> dict:
        """Verified staging rows -> final table. Safe to repeat: same input gives same final table."""
        inserted = updated = conflicts = 0
        with self.lock:
            rows = self.conn.execute("SELECT library, version, release_date, breaking, summary, evidence_url, evidence_quote,"
                                     " confidence FROM staging WHERE run_id=? AND verified=1", (run_id,)).fetchall()
            for lib, ver, date_, brk, summ, url, quote, conf in rows:
                key = (lib.lower(), ver.lower().lstrip("v"))
                old = self.conn.execute("SELECT release_date, breaking FROM releases WHERE lower(library)=? AND lower(ltrim(version,'vV'))=?",
                                        key).fetchone()
                if old is None:
                    self.conn.execute("INSERT INTO releases VALUES (?,?,?,?,?,?,?,?,?,?)",
                                      (lib, ver, date_, brk, summ, url, quote, conf, run_id, run_id))
                    inserted += 1
                    continue
                for name, before, after in (("release_date", old[0], date_), ("breaking", old[1], brk)):
                    if before != after:
                        self.conn.execute("INSERT INTO conflicts (run_id, library, version, field, old, new) VALUES (?,?,?,?,?,?)",
                                          (run_id, lib, ver, name, str(before), str(after)))
                        conflicts += 1
                self.conn.execute("UPDATE releases SET last_run=? WHERE lower(library)=? AND lower(ltrim(version,'vV'))=?", (run_id, *key))
                updated += 1
            self.conn.commit()
        return {"inserted": inserted, "updated": updated, "conflicts": conflicts}

    # ---------- reading ----------
    def releases(self):
        with self.lock:
            return self.conn.execute("SELECT library, version, release_date, breaking, summary, evidence_url, evidence_quote,"
                                     " confidence FROM releases ORDER BY library, release_date").fetchall()

    def count(self, table):
        with self.lock:
            return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
