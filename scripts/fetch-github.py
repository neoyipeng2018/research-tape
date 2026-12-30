#!/usr/bin/env python3
"""The GitHub lane: free Repository Search API for active open-source tools, harnesses, and benchmarks.

Uses GITHUB_TOKEN / GH_TOKEN when available (30 req/min in Actions), and works unauthenticated
too (10 req/min). Degrades cleanly to [] + note on rate limits or network failures.
"""
import argparse, datetime, json, os, re, sys, time, urllib.parse, urllib.request

from config import load_config
from lane import dead_days

API = "https://api.github.com/search/repositories"
TIMEOUT = 30
PER_PAGE = 10
MIN_STARS = 10


def parse_repos(data, topic_id):
    out = []
    for r in data.get("items") or []:
        full_name = (r.get("full_name") or "").strip()
        link = (r.get("html_url") or "").strip()
        desc = re.sub(r"\s+", " ", r.get("description") or "").strip()
        if not (full_name and link and desc):
            continue
        stars = int(r.get("stargazers_count") or 0)
        lang = r.get("language") or "mixed"
        tags = ", ".join((r.get("topics") or [])[:8])
        pub = (r.get("pushed_at") or r.get("updated_at") or "")[:10]
        abstract = f"{desc} (GitHub repo, {stars} stars, language: {lang}"
        if tags:
            abstract += f", topics: {tags}"
        abstract += f", pushed {pub})."
        out.append({
            "key": f"github:{full_name.lower()}",
            "topic": topic_id,
            "source": "GitHub",
            "source_detail": f"GitHub · {stars}★",
            "title": f"{full_name}: {desc[:110]}",
            "abstract": abstract,
            "link": link,
            "published": pub,
            "stars": stars,
        })
    return out


def fetch_query(query, now, window_days, repo):
    # Look for repos actively pushed in the last max(window_days, 14) days with real traction.
    since = (now - datetime.timedelta(days=max(window_days, 14))).strftime("%Y-%m-%d")
    q = f"{query} pushed:>={since} stars:>={MIN_STARS} fork:false"
    params = urllib.parse.urlencode({
        "q": q,
        "sort": "stars",
        "order": "desc",
        "per_page": PER_PAGE,
    })
    headers = {
        "User-Agent": f"research-tape/0.2 (https://github.com/{repo})",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{API}?{params}", headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def fetch_lane(cfg, now, candidates_dir="candidates", pause=0.5):
    gh_topics = [t for t in cfg["topics"] if "github" in t["sources"]]
    if not gh_topics:
        return [], []

    window_days = cfg["settings"]["window_days"]
    repo = cfg["settings"]["repo"]
    items, seen, errors = [], set(), []
    first = True

    for t in gh_topics:
        for q in t["sources"]["github"]["queries"]:
            if not first and pause > 0:
                time.sleep(pause)
            first = False
            try:
                data = fetch_query(q, now, window_days, repo)
                for c in parse_repos(data, t["id"]):
                    pair = (c["topic"], c["key"])
                    if pair not in seen:
                        seen.add(pair)
                        items.append(c)
            except (OSError, ValueError, KeyError) as e:
                errors.append(f"{t['id']}({q[:24]}): {e.__class__.__name__}: {e}")

    notes = []
    if not items and errors:
        d = dead_days(candidates_dir, "GitHub")
        suffix = f" — {d + 1} days running with no GitHub candidates" if d else ""
        notes.append(f"GitHub lane degraded: {'; '.join(errors[:3])}{suffix}")
    elif errors:
        notes.append(f"GitHub partial error ({len(errors)} query failure(s))")
    return items, notes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--out", help="write JSON array here (default stdout)")
    p.add_argument("--notes", help="append status notes here")
    p.add_argument("--candidates", default="candidates")
    a = p.parse_args()

    cfg = load_config(a.config)
    items, notes = fetch_lane(cfg, datetime.datetime.now(datetime.timezone.utc), a.candidates)
    print(f"github: {len(items)} candidates", file=sys.stderr)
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
