#!/usr/bin/env python3
"""Render index.html (two lists per topic: Newest + Best) and feed.xml.

Stdlib only, no JS on the page. Reads config.yaml, tape/*.json (v2 multi-topic or legacy v1),
and best/<topic_id>.json.
"""
import argparse, datetime, email.utils, glob, html, json, os, sys

from config import load_config
from lane import configured_lanes, missing

FEED_DAYS = 30

CSS = """\
:root { color-scheme: light dark;
        --bg:#faf9f7; --fg:#16150f; --dim:#6f6c61; --rule:#e2ded4;
        --card:#f3f1eb; --accent:#1f5e3b; --accent-bg:#e5f2ea; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#12110f; --fg:#eae7dd; --dim:#8f8b7d; --rule:#2a2823;
          --card:#1a1916; --accent:#7cd4a0; --accent-bg:#16291f; }
}
* { box-sizing: border-box; }
body { margin: 0 auto; background:var(--bg); color:var(--fg);
       font: 14.5px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace;
       max-width: 72rem; padding: 2.75rem 1.4rem 6rem; }
a { color: inherit; }
.head { display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:.5rem;
        border-bottom:2px solid var(--fg); padding-bottom:.45rem; margin-bottom:.3rem; }
.head b { font-weight:700; letter-spacing:.14em; text-transform:uppercase; font-size:.82rem; }
.head span { color:var(--dim); font-size:.78rem; }
.meta { color:var(--dim); font-size:.78rem; padding:.4rem 0 1rem; }
.nav { display:flex; flex-wrap:wrap; gap:.5rem .9rem; padding:.65rem 0 1.4rem;
       border-bottom:1px solid var(--rule); margin-bottom:2.2rem; font-size:.78rem; }
.nav a { text-decoration:none; color:var(--dim); padding:.2rem .5rem; background:var(--card);
         border:1px solid var(--rule); }
.nav a:hover { color:var(--fg); border-color:var(--fg); }
.topic { margin-bottom: 3.2rem; padding-bottom: 2.2rem; border-bottom: 2px solid var(--rule); }
.topic:last-of-type { border-bottom: 1px solid var(--rule); margin-bottom: 1.5rem; }
.topic-head { display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap;
              gap:.5rem; margin-bottom:.35rem; }
.topic-head h2 { margin:0; font-size:1.05rem; letter-spacing:.02em; }
.topic-head .idx { color:var(--dim); margin-right:.45rem; font-weight:400; }
.topic-head .tmeta { color:var(--dim); font-size:.76rem; }
.topic-desc { margin:0 0 1.3rem; color:var(--dim); font-size:.8rem; max-width:60rem; }
.cols { display:grid; grid-template-columns: 1fr 1fr; gap: 2.5rem; align-items:start; }
@media (max-width: 54rem) { .cols { grid-template-columns: 1fr; gap: 1.8rem; } }
.col-head { display:flex; justify-content:space-between; align-items:baseline;
            border-bottom:1px solid var(--fg); padding-bottom:.35rem; margin-bottom:.25rem; }
.col-head h3 { margin:0; font-size:.76rem; letter-spacing:.14em; text-transform:uppercase; }
.col-head span { color:var(--dim); font-size:.74rem; }
.row { display:grid; grid-template-columns:1.85rem 1fr; gap:.75rem;
       padding:.85rem 0; border-bottom:1px solid var(--rule); }
.n { color:var(--dim); font-size:.76rem; padding-top:.15rem; }
.claim { margin:0 0 .32rem; }
.src { color:var(--dim); font-size:.8rem; }
.ttl { display:block; font-size:.8rem; color:var(--dim); text-decoration:none; }
.ttl:hover { color:var(--fg); text-decoration:underline; }
.badge { display:inline-block; font-size:.68rem; letter-spacing:.06em; text-transform:uppercase;
         color:var(--accent); background:var(--accent-bg); padding:.05rem .38rem;
         margin-left:.4rem; vertical-align:1px; }
.quiet { color:var(--dim); font-size:.8rem; padding:1rem 0 .25rem; margin:0; }
.foot { color:var(--dim); font-size:.78rem; padding-top:1.25rem; display:flex; flex-wrap:wrap; gap:1.1rem; }
.foot a { text-decoration:none; }
.foot a:hover { color:var(--fg); text-decoration:underline; }
"""


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_tapes(tape_dir):
    return [load_json(p) for p in sorted(glob.glob(os.path.join(tape_dir, "*.json")), reverse=True)]


