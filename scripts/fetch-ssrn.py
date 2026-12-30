#!/usr/bin/env python3
"""The SSRN lane via Crossref only.

Fetches the 10.2139 prefix once for the trailing window_days window, then filters client-side
against each topic's configured primary + domain word-boundary vocabularies in config.yaml.
Never touches ssrn.com directly.
"""
import argparse, datetime, html, json, os, re, sys, urllib.parse, urllib.request

from config import load_config
from lane import dead_days

API = "https://api.crossref.org/prefixes/10.2139/works"
ROWS = 1000
MAX_PAGES = 20
TIMEOUT = 60


def words(terms):
    return re.compile(r"\b(?:" + "|".join(re.escape(t.lower()) for t in terms) + r")\b")


def clean(s):
    s = s or ""
    for _ in range(5):
        u = html.unescape(s)
        if u == s:
            break
        s = u
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", s)).strip()


def url(item):
    return ((item.get("resource") or {}).get("primary") or {}).get("URL", "")


def pub_date(item):
    created = item.get("created") or {}
    parts = (created.get("date-parts") or [[]])[0]
    if len(parts) >= 3:
        return f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}"
    dt = created.get("date-time") or ""
    return dt[:10] if len(dt) >= 10 else ""


def window(now, window_days=7):
    since = now - datetime.timedelta(days=window_days)
    return f"from-created-date:{since:%Y-%m-%d},until-created-date:{now:%Y-%m-%d}"


def fetch_page(now, cursor, window_days, mailto, repo):
    ua = f"research-tape/0.2 (https://github.com/{repo}; mailto:{mailto})"
    req = urllib.request.Request(
        API + "?" + urllib.parse.urlencode({
            "filter": window(now, window_days),
            "rows": ROWS,
            "cursor": cursor,
            "select": "DOI,title,author,abstract,resource,created,type",
            "mailto": mailto,
        }),
        headers={"User-Agent": ua},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def records(now, window_days, mailto, repo):
    cursor = "*"
    for _ in range(MAX_PAGES):
        msg = fetch_page(now, cursor, window_days, mailto, repo)["message"]
        items = msg.get("items") or []
        yield from items
        cursor = msg.get("next-cursor")
        if not cursor or len(items) < ROWS:
            return


def match_topics(item, topic_matchers):
    """Return candidate records for every topic matched by this Crossref SSRN record."""
    doi = item.get("DOI", "")
    title = clean((item.get("title") or [""])[0])
    abstract = clean(item.get("abstract"))
    link = url(item)
    if not (doi and title and abstract and link.startswith("https://www.ssrn.com/")):
        return []
    lt, la = title.lower(), abstract.lower()
    pub = pub_date(item)
    out = []
    for tid, primary_re, domain_re in topic_matchers:
        if domain_re.search(lt) and (primary_re.search(lt) or primary_re.search(la)):
            out.append({
                "key": f"ssrn:{doi}",
                "topic": tid,
                "source": "SSRN",
                "source_detail": "SSRN",
                "title": title,
                "abstract": abstract,
                "link": link,
                "published": pub,
            })
    return out


def fetch_lane(cfg, now, candidates_dir="candidates"):
    """Fetch SSRN candidates across all topics with an ssrn source. Returns (items, notes)."""
    ssrn_topics = [t for t in cfg["topics"] if "ssrn" in t["sources"]]
    if not ssrn_topics:
        return [], []

    matchers = [
        (t["id"], words(t["sources"]["ssrn"]["primary"]), words(t["sources"]["ssrn"]["domain"]))
        for t in ssrn_topics
    ]
    window_days = cfg["settings"]["window_days"]
    mailto = os.environ.get("CROSSREF_MAILTO", cfg["settings"]["mailto"])
    repo = cfg["settings"]["repo"]

    try:
        items = []
        for rec in records(now, window_days, mailto, repo):
            items.extend(match_topics(rec, matchers))
    except (OSError, ValueError, KeyError) as e:
        note = f"SSRN lane unreachable via Crossref: {e.__class__.__name__}: {e}"
    else:
        if items:
            return items, []
        note = "SSRN lane returned nothing usable via Crossref"
    d = dead_days(candidates_dir, "SSRN")
    suffix = f" — {d + 1} days running with no SSRN candidates" if d else ""
    return [], [note + suffix]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--out", help="write JSON array here (default stdout)")
    p.add_argument("--notes", help="append status notes here")
    p.add_argument("--candidates", default="candidates")
    a = p.parse_args()

    cfg = load_config(a.config)
    items, notes = fetch_lane(cfg, datetime.datetime.now(datetime.timezone.utc), a.candidates)
    print(f"ssrn: {len(items)} candidates", file=sys.stderr)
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
