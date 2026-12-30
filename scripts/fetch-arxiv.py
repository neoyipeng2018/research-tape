#!/usr/bin/env python3
"""The arXiv lane: one call per topic with an arXiv query, trailing window_days.

Preserves every hard-won rule from SPEC.md §1.1:
- Day-stamped trailing window (never minute-stamped, to hit arXiv's Fastly cache).
- Automatic curl retry on HTTP 406 (urllib header fingerprint workaround).
- Polite 3-second pause between requests (arXiv ToU: 1 req / 3s).
- Degrades cleanly to [] + note on transport failure.
"""
import argparse, datetime, json, os, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

from config import load_config
from lane import dead_days

API = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"
UA = "research-tape/0.2 (https://github.com/neoyipeng2018/research-tape)"
HEADERS = {"User-Agent": UA, "Accept": "application/atom+xml,text/xml;q=0.9,*/*;q=0.8"}
TIMEOUT = 60
MAX_RESULTS = 200
KEY = re.compile(r"\A(?:[a-z-]+(?:\.[A-Z]{2})?/)?\d{4,7}\.?\d{3,5}\Z")


def search_query(expr, now, window_days=7):
    since = now - datetime.timedelta(days=window_days)
    return f"({expr}) AND submittedDate:[{since:%Y%m%d}0000 TO {now:%Y%m%d}2359]"


def strip_v(s):
    return re.sub(r"v\d+$", "", s)


def flat(s):
    return re.sub(r"\s+", " ", s or "").strip()


def parse(xml, topic_id):
    """Atom XML -> candidate records for a topic."""
    out = []
    for e in ET.fromstring(xml).iter(ATOM + "entry"):
        aid = e.findtext(ATOM + "id", "").split("/abs/")
        raw_id = strip_v(aid[1]) if len(aid) == 2 else ""
        abstract = flat(e.findtext(ATOM + "summary"))
        if not KEY.match(raw_id) or not abstract:
            continue
        pub = (e.findtext(ATOM + "published") or "")[:10]
        out.append({
            "key": f"arxiv:{raw_id}",
            "topic": topic_id,
            "source": "arXiv",
            "source_detail": "arXiv",
            "title": flat(e.findtext(ATOM + "title")),
            "abstract": abstract,
            "link": f"https://arxiv.org/abs/{raw_id}",
            "published": pub,
        })
    return out


def curl(url):
    p = subprocess.run(
        ["curl", "-sSLf", "--max-time", str(TIMEOUT), "-A", UA,
         "-H", "Accept: " + HEADERS["Accept"], url],
        capture_output=True,
    )
    if p.returncode:
        raise OSError(f"curl exit {p.returncode}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def fetch_xml(expr, now, window_days=7):
    url = API + "?" + urllib.parse.urlencode({
        "search_query": search_query(expr, now, window_days),
        "max_results": MAX_RESULTS,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    })
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code != 406:
            raise
        print("arxiv: 406 from urllib, retrying via curl", file=sys.stderr)
        return curl(url)


def fetch_lane(cfg, now, candidates_dir="candidates", pause=3.0):
    """Fetch arXiv candidates for every topic with an arxiv source. Returns (items, notes)."""
    window_days = cfg["settings"]["window_days"]
    arxiv_topics = [t for t in cfg["topics"] if "arxiv" in t["sources"]]
    if not arxiv_topics:
        return [], []

    items, errors = [], []
    for idx, t in enumerate(arxiv_topics):
        if idx > 0 and pause > 0:
            time.sleep(pause)
        expr = t["sources"]["arxiv"]["query"]
        try:
            got = parse(fetch_xml(expr, now, window_days), t["id"])
            items.extend(got)
        except (OSError, ET.ParseError) as e:
            errors.append(f"{t['id']}: {e.__class__.__name__}: {e}")

    notes = []
    if not items:
        d = dead_days(candidates_dir, "arXiv")
        reason = "; ".join(errors) if errors else "returned nothing usable"
        suffix = f" — {d + 1} days running with no arXiv candidates" if d else ""
        notes.append(f"arXiv lane degraded: {reason}{suffix}")
    elif errors:
        notes.append(f"arXiv partial error ({'; '.join(errors)})")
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
    print(f"arxiv: {len(items)} candidates", file=sys.stderr)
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