def load_best_map(best_dir, cfg):
    out = {}
    for t in cfg["topics"]:
        path = os.path.join(best_dir, f"{t['id']}.json")
        if os.path.exists(path):
            out[t["id"]] = load_json(path)
        else:
            out[t["id"]] = {"topic_id": t["id"], "topic_name": t["name"], "updated": "", "items": []}
    return out


def long_date(iso):
    d = datetime.date.fromisoformat(iso)
    return f"{d:%A} {d.day} {d:%B %Y}"


def provenance(tape, cfg):
    lanes = tape.get("lanes")
    if lanes is None:
        return "arXiv + SSRN"
    expected = tape.get("expected_lanes") or configured_lanes(cfg)
    down = missing(tape, expected=expected)
    active = " + ".join(lanes) if lanes else "no lane"
    if not down:
        return active
    return f"{active} · none from {', '.join(down)}"


def _render_rows(items, promoted_keys=None, highlight_date=None):
    e = html.escape
    promoted_keys = promoted_keys or set()
    rows = []
    for n, it in enumerate(items, 1):
        src = it.get("source_detail") or it.get("source") or ""
        prefix = f'<span class="src">{e(src)} —</span> ' if src else ""
        badge = ""
        if it.get("key") in promoted_keys:
            badge = '<span class="badge">★ promoted</span>'
        elif highlight_date and it.get("added") == highlight_date:
            badge = '<span class="badge">★ new</span>'
        elif it.get("pinned"):
            badge = '<span class="badge">pinned</span>'
        rows.append(
            f'<div class="row">\n'
            f'  <div class="n">{n:02d}</div>\n'
            f'  <div>\n'
            f'    <p class="claim">{prefix}{e(it["claim"])}{badge}</p>\n'
            f'    <a class="ttl" href="{e(it["link"], quote=True)}">{e(it["title"])}</a>\n'
            f'  </div>\n'
            f'</div>'
        )
    return "\n".join(rows)


def _topic_tape_map(tape, cfg):
    """Map configured topic_id -> topic tape dict (handles both v2 and legacy v1 tapes)."""
    if tape.get("version") == 2 or "topics" in tape:
        return {t["id"]: t for t in tape.get("topics") or []}
    # Legacy v1 tape: no per-topic newest yet; show empty newest until first v2 daily run
    return {
        t["id"]: {"id": t["id"], "name": t["name"], "description": t["description"],
                  "scanned": 0, "newest": [], "best_updated": []}
        for t in cfg["topics"]
    }


