# research-tape

A daily, topic-driven personal research radar — **two lists per topic (Newest + Best)**, curated automatically from zero-cost sources (`arXiv`, `SSRN` via Crossref, `OpenAlex`, `Hacker News`, `GitHub`, and `RSS`/Substack/blogs), rendered to a static GitHub Pages site + RSS feed, and delivered each morning via a GitHub Issue.

## Current topics (configured in [`config.yaml`](config.yaml))

1. **Auto-Research for Investments** — autonomous research loops, hypothesis/backtest agents, alpha discovery, multiple-testing failure modes.
2. **Judgmental Forecasting** — superforecasting, calibration, Brier scoring, ForecastBench, prediction markets, human-AI forecasting augmentation.
3. **Building a Harness for Fundamental Investments** — agent harnesses, context/state architecture, SEC/filing tools, earnings analysis, and evaluation benchmarks.
4. **Knowledge Graphs** — temporal graph memory (Zep/Graphiti, HippoRAG, GraphRAG, LightRAG), entity resolution, and financial/supply-chain network graphs.

## How it works

- **Edit [`config.yaml`](config.yaml)** to add, remove, or change topics, queries, RSS/Substack feeds, preferences, or per-topic caps (`newest_cap`, `best_cap`, `threshold`, `best_threshold`).
- **Two lists per topic:**
  - **Newest** (`tape/YYYY-MM-DD.json`) — fresh finds from the trailing window, scored 0–10 per topic (median of 3 runs), capped at `newest_cap` per topic, each distilled into a single sharp claim/takeaway.
  - **Best** (`best/<topic-id>.json`) — an evolving evergreen canon per topic, seeded with foundational works and conservatively updated whenever a new high-scoring find (`score >= best_threshold`) earns a slot or displaces a weaker non-pinned entry. Set `"pinned": true` on any entry in `best/<topic-id>.json` to lock it permanently.
- **Delivery:** Static page ([`index.html`](index.html)), RSS 2.0 ([`feed.xml`](feed.xml)), and a daily GitHub Issue (`Research Tape — YYYY-MM-DD`, labelled `digest`) mailed to repo watchers every morning (~06:00 SGT).

## Local checks

```bash
./scripts/validate-config.py config.yaml
./scripts/test-all.sh
```

See [SPEC.md](SPEC.md) for pipeline mechanics and [CONTEXT.md](CONTEXT.md) for vocabulary.
