#!/usr/bin/env python3
"""Pass 2 — select Newest survivors per topic and write sharp 1-sentence claims/takeaways.

Writes `tape/YYYY-MM-DD.json` in v2 multi-topic format.
- Each topic takes candidates with score >= threshold, capped at `topic.newest_cap`.
- If the exact same item (by key or canonical URL) cleared in two topics on the same day,
  it is assigned to the topic where it scored highest (tie-breaking by config topic order).
- One batched LLM call writes a crisp 1-sentence claim/takeaway (<= 25 words, no semicolons,
  no banned openers, no hype words) for all surviving items across topics.
"""
import argparse, collections, datetime, json, os, re, sys

from config import load_config
from dedup import canon_url, norm_key
from lane import configured_lanes, contributed
from triage import Fatal, Retry, payload, run, same_ids

WORDS = 25
OPENERS = ("researchers", "this paper", "the authors", "this post", "this article",
           "a novel", "a framework")
HYPE = ("novel", "groundbreaking", "cutting-edge", "revolutionary", "powerful", "robust")
SYSTEM = "You are a research-tape claim writer. Return only the requested structured output."

PROMPT = """For each item below (paper, blog post, repo, or discussion), write the single sentence
that goes on a daily research tape for a practitioner working on the listed topic.
The sentence IS the product.

It must ASSERT A CLAIM OR CONCRETE TAKEAWAY — something specific the reader can apply, test,
or disagree with — not a vague summary.

Hard rules:
- One sentence, 25 words maximum.
- NO SEMICOLONS. If you reach for one, you are summarising two things instead of claiming one.
- Never open with "researchers", "this paper", "the authors", "this post", "this article", "a novel", "a framework".
- No hype words: novel, groundbreaking, cutting-edge, revolutionary, powerful, robust.
- Claim only what the snippet/abstract supports. Conditional finding, conditional sentence.

Return one entry per item, and nothing else:
{{"claims": [{{"id": <int>, "sentence": "<the sentence>"}}]}}

ITEMS
{items}
"""


def select_survivors(candidates, cfg):
    """Select per-topic Newest survivors, avoiding duplicate links across topics on the same day."""
    threshold = cfg["settings"]["threshold"]
    topic_rank = {t["id"]: i for i, t in enumerate(cfg["topics"])}
    caps = {t["id"]: t["newest_cap"] for t in cfg["topics"]}

    # Assign any cross-topic duplicate to the topic where it scored highest.
    best_slot = {}
    for c in candidates:
        if c.get("score", 0) < threshold or c.get("topic") not in topic_rank:
            continue
        identity = canon_url(c.get("link")) or norm_key(c["key"])
        rank = (-c["score"], topic_rank[c["topic"]], c["key"])
        if identity not in best_slot or rank < best_slot[identity][0]:
            best_slot[identity] = (rank, c)

    by_topic = collections.defaultdict(list)
    for _, c in best_slot.values():
        by_topic[c["topic"]].append(c)

    out = {}
    for t in cfg["topics"]:
        tid = t["id"]
        rows = sorted(by_topic.get(tid) or [], key=lambda c: (-c["score"], c["key"]))
        out[tid] = rows[:caps[tid]]
    return out


def prompt(items, topic_names):
    lines = []
    for i, c in enumerate(items, 1):
        abstract = re.sub(r"\s+", " ", c.get("abstract") or "").strip()
        src = c.get("source_detail") or c.get("source") or "Web"
        tname = topic_names.get(c["topic"], c["topic"])
        lines.append(f"[{i}] [{tname}] ({src}) {c['title']}\n{abstract}")
    return PROMPT.format(items="\n\n".join(lines))


def check(sentence):
    if ";" in sentence:
        return "semicolon"
    if re.search(r"[^\s.]{3,}[.?!]\s+[\"(\[]*[A-Z]", sentence):
        return "more than one sentence"
    if len(sentence.split()) > WORDS:
        return f"{len(sentence.split())} words, max {WORDS}"
    low = sentence.lower()
    if low.startswith(OPENERS):
        return "banned opener"
    if any(re.search(rf"\b{re.escape(w)}\b", low) for w in HYPE):
        return "hype word"
    return ""


def parse(proc, ids):
    got = payload(proc, "claims")
    out = {}
    for c in got:
        if not (isinstance(c, dict) and isinstance(c.get("id"), int)
                and isinstance(c.get("sentence"), str) and c["sentence"].strip()):
            raise Retry(f"MALFORMED_OUTPUT: bad entry {c!r}")
        sentence = " ".join(c["sentence"].split())
        bad = check(sentence)
        if bad:
            raise Retry(f"MALFORMED_OUTPUT: sentence {c['id']} breaks a hard rule ({bad}): "
                        f"{sentence[:120]}")
        out[c["id"]] = sentence
    same_ids(out, ids, "written")
    return out


def write_claims(survivors_by_topic, cfg, schema):
    flat = []
    for t in cfg["topics"]:
        flat.extend(survivors_by_topic.get(t["id"]) or [])
    if not flat:
        return {}
    topic_names = {t["id"]: t["name"] for t in cfg["topics"]}
    ids = set(range(1, len(flat) + 1))
    written = run(prompt(flat, topic_names), schema, lambda p: parse(p, ids), "claim", SYSTEM)
    by_topic = collections.defaultdict(list)
    for i, c in enumerate(flat, 1):
        by_topic[c["topic"]].append({
            "key": c["key"],
            "source": c["source"],
            "source_detail": c.get("source_detail") or c["source"],
            "link": c["link"],
            "title": c["title"],
            "claim": written[i],
            "score": c["score"],
            "published": c.get("published") or "",
        })
    return by_topic


def build_tape(candidates, cfg, schema, day):
    survivors_by_topic = select_survivors(candidates, cfg)
    claimed_by_topic = write_claims(survivors_by_topic, cfg, schema)
    scanned_by_topic = collections.Counter(c.get("topic") for c in candidates)

    topics_out = []
    for t in cfg["topics"]:
        tid = t["id"]
        topics_out.append({
            "id": tid,
            "name": t["name"],
            "description": t["description"],
            "scanned": scanned_by_topic.get(tid, 0),
            "newest": claimed_by_topic.get(tid, []),
            "best_updated": [],
        })
    return {
        "version": 2,
        "date": day,
        "scanned": len(candidates),
        "lanes": contributed(candidates),
        "expected_lanes": configured_lanes(cfg),
        "topics": topics_out,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--in", dest="src", help="scored candidates file (default stdin)")
    p.add_argument("--tape-dir", default="tape")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--schema", default="schema/claim.json")
    p.add_argument("--date", help="the day being built, YYYY-MM-DD (default today UTC)")
    a = p.parse_args()

    day = a.date or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    cfg = load_config(a.config)
    with (open(a.src, encoding="utf-8") if a.src else sys.stdin) as f:
        candidates = json.load(f)
    with open(a.schema, encoding="utf-8") as f:
        schema = f.read()

    try:
        tape = build_tape(candidates, cfg, schema, day)
    except Fatal as e:
        sys.exit(f"claim: {e}")

    total_pub = sum(len(t["newest"]) for t in tape["topics"])
    print(f"claim: {total_pub} published across {len(tape['topics'])} topics "
          f"of {tape['scanned']} scanned (bar {cfg['settings']['threshold']})", file=sys.stderr)
    out = os.path.join(a.tape_dir, f"{day}.json")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(tape, f, indent=1, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
