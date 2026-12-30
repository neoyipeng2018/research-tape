#!/usr/bin/env python3
"""Pass 1 — topic-aware triage.

Every deduped candidate is scored 0-10 against its topic's description and the global + topic
prefer/reject criteria from config.yaml. Runs `triage_runs` times (default 3) per topic and
takes the median score so single-run outliers are eliminated.

Preserves the exact judge plumbing and failure taxonomy (ADR-0002, SPEC.md §3.1 & §9):
- One judge per day via JUDGE env var (`haiku` via Claude CLI, or pinned OpenRouter model id).
- AUTH_DEAD / LIMITS_EXHAUSTED / GONE HTTP statuses are Fatal (hands day to next judge).
- CLI_HANG and MALFORMED_OUTPUT retry up to 3 times per run.
"""
import argparse, collections, http.client, json, os, re, socket, statistics, subprocess, sys, urllib.error, urllib.request

from config import load_config

ATTEMPTS = 3
TIMEOUT = 600
ABSTRACT = 900
SYSTEM = "You are a research-tape triage classifier. Return only the requested structured output."
AUTH = re.compile(r"authenticat|expired|oauth|invalid api key|log ?in", re.I)
LIMITS = re.compile(r"\blimit|resets|balance", re.I)

MODEL = os.environ.get("JUDGE", "haiku")
OPENROUTER = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
JSON_OBJECT_ONLY = {"google/gemma-4-31b-it:free", "google/gemma-4-26b-a4b-it:free"}
GONE = {401, 402, 403, 404, 429}

PROMPT = """You are the judge for a daily personal research tape curated for one builder/practitioner.
They are actively working on projects in this topic and want concrete clues, methods, harnesses,
papers, blog posts, code repos, or nuggets of insight that help them progress their projects.

TOPIC: {topic_name}
FOCUS: {topic_description}

Score EVERY candidate below 0-10 on how much it deserves their attention today for THIS topic.

They PREFER:
{prefer}

They REJECT:
{reject}

Anchor the scale:
0-2 off-topic, fluff, or content-free.
3-4 loosely related but adds nothing actionable.
5-6 solid and on-topic, but forgettable or incremental.
7-8 genuinely useful — gives a real clue, method, failure mode, or tool worth knowing today.
9-10 high-leverage breakthrough, benchmark, harness, or evergreen gem they would stop and study today.

Be a hard marker. Most candidates on most days are 4-6; a 7+ is a real recommendation spending
their attention, and an 8+ is strong enough to consider for the evergreen Best list. Judge only
from the title, source, and snippet; do not credit claims you cannot see evidence for.

Return one entry per candidate, and nothing else:
{{"scores": [{{"id": <int>, "score": <int 0-10>, "why": "<max 12 words, the reason for the score>"}}]}}

CANDIDATES
{candidates}
"""


class Fatal(Exception):
    """AUTH_DEAD, LIMITS_EXHAUSTED, or JUDGE_DOWN. Hand the whole day to the next judge."""


class Retry(Exception):
    """CLI_HANG or MALFORMED_OUTPUT. Retries up to ATTEMPTS times."""


def _bullets(lines):
    return "\n".join(f"- {l}" for l in lines)


def prompt(candidates, topic, cfg):
    """Deterministic prompt for one topic's candidates."""
    lines = []
    for i, c in enumerate(candidates, 1):
        abstract = re.sub(r"\s+", " ", c.get("abstract") or "").strip()[:ABSTRACT]
        src = c.get("source_detail") or c.get("source") or "Web"
        lines.append(f"[{i}] ({src}) {c['title']}\n{abstract}")
    prefer = list(cfg["prefer"]) + list(topic.get("prefer") or [])
    reject = list(cfg["reject"]) + list(topic.get("reject") or [])
    return PROMPT.format(
        topic_name=topic["name"],
        topic_description=topic["description"],
        prefer=_bullets(prefer),
        reject=_bullets(reject),
        candidates="\n\n".join(lines),
    )


