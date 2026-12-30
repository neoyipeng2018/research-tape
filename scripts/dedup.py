#!/usr/bin/env python3
"""Identity and deduplication, applied once per topic before judging.

Handles both legacy v1 tapes (`items: [...]`) and v2 multi-topic tapes (`topics: [{id, newest}]`),
plus `best/<topic>.json` so evergreen canon items are not re-surfaced as Newest.

Drops, in order:
1. Exact normalized key or canonical URL present in any historical tape (or that topic's Best list).
2. Same-day duplicates within a topic (canonical URL match or abstract Jaccard > 0.35),
   preferring higher-fidelity primary sources (arXiv > OpenAlex > SSRN > GitHub > RSS > HN).
3. Trailing 30-day candidates collisions (exact key, canonical URL, or abstract Jaccard > 0.35).
"""
import argparse, collections, datetime, glob, itertools, json, os, re, sys, urllib.parse

THRESHOLD = 0.35
WINDOW_DAYS = 30
TOKEN = re.compile(r"[a-z]{4,}")
DATED = re.compile(r"(\d{4}-\d{2}-\d{2})\.json\Z")
SOURCE_RANK = {"arXiv": 0, "OpenAlex": 1, "SSRN": 2, "GitHub": 3, "RSS": 4, "HN": 5}
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "ref", "source", "fbclid", "gclid", "mc_cid", "mc_eid",
}


def norm_key(key):
    """Normalize keys across v1 (bare '2612.12345' / '10.2139/...') and v2 ('arxiv:...')."""
    k = (key or "").strip().lower()
    for prefix in ("arxiv:", "ssrn:"):
        if k.startswith(prefix):
            k = k[len(prefix):]
    return re.sub(r"v\d+$", "", k)


def canon_url(link):
    """Canonical URL for cross-source deduplication (ignores scheme, www, trailing slash, utm)."""
    raw = (link or "").strip()
    if not raw:
        return ""
    try:
        p = urllib.parse.urlparse(raw)
    except ValueError:
        return raw.lower()
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"v\d+$", "", p.path.rstrip("/")) if host == "arxiv.org" else p.path.rstrip("/")
    qs = urllib.parse.parse_qsl(p.query, keep_blank_values=False)
    qs = [(k, v) for k, v in qs if k.lower() not in TRACKING_PARAMS]
    qs.sort()
    query = urllib.parse.urlencode(qs)
    return f"{host}{path}" + (f"?{query}" if query else "")


def fp(item):
    """Fingerprint of 4+ char lowercase tokens in abstract (or title+abstract if short)."""
    text = (item.get("abstract") or "").lower()
    tokens = set(TOKEN.findall(text))
    if len(tokens) < 8:
        tokens |= set(TOKEN.findall((item.get("title") or "").lower()))
    return tokens


def same(a, b):
    """Jaccard overlap above threshold; require at least 6 tokens to avoid short-snippet collisions."""
    return len(a) >= 6 and len(b) >= 6 and len(a & b) / len(a | b) > THRESHOLD


def loser(a, b):
    """Primary literature beats secondary aggregators; same source keeps the lower key."""
    return max(
        (a, b),
        key=lambda c: (SOURCE_RANK.get(c.get("source"), 99), c["key"]),
    )["key"]


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        sys.exit(f"{path}: {e}")


def published_index(tape_dir):
    """Every normalized key and canonical URL ever published across v1 and v2 tapes."""
    keys, urls = set(), set()
    for path in glob.glob(os.path.join(tape_dir, "*.json")):
        data = load_json(path)
        items = list(data.get("items") or [])
        for t in data.get("topics") or []:
            items.extend(t.get("newest") or [])
        for it in items:
            if it.get("key"):
                keys.add(norm_key(it["key"]))
            if it.get("link"):
                urls.add(canon_url(it["link"]))
    return keys, urls


