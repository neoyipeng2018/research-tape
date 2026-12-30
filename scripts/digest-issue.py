#!/usr/bin/env python3
"""Render the daily GitHub Issue digest body (Newest + Best per topic, no vote checkboxes).

GitHub mails an opened issue to watchers of the repo, so this issue is both the morning
email delivery and the daily heartbeat/status surface.
"""
import argparse, json, os, sys

from config import load_config


def _md_link(title, link):
    safe_title = title.replace("[", r"\[").replace("]", r"\]")
    safe_link = link.replace(")", "%29")
    return f"[{safe_title}]({safe_link})"


def load_best_map(best_dir, cfg):
    out = {}
    for t in cfg["topics"]:
        path = os.path.join(best_dir, f"{t['id']}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                out[t["id"]] = json.load(f)
        else:
            out[t["id"]] = {"topic_id": t["id"], "topic_name": t["name"], "updated": "", "items": []}
    return out


def body(tape, best_map, cfg, notes):
    site = cfg["settings"]["site_url"].rstrip("/") + "/"
    tmap = {t["id"]: t for t in (tape.get("topics") or [])}
    total_newest = sum(len((tmap.get(t["id"]) or {}).get("newest") or []) for t in cfg["topics"])
    lanes = " + ".join(tape.get("lanes") or []) or "none"

    out = [
        f"# Research Tape — {tape['date']}",
        "",
        f"**{total_newest} newest** across {len(cfg['topics'])} topics "
        f"({tape.get('scanned', 0)} scanned · {lanes}) · [Read on web]({site})",
        "",
    ]

    for idx, t in enumerate(cfg["topics"], 1):
        tid = t["id"]
        tt = tmap.get(tid) or {"scanned": 0, "newest": [], "best_updated": []}
        newest = tt.get("newest") or []
        best_items = (best_map.get(tid) or {}).get("items") or []
        updates = tt.get("best_updated") or []
        promoted_keys = {u["promoted"] for u in updates if u.get("promoted")}

        out += [f"---", "", f"## {idx}. {t['name']}", ""]

        out += [f"### Newest ({len(newest)} of {tt.get('scanned', 0)} scanned)", ""]
        if not newest:
            out += ["*Nothing new cleared the bar today.*", ""]
        else:
            for n, it in enumerate(newest, 1):
                src = it.get("source_detail") or it.get("source") or ""
                star = " — **★ promoted to Best**" if it["key"] in promoted_keys else ""
                out += [
                    f"{n}. **{it['claim']}**{star}",
                    f"   {_md_link(it['title'], it['link'])} *({src})*",
                ]
            out.append("")

        out += [f"### Best ({len(best_items)}/{t['best_cap']} evergreen canon)", ""]
        if updates:
            for u in updates:
                if u.get("displaced"):
                    out.append(f"> ★ Promoted `{u['promoted']}` (displaced `{u['displaced']}`): {u['reason']}")
                else:
                    out.append(f"> ★ Promoted `{u['promoted']}`: {u['reason']}")
            out.append("")
        if not best_items:
            out += ["*Canon empty — high-scoring finds will promote here automatically.*", ""]
        else:
            for n, it in enumerate(best_items, 1):
                src = it.get("source_detail") or it.get("source") or ""
                tag = " `★ NEW`" if it["key"] in promoted_keys else ""
                out += [
                    f"{n}. {it['claim']}{tag}",
                    f"   {_md_link(it['title'], it['link'])} *({src})*",
                ]
            out.append("")

    if notes:
        out += ["---", "", "**Run notes**", ""]
        for note in notes:
            out.append(f"- {note}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tape", required=True, help="tape/YYYY-MM-DD.json")
    p.add_argument("--best-dir", default="best")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--notes", help="status lines to append, one per line; missing is fine")
    a = p.parse_args()

    cfg = load_config(a.config)
    with open(a.tape, encoding="utf-8") as f:
        tape = json.load(f)
    best_map = load_best_map(a.best_dir, cfg)
    notes = []
    if a.notes:
        try:
            with open(a.notes, encoding="utf-8") as f:
                notes = [l.strip() for l in f if l.strip()]
        except FileNotFoundError:
            pass
    text = body(tape, best_map, cfg, notes)
    print(f"digest issue: {len(cfg['topics'])} topics, {len(notes)} note(s)", file=sys.stderr)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
