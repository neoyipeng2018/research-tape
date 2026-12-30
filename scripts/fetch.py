#!/usr/bin/env python3
"""Unified multi-source fetcher across all configured topics and zero-cost lanes.

Runs arXiv, SSRN (via Crossref), OpenAlex, Hacker News, GitHub, and RSS in sequence,
merges their candidates, applies fair round-robin capping per topic so no noisy lane
drowns out the others, and writes status notes for any degraded lane.
"""
import argparse, collections, datetime, importlib.util, json, os, sys

from config import load_config
from lane import LANES

HERE = os.path.dirname(os.path.abspath(__file__))
FETCHERS = (
    ("arXiv", "fetch-arxiv.py"),
    ("SSRN", "fetch-ssrn.py"),
    ("OpenAlex", "fetch-openalex.py"),
    ("HN", "fetch-hn.py"),
    ("GitHub", "fetch-github.py"),
    ("RSS", "fetch-rss.py"),
)


def _load_module(filename):
    path = os.path.join(HERE, filename)
    mod_name = os.path.splitext(filename)[0].replace("-", "_")
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stratify_cap(items, max_per_topic):
    """Cap each topic at `max_per_topic` using round-robin across sources in LANES order
    so a high-volume source (e.g. SSRN or OpenAlex) cannot crowd out arXiv, HN, GitHub, or RSS.
    """
    by_topic = collections.defaultdict(lambda: collections.defaultdict(list))
    topic_order = []
    for c in items:
        tid = c["topic"]
        if tid not in by_topic:
            topic_order.append(tid)
        by_topic[tid][c["source"]].append(c)

    out = []
    for tid in topic_order:
        buckets = by_topic[tid]
        # Stable sort within each source bucket: newest published date first, then key
        for src in buckets:
            buckets[src].sort(key=lambda c: (c.get("published") or "", c["key"]), reverse=True)
        sources = [s for s in LANES if s in buckets] + [s for s in buckets if s not in LANES]
        picked = []
        idx = 0
        while len(picked) < max_per_topic:
            added = False
            for src in sources:
                if idx < len(buckets[src]):
                    picked.append(buckets[src][idx])
                    added = True
                    if len(picked) >= max_per_topic:
                        break
            if not added:
                break
            idx += 1
        out.extend(picked)
    return out


def fetch_all(cfg, now, candidates_dir="candidates"):
    all_items, all_notes = [], []
    seen = set()
    for label, filename in FETCHERS:
        mod = _load_module(filename)
        items, notes = mod.fetch_lane(cfg, now, candidates_dir)
        print(f"fetch[{label}]: {len(items)} candidate(s)", file=sys.stderr)
        for c in items:
            pair = (c["topic"], c["key"])
            if pair not in seen:
                seen.add(pair)
                all_items.append(c)
        all_notes.extend(notes)
    capped = stratify_cap(all_items, cfg["settings"]["max_candidates_per_topic"])
    print(f"fetch[total]: {len(all_items)} raw -> {len(capped)} after per-topic cap", file=sys.stderr)
    return capped, all_notes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--out", help="write JSON array here (default stdout)")
    p.add_argument("--notes", help="append status notes here")
    p.add_argument("--candidates", default="candidates")
    a = p.parse_args()

    cfg = load_config(a.config)
    items, notes = fetch_all(cfg, datetime.datetime.now(datetime.timezone.utc), a.candidates)
    if notes and a.notes:
        with open(a.notes, "a", encoding="utf-8") as f:
            for n in notes:
                f.write(" ".join(n.split()) + "\n")
    text = json.dumps(items, indent=1, ensure_ascii=False) + "\n"
    if not a.out:
        sys.stdout.write(text)
        return
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