def best_index(best_dir):
    """Per-topic normalized keys and canonical URLs already in best/<topic>.json."""
    by_topic = collections.defaultdict(lambda: (set(), set()))
    if not best_dir or not os.path.isdir(best_dir):
        return by_topic
    for path in glob.glob(os.path.join(best_dir, "*.json")):
        data = load_json(path)
        tid = data.get("topic_id") or os.path.splitext(os.path.basename(path))[0]
        keys, urls = by_topic[tid]
        for it in data.get("items") or []:
            if it.get("key"):
                keys.add(norm_key(it["key"]))
            if it.get("link"):
                urls.add(canon_url(it["link"]))
    return by_topic


def prior_candidates(candidates_dir, day):
    """Prior 30 days of candidates, excluding today so reruns are idempotent."""
    out = []
    if not os.path.isdir(candidates_dir):
        return out
    for path in sorted(glob.glob(os.path.join(candidates_dir, "*.json"))):
        m = DATED.search(os.path.basename(path))
        if not m:
            continue
        d = datetime.date.fromisoformat(m.group(1))
        if day - datetime.timedelta(days=WINDOW_DAYS) <= d < day:
            rows = load_json(path)
            if isinstance(rows, list):
                out.extend(rows)
    return out


def dedup_topic(candidates, pub_keys, pub_urls, seen):
    """Deduplicate candidates within a single topic."""
    kept = {}
    for c in candidates:
        nk = norm_key(c["key"])
        cu = canon_url(c.get("link"))
        if nk in pub_keys or (cu and cu in pub_urls):
            continue
        kept.setdefault(c["key"], c)

    fps = {k: fp(c) for k, c in kept.items()}
    urls = {k: canon_url(c.get("link")) for k, c in kept.items()}

    seen_keys = {norm_key(s.get("key")) for s in seen if s.get("key")}
    seen_urls = {canon_url(s.get("link")) for s in seen if s.get("link")}
    seen_fps = [fp(s) for s in seen]

    drop = set()
    for a, b in itertools.combinations(kept.values(), 2):
        ka, kb = a["key"], b["key"]
        if (urls[ka] and urls[ka] == urls[kb]) or same(fps[ka], fps[kb]):
            drop.add(loser(a, b))

    for k, c in kept.items():
        if (norm_key(k) in seen_keys
                or (urls[k] and urls[k] in seen_urls)
                or any(same(fps[k], sfp) for sfp in seen_fps)):
            drop.add(k)

    return [c for k, c in kept.items() if k not in drop]


def dedup(candidates, pub_keys, pub_urls, seen, best_by_topic=None):
    """Deduplicate candidates grouped by topic."""
    best_by_topic = best_by_topic or {}
    by_topic = collections.defaultdict(list)
    topic_order = []
    for c in candidates:
        tid = c.get("topic", "default")
        if tid not in by_topic:
            topic_order.append(tid)
        by_topic[tid].append(c)

    out = []
    for tid in topic_order:
        bkeys, burls = best_by_topic.get(tid, (set(), set()))
        topic_seen = [s for s in seen if s.get("topic") in (None, tid)]
        out.extend(dedup_topic(
            by_topic[tid],
            pub_keys | bkeys,
            pub_urls | burls,
            topic_seen,
        ))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--in", dest="src", help="today's raw fetched candidates (default stdin)")
    p.add_argument("--out", help="write deduped candidates here (default stdout)")
    p.add_argument("--tape-dir", default="tape")
    p.add_argument("--best-dir", default="best")
    p.add_argument("--candidates-dir", default="candidates")
    p.add_argument("--date", help="the day being built, YYYY-MM-DD (default today UTC)")
    a = p.parse_args()

    day = (datetime.date.fromisoformat(a.date) if a.date
           else datetime.datetime.now(datetime.timezone.utc).date())
    candidates = load_json(a.src) if a.src else json.load(sys.stdin)
    pub_keys, pub_urls = published_index(a.tape_dir)
    best_by_topic = best_index(a.best_dir)
    seen = prior_candidates(a.candidates_dir, day)

    kept = dedup(candidates, pub_keys, pub_urls, seen, best_by_topic)
    print(f"dedup: {len(kept)} candidates, {len(candidates) - len(kept)} dropped", file=sys.stderr)
    text = json.dumps(kept, indent=1, ensure_ascii=False) + "\n"
    if not a.out:
        sys.stdout.write(text)
        return
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