def call(text, schema, system):
    if MODEL != "haiku":
        return openrouter(text, schema, system)
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    try:
        return subprocess.run(
            ["claude", "-p", "--model", "haiku",
             "--system-prompt", system, "--output-format", "json", "--json-schema", schema,
             "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--max-turns", "4"],
            input=text, capture_output=True, text=True, env=env, timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess([], 124, "", "")


def openrouter(text, schema, system):
    fmt = ({"type": "json_object"} if MODEL in JSON_OBJECT_ONLY else
           {"type": "json_schema", "json_schema": {"name": "out", "strict": True,
                                                   "schema": json.loads(schema)}})
    req = urllib.request.Request(
        f"{OPENROUTER}/chat/completions", method="POST",
        data=json.dumps({"model": MODEL, "response_format": fmt, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": text}]}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('OPENROUTER_API_KEY', '')}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (TimeoutError, socket.timeout):
        return subprocess.CompletedProcess([], 124, "", "")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            return subprocess.CompletedProcess([], 124, "", "")
        raise Retry(f"MALFORMED_OUTPUT: {MODEL} unreachable: {e.reason}") from None
    except (http.client.HTTPException, ConnectionError) as e:
        raise Retry(f"MALFORMED_OUTPUT: {MODEL} {type(e).__name__}: {e}") from None
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    err = body.get("error") if isinstance(body, dict) else None
    if status in GONE or (isinstance(err, dict) and err.get("code") in GONE):
        code = err.get("code", status) if isinstance(err, dict) else status
        msg = err.get("message", "") if isinstance(err, dict) else raw[:200].decode("utf-8", "replace")
        raise Fatal(f"JUDGE_DOWN: {MODEL} {code}: {msg[:200]}")
    try:
        content = body["choices"][0]["message"]["content"] or ""
        got = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
    except (KeyError, IndexError, TypeError, ValueError):
        got = None
    if status != 200 or err or not isinstance(got, dict):
        raise Retry(f"MALFORMED_OUTPUT: {MODEL} {status}: {(err or raw[:200])!r}")
    return subprocess.CompletedProcess([], 0, json.dumps({"structured_output": got, "result": ""}), "")


def payload(proc, key):
    if proc.returncode == 124:
        raise Retry(f"CLI_HANG: no result in {TIMEOUT}s")
    try:
        env = json.loads(proc.stdout)
        if not isinstance(env, dict):
            raise ValueError("not an object")
    except ValueError as e:
        raise Retry(f"MALFORMED_OUTPUT: envelope is not JSON: {e}") from None
    got = (env.get("structured_output") or {}).get(key)
    if not isinstance(got, list):
        result = env.get("result") if isinstance(env.get("result"), str) else ""
        if env.get("api_error_status") == 401 or AUTH.search(result):
            raise Fatal("AUTH_DEAD: regenerate CLAUDE_CODE_OAUTH_TOKEN with `claude setup-token`"
                        f": {result or env.get('api_error_status')}")
        if LIMITS.search(result):
            raise Fatal(f"LIMITS_EXHAUSTED: {result}")
        raise Retry(f"MALFORMED_OUTPUT: no structured_output.{key}: {result[:200]}")
    return got


def same_ids(out, ids, verb):
    if set(out) != ids:
        raise Retry(f"MALFORMED_OUTPUT: id set mismatch, {len(out)} of {len(ids)} {verb}, "
                    f"missing {sorted(ids - set(out))[:5]}, extra {sorted(set(out) - ids)[:5]}")


def parse(proc, ids):
    got = payload(proc, "scores")
    out = {}
    for s in got:
        if not (isinstance(s, dict) and isinstance(s.get("id"), int)
                and isinstance(s.get("score"), int) and 0 <= s["score"] <= 10):
            raise Retry(f"MALFORMED_OUTPUT: bad entry {s!r}")
        out[s["id"]] = (s["score"], str(s.get("why", "")))
    same_ids(out, ids, "scored")
    return out


def run(text, schema, read, label="triage", system=SYSTEM):
    last = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return read(call(text, schema, system))
        except Retry as e:
            print(f"{label}: attempt {attempt}/{ATTEMPTS}: {e}", file=sys.stderr)
            last = e
    raise Fatal(f"{label} failed after {ATTEMPTS} attempts: {last}")


def triage_topic(candidates, topic, cfg, schema):
    ordered = sorted(candidates, key=lambda c: c["key"])
    text = prompt(ordered, topic, cfg)
    ids = set(range(1, len(ordered) + 1))
    n_runs = cfg["settings"]["triage_runs"]
    runs = [run(text, schema, lambda p: parse(p, ids), f"triage[{topic['id']}]")
            for _ in range(n_runs)]
    out = []
    for i, c in enumerate(ordered, 1):
        vals = [r[i] for r in runs]
        median = statistics.median(s for s, _ in vals)
        # If n_runs is even and median is .5, pick the closest run's why
        why = min(vals, key=lambda pair: abs(pair[0] - median))[1]
        out.append(dict(c, score=median, why=why, judge=MODEL))
    return sorted(out, key=lambda c: (-c["score"], c["key"]))


def triage_all(candidates, cfg, schema):
    by_topic = collections.defaultdict(list)
    for c in candidates:
        by_topic[c.get("topic")].append(c)

    scored = []
    for topic in cfg["topics"]:
        tc = by_topic.get(topic["id"]) or []
        if not tc:
            continue
        scored.extend(triage_topic(tc, topic, cfg, schema))
    return scored


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--in", dest="src", help="deduped candidates (default stdin)")
    p.add_argument("--out", help="scored candidates file (default stdout)")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--schema", default="schema/triage.json")
    a = p.parse_args()

    cfg = load_config(a.config)
    with (open(a.src, encoding="utf-8") if a.src else sys.stdin) as f:
        candidates = json.load(f)
    if candidates:
        with open(a.schema, encoding="utf-8") as f:
            schema = f.read()
        try:
            candidates = triage_all(candidates, cfg, schema)
        except Fatal as e:
            sys.exit(f"triage: {e}")
    top = max((c["score"] for c in candidates), default=None)
    print(f"triage: {len(candidates)} scored" + (f", top {top}" if top is not None else ""),
          file=sys.stderr)
    text = json.dumps(candidates, indent=1, ensure_ascii=False) + "\n"
    if not a.out:
        sys.stdout.write(text)
        return
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
