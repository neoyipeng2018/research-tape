# SPEC.md

A daily, topic-driven personal research tape curating **two lists per topic — Newest and Best** — across zero-cost sources (`arXiv`, `SSRN` via Crossref, `OpenAlex`, `Hacker News`, `GitHub`, and `RSS`/Substack/blogs). Configured via a single [`config.yaml`](config.yaml), judged by one model per day inside GitHub Actions, published to a static GitHub Pages site + RSS feed, and delivered each morning via a GitHub Issue.

## 0. Shape

```
config.yaml                  topics, zero-cost sources, prefer/reject, caps   (hand-edited)
best/<topic-id>.json         evergreen Best canon per topic                   (permanent, evolved daily)
tape/YYYY-MM-DD.json         published daily Newest items + Best updates      (permanent; seen-index)
candidates/YYYY-MM-DD.json   every scanned & scored candidate                 (pruned at 30 days)
index.html                   today's static page: Newest + Best per topic     (+ feed.xml over 30 days)
schema/                      triage.json, claim.json, best.json
scripts/                     config, validate-config, fetch*, dedup, triage, claim, update-best,
                             render, digest-issue, lane, prune-candidates, test-*
.github/workflows/           daily.yml, config-check.yml
```

No database, no frontend framework, no JavaScript, no paid search API keys, no subscriber email list.

## 1. Configuration (`config.yaml`)

Parsed and validated by `scripts/config.py` (pure Python stdlib with automatic PyYAML support) via `scripts/validate-config.py`, which runs first in `daily.yml` and on every PR touching `config.yaml`.

- `settings`: `window_days` (default 7), `newest_cap` (5), `best_cap` (8), `threshold` (7), `best_threshold` (8), `triage_runs` (3), `max_candidates_per_topic` (50), `timezone`, `site_url`, `repo`, `mailto`.
- `prefer` / `reject`: global rubric bullets injected verbatim into every topic's triage prompt.
- `topics`: ordered list of topics. Each topic has `id` (kebab-case slug), `name`, `description`, optional topic-specific `prefer`/`reject`/`newest_cap`/`best_cap`, and `sources` enabling any subset of `arxiv`, `ssrn`, `openalex`, `hackernews`, `github`, and `rss`.

Adding a new topic requires only adding a block to `config.yaml`. Its `best/<topic-id>.json` file is created automatically on the first run where a high-scoring find earns promotion (or can be pre-seeded by hand).

## 2. Zero-Cost Source Lanes (`scripts/fetch.py`)

Every fetcher uses stdlib HTTP/XML/JSON only and degrades cleanly to `[]` + a run note on error:

1. **arXiv (`fetch-arxiv.py`)** — Atom API (`export.arxiv.org`), day-stamped trailing `window_days` window (Fastly cache-friendly), automatic `curl` retry on HTTP 406 (ADR-0001), 3s polite pause between topic queries.
2. **SSRN (`fetch-ssrn.py`)** — Crossref `10.2139/works` fetched once for the trailing window (`from-created-date`, `cursor=*`, `mailto` polite pool), filtered client-side per topic using word-boundary `primary` + `domain` lists. Never queries `ssrn.com`.
3. **OpenAlex (`fetch-openalex.py`)** — Free no-key academic search (`api.openalex.org/works`) with polite `mailto` and inverted-index abstract reconstruction.
4. **Hacker News (`fetch-hn.py`)** — Free Algolia API (`hn.algolia.com/api/v1/search_by_date`), surfacing blogs, Substacks, Show HN repos, and linked X/Twitter threads (`points >= 5`).
5. **GitHub (`fetch-github.py`)** — Free Repository Search API (`api.github.com/search/repositories`, using `GITHUB_TOKEN` when present) for recently pushed repos (`stars >= 10`).
6. **RSS / Atom (`fetch-rss.py`)** — Pure-stdlib RSS 2.0 / Atom / RDF parser supporting Substacks, personal/engineering blogs, LessWrong/EA Forum, Reddit `.rss`, or RSS bridges, with URL fetch deduplication and optional per-feed keyword filtering.

`scripts/fetch.py` merges all lanes and applies fair round-robin capping (`max_candidates_per_topic`) across sources so no single noisy lane drowns out others.

## 3. Identity and Dedup (`scripts/dedup.py`)

Applied once per topic before judging:
1. Drops any candidate whose normalized key (compatible with both v1 bare keys and v2 namespaced keys) or canonicalized URL (scheme/www/trailing-slash/UTM stripped) already exists in any historical `tape/*.json` or that topic's `best/<topic-id>.json`.
2. Drops same-day duplicates within a topic by canonical URL or abstract fingerprint Jaccard > 0.35, preserving primary sources in priority order (`arXiv > OpenAlex > SSRN > GitHub > RSS > HN`).
3. Drops collisions against the trailing 30 days of `candidates/*.json`.

## 4. Judging Pipeline (One Judge Per Day — ADR-0002)

`JUDGES="nvidia/nemotron-3.5-super-vl:free haiku"`. A single judge executes all three passes for the day; any failure rolls back partial outputs (`best/`, `candidates/$DAY.json`, `tape/$DAY.json`) before trying the next link.

1. **Pass 1 — Triage (`scripts/triage.py`, `schema/triage.json`)**: Scores each topic's deduped candidates 0–10 against the topic focus and combined global + topic `prefer`/`reject` bullets. Runs `triage_runs` (default 3) times per topic; median wins.
2. **Pass 2 — Claims (`scripts/claim.py`, `schema/claim.json`)**: Selects per-topic Newest survivors (`score >= threshold`, cross-topic same-day duplicates assigned to highest-scoring topic, capped at `newest_cap`). One batched judge call writes a sharp 1-sentence claim/takeaway (`<= 25` words, no semicolons, no banned openers, no hype words), verified on the way out. Writes `tape/YYYY-MM-DD.json` (version 2).
3. **Pass 3 — Best Canon Update (`scripts/update-best.py`, `schema/best.json`)**: For any topic with daily Newest items scoring `>= best_threshold`, asks the judge conservatively whether any challenger earns an open slot or strictly beats a specific non-pinned entry in `best/<topic-id>.json`. Topics without `>= best_threshold` challengers make zero LLM calls.

## 5. Rendering and Delivery

- **`scripts/render.py`**: Writes static `index.html` (monospace editorial layout, light/dark mode, topic jump nav, side-by-side **Newest** + **Best** columns per topic, `★ promoted` / `★ new` highlights) and `feed.xml` (RSS 2.0 over the trailing 30 days of tapes, backward-compatible with v1 tapes).
- **`scripts/digest-issue.py`**: Formats a clean Markdown daily GitHub Issue (`Research Tape — YYYY-MM-DD`, label `digest`) containing both lists per topic and any run/lane notes.

## 6. Failure Contract

- Invalid `config.yaml`, all lanes empty, or every judge failing → dark day (exit non-zero, nothing written or committed; GitHub Actions mails a failure alert).
- Single lane failure → degraded day (publishes from remaining lanes, logs a note on the digest issue).
- Core high-volume lane (`arXiv`, `SSRN`, `OpenAlex`, `HN`) silent for 3 consecutive days → `scripts/lane.py` fails the final step *after* committing and opening the digest issue so the reader still gets the day's tape while also receiving a failure email.
