# CONTEXT.md

Vocabulary of this repo. Mechanics live in [SPEC.md](SPEC.md).

**Config (`config.yaml`)** — the single editing surface. Defines global settings, preferences/rejections, and the list of research topics with each topic's zero-cost source queries and RSS feeds.

**Topic** — one active research area defined in `config.yaml` (slug `id`, display `name`, `description`, optional per-topic `prefer`/`reject`, caps, and `sources`). Every topic gets two lists: **Newest** and **Best**.

**Newest** — today's fresh finds for a topic that cleared `threshold`, capped at `newest_cap`, stored in `tape/YYYY-MM-DD.json`. Rotates daily; nothing published once is republished.

**Best** — the evolving evergreen reference canon for a topic, stored in `best/<topic-id>.json` (capped at `best_cap`). Seeded with seminal works and updated daily whenever a new high-scoring find (`>= best_threshold`) earns an open slot or strictly beats a non-pinned entry.

**Claim** — the single-sentence takeaway (≤ 25 words, no semicolons, no hype) asserting what a paper, blog post, repo, or discussion actually shows or enables for your project.

**Lane** — one zero-cost source channel: `arXiv`, `SSRN`, `OpenAlex`, `HN`, `GitHub`, or `RSS`. A lane is the corpus/channel, not the host it arrives through ([ADR-0001](docs/adr/0001-a-lane-is-a-corpus-not-a-transport.md)). Any lane can fail or return empty without taking the day dark.

**Judge** — the model that scores candidates, writes claims, and evaluates Best-list promotions. One judge runs the entire day ([ADR-0002](docs/adr/0002-a-day-has-one-judge.md)): free OpenRouter first, Claude Haiku fallback last.

**Digest issue** — the GitHub Issue opened each morning (`Research Tape — YYYY-MM-DD`, label `digest`) holding both lists (Newest + Best) for every topic plus run/lane notes. GitHub mails watchers automatically, making the issue both delivery channel and heartbeat.

**Quiet day** — the loop ran cleanly and nothing cleared the bar for one or more topics. The tape still commits, the page says *"Nothing new cleared the bar today"*, and Best lists stay visible.

**Dark day** — config validation failed, every configured lane returned zero candidates, or every judge in the chain failed. Nothing is written or committed; yesterday's site stays up and GitHub Actions mails a failure alert.
