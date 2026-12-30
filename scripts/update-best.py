#!/usr/bin/env python3
"""Pass 3 — evolve each topic's evergreen Best list (`best/<topic_id>.json`).

Runs under the same judge as Pass 1 & Pass 2 (ADR-0002).
Only invokes the judge for topics that have today's Newest items clearing `best_threshold`
(default 8). When a topic's Best list has open slots (< best_cap), worthy challengers can fill
them; when full, a challenger must displace a specific non-pinned item by being clearly higher
leverage, more seminal, or more reusable for the reader's projects.

Updates `best/<topic_id>.json` and records `best_updated` on the topic inside `tape/<day>.json`.
"""
import argparse, json, os, sys

from config import load_config
from dedup import canon_url, norm_key
from triage import Fatal, Retry, payload, run

SYSTEM = "You are a research-tape canon curator. Return only the requested structured output."

PROMPT = """You maintain the evergreen "Best" reference canon for one research topic.
This list holds at most {best_cap} foundational or highest-leverage works (papers, blogs,
code repos, benchmarks, essays) that give the reader enduring clues for progressing their projects.

TOPIC: {topic_name}
FOCUS: {topic_description}

CURRENT BEST LIST ({current_count} of {best_cap} slots used; {open_slots} open slot(s)):
{current_list}

TODAY'S HIGH-SCORING CHALLENGERS (score >= {best_threshold}):
{challengers}

Rules:
- Be conservative. The Best list is a high-bar evergreen canon, NOT a copy of today's news.
- Return an empty `promotions` list if none of today's challengers truly earn an evergreen spot.
- If open slots remain (> 0), you may promote a truly evergreen challenger with `"displace_key": null`
  (up to {open_slots} open-slot promotion(s)).
- Once full, a challenger may ONLY be promoted by naming a specific NON-PINNED `displace_key` from
  the current Best list that it strictly beats on enduring practical leverage, insight, or reusability.
- NEVER displace an item marked [PINNED].
- Each challenger may be promoted at most once; each displaced key may be displaced at most once.
- Keep `reason` under 20 words, stating plainly why this challenger belongs in the Best canon.

Return JSON and nothing else:
{{"promotions": [{{"challenger_id": <int>, "displace_key": "<existing key or null>", "reason": "<max 20 words>"}}]}}
"""


