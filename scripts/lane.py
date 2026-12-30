#!/usr/bin/env python3
"""Source lane tracking and dead-lane detection.

A lane is a corpus/channel (arXiv, SSRN, OpenAlex, HN, GitHub, RSS), not a single transport
(docs/adr/0001). Every fetcher degrades to zero candidates and exit 0 on a blip so the rest
of the configured lanes still publish the day's tape.

Only lanes actively configured in config.yaml are checked, and only the core high-volume
lanes (or all configured lanes if strict) trip the 3-day alarm. A quiet RSS list or niche
GitHub query returning 0 items for a few days is normal, whereas arXiv/SSRN/OpenAlex/HN
going completely silent for 3 consecutive days usually signals a broken transport.
"""
import argparse, json, os, sys

from config import load_config

LANES = ("arXiv", "SSRN", "OpenAlex", "HN", "GitHub", "RSS")
CONFIG_KEY_TO_LANE = {
    "arxiv": "arXiv",
    "ssrn": "SSRN",
    "openalex": "OpenAlex",
    "hackernews": "HN",
    "github": "GitHub",
    "rss": "RSS",
}
# High-volume lanes that should never be silent for 3 consecutive days when configured.
ALARM_LANES = ("arXiv", "SSRN", "OpenAlex", "HN")
MAX_DEAD = 3


def configured_lanes(cfg):
    """Return configured lane names in canonical LANES order."""
    enabled = set()
    for t in cfg.get("topics", []):
        for k in (t.get("sources") or {}):
            if k in CONFIG_KEY_TO_LANE:
                enabled.add(CONFIG_KEY_TO_LANE[k])
    return [l for l in LANES if l in enabled]


def _candidate_rows(data):
    """Normalize both legacy list-shaped and v2 dict/list candidates files into a flat row list."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        rows = []
        for items in (data.get("topics") or {}).values():
            if isinstance(items, list):
                rows.extend(items)
        return rows
    return []


def dead_days(candidates_dir, source, today=None):
    """How many consecutive stored candidate days had zero rows from `source`, newest first."""
    n = 0
    try:
        days = sorted(os.listdir(candidates_dir), reverse=True)
    except OSError:
        return 0
    for name in days:
        if not name.endswith(".json") or (today and name == f"{today}.json"):
            continue
        try:
            with open(os.path.join(candidates_dir, name), encoding="utf-8") as f:
                rows = _candidate_rows(json.load(f))
        except (OSError, ValueError):
            break
        if any(r.get("source") == source for r in rows):
            break
        n += 1
    return n


def contributed(candidates):
    """The lanes that contributed at least one candidate, in canonical LANES order."""
    seen = {c.get("source") for c in candidates}
    return [l for l in LANES if l in seen]


def missing(tape, expected=None):
    """Lanes expected for a tape that contributed nothing."""
    lanes = tape.get("lanes")
    if lanes is None:
        return []
    exp = expected if expected is not None else tape.get("expected_lanes") or ("arXiv", "SSRN")
    return [l for l in exp if l not in lanes]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--candidates", default="candidates")
    p.add_argument("--max-dead", type=int, default=MAX_DEAD)
    a = p.parse_args()

    cfg = load_config(a.config)
    active = configured_lanes(cfg)
    bad = False
    for source in active:
        d = dead_days(a.candidates, source)
        print(f"{source}: {d} day(s) with no candidates", file=sys.stderr)
        if source in ALARM_LANES and d >= a.max_dead:
            print(f"::error::{source} lane dead {d} days running — check transport or queries",
                  file=sys.stderr)
            bad = True
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