def page(tape, best_map, cfg):
    e = html.escape
    site = cfg["settings"]["site_url"].rstrip("/") + "/"
    repo = cfg["settings"]["repo"]
    archive_url = f"https://github.com/{repo}/tree/main/tape"
    best_url = f"https://github.com/{repo}/tree/main/best"
    config_url = f"https://github.com/{repo}/blob/main/config.yaml"
    by_email = "https://feedrabbit.com/subscriptions/new?url=" + site + "feed.xml"

    tmap = _topic_tape_map(tape, cfg)
    total_newest = sum(len((tmap.get(t["id"]) or {}).get("newest") or []) for t in cfg["topics"])

    nav_links = []
    sections = []
    for idx, t in enumerate(cfg["topics"], 1):
        tid = t["id"]
        tt = tmap.get(tid) or {"scanned": 0, "newest": [], "best_updated": []}
        newest = tt.get("newest") or []
        best_data = best_map.get(tid) or {"items": [], "updated": ""}
        best_items = best_data.get("items") or []
        promoted_keys = {u["promoted"] for u in (tt.get("best_updated") or []) if u.get("promoted")}

        nav_links.append(
            f'<a href="#{e(tid)}">{idx:02d} {e(t["name"])} ({len(newest)} new · {len(best_items)} best)</a>'
        )

        newest_html = _render_rows(newest, promoted_keys=promoted_keys)
        if not newest:
            newest_html = '<p class="quiet">Nothing new cleared the bar today.</p>'
        elif len(newest) < t["newest_cap"]:
            newest_html += '\n<p class="quiet">Nothing else cleared the bar today.</p>'

        # Highlight newly promoted items in Best only on the day they were promoted via best_updated
        best_html = _render_rows(best_items, highlight_date=tape["date"] if promoted_keys else None)
        if not best_items:
            best_html = '<p class="quiet">Canon not seeded yet — high-scoring finds will promote here.</p>'

        tmeta = f'{len(newest)} new of {tt.get("scanned", 0)} scanned · {len(best_items)}/{t["best_cap"]} best'
        sections.append(f"""<section class="topic" id="{e(tid)}">
  <div class="topic-head">
    <h2><span class="idx">{idx:02d}</span>{e(t["name"])}</h2>
    <span class="tmeta">{e(tmeta)}</span>
  </div>
  <p class="topic-desc">{e(t["description"])}</p>
  <div class="cols">
    <div class="col">
      <div class="col-head"><h3>Newest</h3><span>daily · cap {t["newest_cap"]}</span></div>
      {newest_html}
    </div>
    <div class="col">
      <div class="col-head"><h3>Best</h3><span>evergreen canon · {len(best_items)}/{t["best_cap"]}</span></div>
      {best_html}
    </div>
  </div>
</section>""")

    meta_line = (
        f'{total_newest} newest across {len(cfg["topics"])} topics · '
        f'{tape.get("scanned", 0)} scanned · {provenance(tape, cfg)}'
    )
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Tape — {e(tape["date"])}</title>
<link rel="alternate" type="application/rss+xml" title="Research Tape" href="feed.xml">
<style>
{CSS}</style>
<div class="head"><b>Research Tape</b><span>{e(long_date(tape["date"]))}</span></div>
<div class="meta">{e(meta_line)}</div>
<nav class="nav" aria-label="Topics">{"".join(nav_links)}</nav>
{"".join(sections)}
<div class="foot"><a href="{e(archive_url, quote=True)}">archive</a><a href="{e(best_url, quote=True)}">best canon</a><a href="{e(config_url, quote=True)}">config.yaml</a><a href="feed.xml">rss</a><a href="{e(by_email, quote=True)}">email</a></div>
</html>
"""


def _iter_feed_items(tapes_list):
    """Yield (date, topic_name, item) across both v2 and legacy v1 tapes."""
    for t in tapes_list[:FEED_DAYS]:
        day = t["date"]
        if t.get("version") == 2 or "topics" in t:
            for tp in t.get("topics") or []:
                tname = tp.get("name") or tp.get("id") or ""
                for it in tp.get("newest") or []:
                    yield day, tname, it
        else:
            for it in t.get("items") or []:
                yield day, "", it


def feed(all_tapes, cfg):
    e = html.escape
    site = cfg["settings"]["site_url"].rstrip("/") + "/"

    def pub(iso):
        d = datetime.date.fromisoformat(iso)
        return email.utils.format_datetime(
            datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
        )

    items_xml = []
    for day, tname, it in _iter_feed_items(all_tapes):
        title = f"[{tname}] {it['title']}" if tname else it["title"]
        src = it.get("source_detail") or it.get("source") or ""
        desc = f"{src} — {it['claim']}" if src else it["claim"]
        cat = f"\n    <category>{e(tname)}</category>" if tname else ""
        items_xml.append(
            f"  <item>\n"
            f"    <title>{e(title)}</title>\n"
            f"    <link>{e(it['link'])}</link>\n"
            f"    <description>{e(desc)}</description>{cat}\n"
            f"    <pubDate>{pub(day)}</pubDate>\n"
            f"    <guid isPermaLink=\"false\">{e(it['key'])}</guid>\n"
            f"  </item>"
        )

    topics_desc = ", ".join(t["name"] for t in cfg["topics"])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Research Tape</title>
  <link>{e(site)}</link>
  <description>Daily newest and best research tape across: {e(topics_desc)}.</description>
  <language>en</language>
{chr(10).join(items_xml)}
</channel>
</rss>
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--tape-dir", default="tape")
    p.add_argument("--best-dir", default="best")
    p.add_argument("--out", default=".")
    a = p.parse_args()

    cfg = load_config(a.config)
    all_tapes = load_tapes(a.tape_dir)
    if not all_tapes:
        sys.exit(f"no tape files in {a.tape_dir}/ — writing nothing")
    best_map = load_best_map(a.best_dir, cfg)

    for name, text in (("index.html", page(all_tapes[0], best_map, cfg)),
                       ("feed.xml", feed(all_tapes, cfg))):
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"rendered {all_tapes[0]['date']}: {len(cfg['topics'])} topics, "
          f"feed over {min(len(all_tapes), FEED_DAYS)} tapes")


if __name__ == "__main__":
    main()
