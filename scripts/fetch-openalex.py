#!/usr/bin/env python3
"""The OpenAlex lane: free academic & working-paper search (NBER, journals, preprints, workshops).

Zero API key required; uses the polite pool via `mailto`. Reconstructs abstracts from
OpenAlex's `abstract_inverted_index`. Degrades cleanly to [] + note on error.
"""
import argparse, datetime, json, os, re, sys, urllib.parse, urllib.request

from config import load_config
from lane import dead_days

API = "https://api.openalex.org/works"
TIMEOUT = 45
PER_PAGE = 15


def reconstruct_abstract(inv):
    """Rebuild plain text abstract from OpenAlex's {word: [positions]} inverted index."""
    if not isinstance(inv, dict) or not inv:
        return ""
    pairs = []
    for word, positions in inv.items():
        for pos in positions:
            pairs.append((pos, word))
    pairs.sort()
    return re.sub(r"\s+", " ", " ".join(w for _, w in pairs)).strip()


def work_link(w):
    doi = w.get("doi")
    if isinstance(doi, str) and doi.startswith("http"):
        return doi
    loc = w.get("primary_location") or {}
    landing = loc.get("landing_page_url")
    if isinstance(landing, str) and landing.startswith("http"):
        return landing
    return w.get("id") or ""


def work_source_detail(w):
    loc = w.get("primary_location") or {}
    src = (loc.get("source") or {}).get("display_name") or ""
    cites = w.get("cited_by_count") or 0
    if src and cites:
        return f"OpenAlex · {src} ({cites} cites)"
    if src:
        return f"OpenAlex · {src}"
    return "OpenAlex"


def parse_works(data, topic_id):
    out = []
    for w in data.get("results") or []:
        wid = (w.get("id") or "").rsplit("/", 1)[-1]
        title = re.sub(r"\s+", " ", w.get("title") or "").strip()
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        link = work_link(w)
        if not (wid and title and abstract and link):
            continue
        out.append({
            "key": f"openalex:{wid}",
            "topic": topic_id,
            "source": "OpenAlex",
            "source_detail": work_source_detail(w),
            "title": title,
            "abstract": abstract,
            "link": link,
            "published": (w.get("publication_date") or "")[:10],
        })
    return out


def fetch_query(query, now, window_days, mailto, repo):
    # Academic publication dates in OpenAlex can lag by a couple weeks compared to preprints,
    # so widen slightly beyond window_days (min 21 days) while dedup prevents republishing.
    since = now - datetime.timedelta(days=max(window_days, 21))
    ua = f"research-tape/0.2 (https://github.com/{repo}; mailto:{mailto})"
    params = urllib.parse.urlencode({
        "search": query,
        "filter": f"from_publication_date:{since:%Y-%m-%d},has_abstract:true",
        "sort": "publication_date:desc",
        "per-page": PER_PAGE,
        "mailto": mailto,
    })
    req = urllib.request.Request(f"{API}?{params}", headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def fetch_lane(cfg, now, candidates_dir="candidates"):
    oa_topics = [t for t in cfg["topics"] if "openalex" in t["sources"]]
    if not oa_topics:
        return [], []

    window_days = cfg["settings"]["window_days"]
    mailto = cfg["settings"]["mailto"]
    repo = cfg["settings"]["repo"]
    items, seen, errors = [], set(), []

    for t in oa_topics:
        for q in t["sources"]["openalex"]["queries"]:
            try:
                data = fetch_query(q, now, window_days, mailto, repo)
                for c in parse_works(data, t["id"]):
                    pair = (c["topic"], c["key"])
                    if pair not in seen:
                        seen.add(pair)
                        items.append(c)
            except (OSError, ValueError, KeyError) as e:
                errors.append(f"{t['id']}({q[:24]}): {e.__class__.__name__}: {e}")

    notes = []
    if not items:
        d = dead_days(candidates_dir, "OpenAlex")
        reason = "; ".join(errors[:3]) if errors else "returned nothing usable"
        suffix = f" — {d + 1} days running with no OpenAlex candidates" if d else ""
        notes.append(f"OpenAlex lane degraded: {reason}{suffix}")
    elif errors:
        notes.append(f"OpenAlex partial error ({len(errors)} query failure(s))")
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
    print(f"openalex: {len(items)} candidates", file=sys.stderr)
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
