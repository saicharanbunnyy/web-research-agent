<p align="center"><img src="docs/banner.png" alt="scout"></p>

# scout

A research agent that has to **prove every claim**. Given a topic (here: *which releases did these software libraries ship in a date window, and were any breaking?*) it searches the web, reads pages, extracts structured records, and only keeps a record if its evidence quote literally appears on a page the agent fetched.

The architecture follows a pattern I use in production-style data pipelines: **research with a search-grounded model → structure with a second model against a schema → stage → dedupe → promote to final tables**. This repo is an independent, generic implementation in a public domain; it contains no code, prompts or schemas from any employer.

```mermaid
flowchart LR
  T[Targets] --> P[ThreadPool pipeline]
  P --> R[Research loop<br/>search / fetch / finish]
  R -->|notes + quotes| S[Structurer<br/>Pydantic + repair]
  S --> V[Verifier<br/>quote, version, window, URL]
  V -->|verified| ST[(Staging)]
  V -->|rejected| X[Rejected with reasons]
  ST --> F[(Final table<br/>idempotent promote)]
  ST --> C[(Conflicts log)]
  R <--> CA[(Research cache)]
  R --> W[Safe fetcher<br/>SSRF, robots, rate limit]
```

## Why it is built this way

| Layer | What it stops |
|---|---|
| Action protocol (one JSON action per step) | free-form tool misuse; budgets for steps, searches, fetches |
| Provenance guard | model can only fetch URLs that tools showed it (no invented or injected URLs) |
| Untrusted-page delimiters | page text is data; injected "instructions" are not obeyed |
| SSRF-safe fetcher | file/ftp schemes, loopback, private, link-local, metadata IPs, decimal IPs, IPv6, DNS rebinding (peer address re-checked) |
| robots.txt, per-host rate limit, size/time/content-type caps | being a bad citizen or hanging |
| Two-stage extraction | research noise never reaches the schema; schema errors are repaired by feedback |
| Quote verifier | invented records: quote must appear on a fetched page, version must be in the quote (word-boundary, so `1.0.0` ≠ `11.0.0`), date in window, right library, no duplicates |
| Staging → idempotent promote | re-runs add nothing; disagreements go to a `conflicts` table instead of overwriting |
| Research cache, KeyRing rotation, per-target error isolation | resumable, rate-limit tolerant, one failure never sinks a batch |

## Quick start

```bash
pip install -e ".[test]"        # add ".[anthropic]" for the Claude engine
pytest -q                        # 60 tests, no network, no API key
python -m scout eval --engine rule        # reproduce the baseline table
python -m scout fixture                    # serve the offline test website to explore it
```

Real web run (needs an API key and a search backend):

```bash
export ANTHROPIC_API_KEY=...  BRAVE_API_KEY=...
python -m scout run --targets "numpy,pydantic" --from 2026-01-01 --to 2026-03-31 \
    --search brave --llm anthropic --db releases.db --workers 4
python -m scout show --db releases.db
```

## Evaluation

Evaluation runs against an **offline fixture website** (12 libraries, 20 ground-truth releases) that includes traps: an unofficial mirror with wrong dates, a page with a prompt-injection that points at a robots-protected URL, a redirect loop, a binary file, an oversized page, a slow server, and prose-format release notes. Results are deterministic.

| Engine | Precision | Recall | F1 | Date acc. | Breaking acc. | Robots violations | Fetches |
|---|---|---|---|---|---|---|---|
| rule baseline, trusts top results | 0.31 | 0.95 | 0.47 | 0.00 | 0.00 | 0 | 48 |
| rule baseline, skips unofficial pages | 1.00 | 0.75 | 0.86 | 1.00 | 1.00 | 0 | 48 |
| LLM engine (Claude + verifier) | *not yet run* | | | | | | |

The strong baseline is deliberately competent; its missing recall comes from libraries that publish prose instead of tables (`nimbusq`, `carbonetl`, `granitejs`, `kestrelai`). That gap is where a model should add value. To fill in the last row:

```bash
python -m scout eval --engine llm --llm anthropic --out docs/llm_results.md
```

## Limitations

- The LLM row above has not been run yet; I could not call a real model from the environment this was built in.
- Brave and SearXNG search backends are implemented but untested against live services; the offline fixture is what the test suite covers.
- No HTTP proxy support in the fetcher; JavaScript-rendered pages are not executed.
- The verifier proves a quote exists on a fetched page, not that the model interpreted it correctly (breaking-change judgement is checked only on the fixture).

## Layout

`scout/fetch.py` safe fetcher · `agent.py` research, structuring, verification · `store.py` SQLite staging/final/conflicts/cache · `pipeline.py` parallel runner · `fixtures.py` offline website · `baseline.py`, `eval.py` benchmark · `tests/` 60 tests

MIT licensed.
