#!/usr/bin/env python3
"""The Hacker News lane via Algolia Search API (free, no key required).

Surfaces engineering blogs, Substacks, Show HN repos, X/Twitter threads linked on HN,
and practitioner discussions matching each topic's configured queries.
"""
import argparse, datetime, html, json, os, re, sys, urllib.parse, urllib.request

from config import load_config
from lane import dead_days

API = "https://hn.algolia.com/api/v1/search_by_date"
TIMEOUT = 30
HITS_PER_PAGE = 20
MIN_POINTS = 5


def strip_html(s):
    s = html.unescape(s or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", s)).strip()


def host_of(url):
    try:
        h = urllib.parse.urlparse(url).netloc.lower()
        return h[4:] if h.startswith("www.") else h
    except ValueError:
        return ""


def parse_hits(data, topic_id):
    out = []
    for h in data.get("hits") or []:
        oid = str(h.get("objectID") or "").strip()
        title = strip_html(h.get("title"))
        if not (oid and title):
            continue
        link = (h.get("url") or "").strip() or f"https://news.ycombinator.com/item?id={oid}"
        pts = int(h.get("points") or 0)
        comments = int(h.get("num_comments") or 0)
        body = strip_html(h.get("story_text"))
        host = host_of(link)
        hn_url = f"https://news.ycombinator.com/item?id={oid}"
        snippet_parts = [f"HN discussion ({pts} pts, {comments} comments, domain: {host})."]
        if body:
            snippet_parts.append(body[:700])
        else:
            snippet_parts.append(f"Linked article: {title} ({link}). Discussion: {hn_url}")
        pub = (h.get("created_at") or "")[:10]
        detail = f"HN ({host})" if host and host != "news.ycombinator.com" else "HN"
        out.append({
            "key": f"hn:{oid}",
            "topic": topic_id,
            "source": "HN",
            "source_detail": detail,
            "title": title,
            "abstract": " ".join(snippet_parts),
            "link": link,
            "published": pub,
            "hn_points": pts,
        })
    return out


def fetch_query(query, now, window_days, repo):
    # Use a 14-day floor on HN so niche technical queries don't come up completely empty;
    # dedup prevents any repeat surfacing across days.
    since = int((now - datetime.timedelta(days=max(window_days, 14))).timestamp())
    params = urllib.parse.urlencode({
        "query": query,
        "tags": "story",
        "numericFilters": f"created_at_i>{since},points>={MIN_POINTS}",
        "hitsPerPage": HITS_PER_PAGE,
    })
    ua = f"research-tape/0.2 (https://github.com/{repo})"
    req = urllib.request.Request(f"{API}?{params}", headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def fetch_lane(cfg, now, candidates_dir="candidates"):
    hn_topics = [t for t in cfg["topics"] if "hackernews" in t["sources"]]
    if not hn_topics:
        return [], []

    window_days = cfg["settings"]["window_days"]
    repo = cfg["settings"]["repo"]
    items, seen, errors = [], set(), []

    for t in hn_topics:
        for q in t["sources"]["hackernews"]["queries"]:
            try:
                data = fetch_query(q, now, window_days, repo)
                for c in parse_hits(data, t["id"]):
                    pair = (c["topic"], c["key"])
                    if pair not in seen:
                        seen.add(pair)
                        items.append(c)
            except (OSError, ValueError, KeyError) as e:
                errors.append(f"{t['id']}({q[:24]}): {e.__class__.__name__}: {e}")

    notes = []
    if not items:
        d = dead_days(candidates_dir, "HN")
        reason = "; ".join(errors[:3]) if errors else "returned nothing usable"
        suffix = f" — {d + 1} days running with no HN candidates" if d else ""
        notes.append(f"HN lane degraded: {reason}{suffix}")
    elif errors:
        notes.append(f"HN partial error ({len(errors)} query failure(s))")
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
    print(f"hn: {len(items)} candidates", file=sys.stderr)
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
