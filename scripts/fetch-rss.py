#!/usr/bin/env python3
"""The RSS / Atom lane: Substacks, engineering blogs, Reddit RSS, forums, and X/RSS bridges.

Pure stdlib XML parsing supporting RSS 2.0, Atom 1.0, and RDF/RSS 1.0.
Deduplicates network fetches when multiple topics share the same feed URL, filters entries
to the trailing window_days (plus optional per-feed keyword filters), and degrades cleanly
per feed so one dead blog never blocks the rest.
"""
import argparse, datetime, email.utils, hashlib, html, json, os, re, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

from config import load_config

TIMEOUT = 30
MAX_PER_FEED = 15


def strip_html(s):
    s = s or ""
    for _ in range(3):
        u = html.unescape(s)
        if u == s:
            break
        s = u
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", s)).strip()


def local_tag(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def child_text(elem, *names):
    for ch in elem:
        if local_tag(ch.tag) in names and ch.text and ch.text.strip():
            return ch.text.strip()
    return ""


def parse_date(raw):
    """Parse RFC 2822 or ISO-8601 date strings into a UTC datetime, or None."""
    if not raw:
        return None
    s = raw.strip()
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except ValueError:
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        d = datetime.date.fromisoformat(m.group(1))
        return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
    return None


def entry_link(elem):
    """Extract canonical link from an RSS <item> or Atom <entry>."""
    fallback = ""
    for ch in elem:
        if local_tag(ch.tag) != "link":
            continue
        href = (ch.attrib.get("href") or "").strip()
        rel = (ch.attrib.get("rel") or "alternate").strip().lower()
        if href:
            if rel == "alternate":
                return href
            if not fallback:
                fallback = href
        elif ch.text and ch.text.strip():
            return ch.text.strip()
    return fallback


def parse_feed(xml_bytes, feed_name, feed_url):
    """Parse RSS 2.0 / Atom / RDF XML into raw entry dicts."""
    root = ET.fromstring(xml_bytes)
    rtag = local_tag(root.tag)
    entries = []

    if rtag == "feed":
        site_title = feed_name or strip_html(child_text(root, "title")) or feed_url
        nodes = [ch for ch in root if local_tag(ch.tag) == "entry"]
    else:
        channel = next((ch for ch in root if local_tag(ch.tag) == "channel"), root)
        site_title = feed_name or strip_html(child_text(channel, "title")) or feed_url
        nodes = [ch for ch in channel if local_tag(ch.tag) == "item"]
        if not nodes:
            nodes = [ch for ch in root if local_tag(ch.tag) == "item"]

    for node in nodes[:MAX_PER_FEED]:
        title = strip_html(child_text(node, "title"))
        link = entry_link(node)
        summary = strip_html(
            child_text(node, "summary", "description", "encoded", "content")
        )
        raw_date = child_text(node, "published", "pubdate", "updated", "date")
        dt = parse_date(raw_date)
        if not (title and link):
            continue
        if not summary:
            summary = f"Post on {site_title}: {title}"
        entries.append({
            "feed_name": site_title,
            "title": title,
            "link": link,
            "abstract": summary[:1000],
            "dt": dt,
            "published": dt.strftime("%Y-%m-%d") if dt else "",
        })
    return entries


def canonical_key(link):
    h = hashlib.sha1(link.strip().encode("utf-8")).hexdigest()[:12]
    return f"rss:{h}"


def fetch_url(url, repo):
    headers = {
        "User-Agent": f"research-tape/0.2 (https://github.com/{repo})",
        "Accept": "application/atom+xml,application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def matches_keywords(entry, keywords):
    if not keywords:
        return True
    hay = f"{entry['title']} {entry['abstract']}".lower()
    return any(kw.lower() in hay for kw in keywords)


def fetch_lane(cfg, now, candidates_dir="candidates"):
    rss_topics = [t for t in cfg["topics"] if "rss" in t["sources"]]
    if not rss_topics:
        return [], []

    window_days = cfg["settings"]["window_days"]
    cutoff = now - datetime.timedelta(days=max(window_days, 10))
    repo = cfg["settings"]["repo"]

    # Fetch each unique feed URL once
    cache = {}
    errors = []
    for t in rss_topics:
        for feed in t["sources"]["rss"]:
            url = feed["url"]
            if url in cache:
                continue
            try:
                raw = fetch_url(url, repo)
                cache[url] = parse_feed(raw, feed["name"], url)
            except (OSError, ET.ParseError, ValueError) as e:
                cache[url] = []
                label = feed["name"] or url
                errors.append(f"{label}: {e.__class__.__name__}")

    items, seen = [], set()
    for t in rss_topics:
        for feed in t["sources"]["rss"]:
            for e in cache.get(feed["url"], []):
                if e["dt"] is not None and e["dt"] < cutoff:
                    continue
                if not matches_keywords(e, feed["keywords"]):
                    continue
                key = canonical_key(e["link"])
                pair = (t["id"], key)
                if pair in seen:
                    continue
                seen.add(pair)
                label = feed["name"] or e["feed_name"]
                items.append({
                    "key": key,
                    "topic": t["id"],
                    "source": "RSS",
                    "source_detail": label,
                    "title": e["title"],
                    "abstract": e["abstract"],
                    "link": e["link"],
                    "published": e["published"],
                })

    notes = []
    if errors:
        notes.append(f"RSS feed error(s) ({len(errors)}): {'; '.join(errors[:4])}")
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
    print(f"rss: {len(items)} candidates", file=sys.stderr)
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