def load_best(best_dir, topic):
    path = os.path.join(best_dir, f"{topic['id']}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("topic_id", topic["id"])
        data["topic_name"] = topic["name"]
        data.setdefault("items", [])
        return data, path
    return {
        "topic_id": topic["id"],
        "topic_name": topic["name"],
        "updated": "",
        "items": [],
    }, path


def eligible_challengers(topic_tape, best_items, best_threshold):
    existing_keys = {norm_key(it["key"]) for it in best_items}
    existing_urls = {canon_url(it.get("link")) for it in best_items if it.get("link")}
    out = []
    for it in topic_tape.get("newest") or []:
        if it.get("score", 0) < best_threshold:
            continue
        if norm_key(it["key"]) in existing_keys:
            continue
        cu = canon_url(it.get("link"))
        if cu and cu in existing_urls:
            continue
        out.append(it)
    return out


def build_prompt(topic, best_items, challengers, best_threshold):
    cap = topic["best_cap"]
    open_slots = max(0, cap - len(best_items))
    if best_items:
        cur_lines = []
        for idx, it in enumerate(best_items, 1):
            pin = " [PINNED]" if it.get("pinned") else ""
            src = it.get("source_detail") or it.get("source") or "Web"
            cur_lines.append(
                f"{idx}. key={it['key']}{pin} ({src}) {it['title']}\n   Claim: {it['claim']}"
            )
        current_list = "\n".join(cur_lines)
    else:
        current_list = "(empty — no items yet)"

    chal_lines = []
    for idx, it in enumerate(challengers, 1):
        src = it.get("source_detail") or it.get("source") or "Web"
        chal_lines.append(
            f"[{idx}] score={it['score']} ({src}) {it['title']}\n   Claim: {it['claim']}"
        )
    return PROMPT.format(
        best_cap=cap,
        topic_name=topic["name"],
        topic_description=topic["description"],
        current_count=len(best_items),
        open_slots=open_slots,
        current_list=current_list,
        best_threshold=best_threshold,
        challengers="\n".join(chal_lines),
    )


def parse_promotions(proc, challengers, best_items, cap):
    got = payload(proc, "promotions")
    valid_cids = set(range(1, len(challengers) + 1))
    by_key = {it["key"]: it for it in best_items}
    open_slots = max(0, cap - len(best_items))

    used_cids, used_displaced = set(), set()
    open_used = 0
    out = []
    for entry in got:
        if not isinstance(entry, dict):
            raise Retry(f"MALFORMED_OUTPUT: promotion is not an object: {entry!r}")
        cid = entry.get("challenger_id")
        disp = entry.get("displace_key")
        reason = " ".join(str(entry.get("reason") or "").split())
        if not isinstance(cid, int) or cid not in valid_cids or cid in used_cids:
            raise Retry(f"MALFORMED_OUTPUT: invalid or duplicate challenger_id {cid!r}")
        if not reason:
            raise Retry(f"MALFORMED_OUTPUT: missing reason for challenger {cid}")
        if disp in (None, ""):
            if open_used >= open_slots:
                raise Retry(f"MALFORMED_OUTPUT: no open slots left for null displace_key (cid={cid})")
            open_used += 1
            disp = None
        else:
            if not isinstance(disp, str) or disp not in by_key:
                raise Retry(f"MALFORMED_OUTPUT: unknown displace_key {disp!r}")
            if by_key[disp].get("pinned"):
                raise Retry(f"MALFORMED_OUTPUT: attempted to displace pinned key {disp!r}")
            if disp in used_displaced:
                raise Retry(f"MALFORMED_OUTPUT: duplicate displace_key {disp!r}")
            used_displaced.add(disp)
        used_cids.add(cid)
        out.append({"challenger_id": cid, "displace_key": disp, "reason": reason})
    return out


def apply_promotions(best_data, challengers, promotions, day, cap):
    """Apply validated promotions to best_data in-place and return summary records."""
    items = list(best_data.get("items") or [])
    updates = []
    for pr in promotions:
        chal = challengers[pr["challenger_id"] - 1]
        disp = pr["displace_key"]
        new_entry = {
            "key": chal["key"],
            "source": chal["source"],
            "source_detail": chal.get("source_detail") or chal["source"],
            "title": chal["title"],
            "link": chal["link"],
            "claim": chal["claim"],
            "added": day,
            "pinned": False,
        }
        if disp is not None:
            items = [it for it in items if it["key"] != disp]
        # Place newly promoted items right after pinned items (or at top) so readers notice them
        insert_at = 0
        while insert_at < len(items) and items[insert_at].get("pinned"):
            insert_at += 1
        items.insert(insert_at, new_entry)
        updates.append({
            "promoted": chal["key"],
            "promoted_title": chal["title"],
            "displaced": disp,
            "reason": pr["reason"],
        })
    best_data["items"] = items[:cap]
    if updates:
        best_data["updated"] = day
    return updates


def update_all(tape, cfg, best_dir, schema):
    best_threshold = cfg["settings"]["best_threshold"]
    day = tape["date"]
    topic_cfg = {t["id"]: t for t in cfg["topics"]}
    pending_writes = []

    for t_tape in tape.get("topics") or []:
        tid = t_tape["id"]
        topic = topic_cfg.get(tid)
        if not topic:
            continue
        best_data, best_path = load_best(best_dir, topic)
        chals = eligible_challengers(t_tape, best_data["items"], best_threshold)
        if not chals:
            t_tape["best_updated"] = []
            continue
        text = build_prompt(topic, best_data["items"], chals, best_threshold)
        promotions = run(
            text, schema,
            lambda p: parse_promotions(p, chals, best_data["items"], topic["best_cap"]),
            f"best[{tid}]", SYSTEM,
        )
        updates = apply_promotions(best_data, chals, promotions, day, topic["best_cap"])
        t_tape["best_updated"] = updates
        if updates or not os.path.exists(best_path):
            pending_writes.append((best_path, best_data))

    # Write only after every topic succeeded (atomic per ADR-0002).
    os.makedirs(best_dir, exist_ok=True)
    for path, data in pending_writes:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
            f.write("\n")
    return len(pending_writes)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tape", required=True, help="tape/YYYY-MM-DD.json to read and annotate")
    p.add_argument("--best-dir", default="best")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--schema", default="schema/best.json")
    a = p.parse_args()

    cfg = load_config(a.config)
    with open(a.tape, encoding="utf-8") as f:
        tape = json.load(f)
    with open(a.schema, encoding="utf-8") as f:
        schema = f.read()

    try:
        changed = update_all(tape, cfg, a.best_dir, schema)
    except Fatal as e:
        sys.exit(f"update-best: {e}")

    with open(a.tape, "w", encoding="utf-8") as f:
        json.dump(tape, f, indent=1, ensure_ascii=False)
        f.write("\n")
    total_promos = sum(len(t.get("best_updated") or []) for t in tape.get("topics") or [])
    print(f"update-best: {total_promos} promotion(s) across {changed} topic file(s)", file=sys.stderr)


if __name__ == "__main__":
    main()
