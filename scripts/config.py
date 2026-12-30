#!/usr/bin/env python3
"""Load and validate config.yaml with Python stdlib only (uses PyYAML if available).

Single configuration surface for research-tape: settings, global preferences/rejections,
and topics (each with its own description, optional prefer/reject overrides, and zero-cost
source definitions). Fails loudly on any schema or syntax mistake so the daily run never
executes against broken config.
"""
import re

SLUG = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
VALID_SOURCES = ("arxiv", "ssrn", "openalex", "hackernews", "github", "rss")
DEFAULTS = {
    "window_days": 7,
    "newest_cap": 5,
    "best_cap": 8,
    "threshold": 7,
    "best_threshold": 8,
    "triage_runs": 3,
    "max_candidates_per_topic": 50,
    "timezone": "Asia/Singapore",
    "site_url": "https://neoyipeng2018.github.io/research-tape/",
    "repo": "neoyipeng2018/research-tape",
    "mailto": "yipeng.n@gmail.com",
}


class ConfigError(ValueError):
    """Raised when config.yaml cannot be parsed or violates the schema."""


# ---------------------------------------------------------------------------
# Pure-stdlib YAML subset parser (used when PyYAML is not installed)
# Supports: block mappings, block sequences, nested maps/lists, inline [a, b],
# single/double quoted strings, > folded / | literal scalars, ints/floats/bools,
# null, and # comments.
# ---------------------------------------------------------------------------

def _strip_comment(line):
    """Remove an unquoted # comment from a YAML line."""
    quote = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "#" and (i == 0 or line[i - 1].isspace()):
                return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _split_inline_list(inner):
    """Split a YAML inline list body on top-level commas."""
    parts, buf, quote = [], [], None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(inner):
                buf.append(ch)
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            buf.append(ch)
        else:
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == ",":
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(raw):
    s = raw.strip()
    if not s or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return bytes(s[1:-1], "utf-8").decode("unicode_escape")
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(p) for p in _split_inline_list(inner)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out = {}
        for part in _split_inline_list(inner):
            k, v = _split_kv(part)
            if k is None:
                raise ConfigError(f"invalid inline mapping entry: {part!r}")
            out[k] = _parse_scalar(v)
        return out
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _split_kv(text):
    """Split 'key: value' at the first unquoted colon followed by space or EOL."""
    quote = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch == ":" and (i + 1 == len(text) or text[i + 1].isspace()):
                key = text[:i].strip()
                if len(key) >= 2 and key[0] == key[-1] and key[0] in ("'", '"'):
                    key = _parse_scalar(key)
                return key, text[i + 1:].strip()
        i += 1
    return None, None


def _tokenize_lines(text):
    """Return list of (lineno, indent, raw_line, stripped_no_comment)."""
    out = []
    for idx, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[:len(raw) - len(raw.lstrip(" \t"))]:
            raise ConfigError(f"line {idx}: tabs are not allowed for YAML indentation")
        cleaned = _strip_comment(raw)
        if not cleaned.strip():
            out.append((idx, None, raw, ""))
        else:
            indent = len(cleaned) - len(cleaned.lstrip(" "))
            out.append((idx, indent, raw, cleaned[indent:]))
    return out


def _read_block_scalar(lines, pos, parent_indent, style):
    """Read a '>' folded or '|' literal multiline block scalar."""
    buf = []
    block_indent = None
    while pos < len(lines):
        lineno, indent, raw, _ = lines[pos]
        if indent is None:
            buf.append("")
            pos += 1
            continue
        if indent <= parent_indent:
            break
        if block_indent is None:
            block_indent = indent
        buf.append(raw[block_indent:] if len(raw) >= block_indent else "")
        pos += 1
    while buf and buf[-1] == "":
        buf.pop()
    if style.startswith("|"):
        return "\n".join(buf), pos
    # Folded '>': join non-empty adjacent lines with a space, preserve blank lines as \n
    paras, cur = [], []
    for line in buf:
        if line == "":
            if cur:
                paras.append(" ".join(cur))
                cur = []
            paras.append("")
        else:
            cur.append(line.strip())
    if cur:
        paras.append(" ".join(cur))
    return "\n".join(paras).strip(), pos


def _skip_blank(lines, pos):
    while pos < len(lines) and lines[pos][1] is None:
        pos += 1
    return pos


def _parse_block(lines, pos, min_indent):
    pos = _skip_blank(lines, pos)
    if pos >= len(lines):
        return None, pos
    _, indent, _, content = lines[pos]
    if indent < min_indent:
        return None, pos
    if content == "-" or content.startswith("- "):
        return _parse_seq(lines, pos, indent)
    return _parse_map(lines, pos, indent)


def _parse_seq(lines, pos, seq_indent):
    items = []
    while True:
        pos = _skip_blank(lines, pos)
        if pos >= len(lines):
            break
        lineno, indent, _, content = lines[pos]
        if indent < seq_indent:
            break
        if indent > seq_indent or not (content == "-" or content.startswith("- ")):
            raise ConfigError(f"line {lineno}: expected list item at indent {seq_indent}")
        rest = content[2:].strip() if content.startswith("- ") else ""
        pos += 1
        if not rest:
            val, pos = _parse_block(lines, pos, seq_indent + 1)
            items.append(val)
            continue
        if rest in (">", "|-", ">-", "|"):
            val, pos = _read_block_scalar(lines, pos, seq_indent, rest)
            items.append(val)
            continue
        k, v = _split_kv(rest)
        if k is not None:
            # Inline mapping starting on the '- key: val' line
            item_indent = seq_indent + 2
            obj = {}
            if v in (">", "|-", ">-", "|"):
                obj[k], pos = _read_block_scalar(lines, pos, item_indent - 1, v)
            elif v == "":
                nxt = _skip_blank(lines, pos)
                if nxt < len(lines) and lines[nxt][1] is not None and lines[nxt][1] > seq_indent:
                    obj[k], pos = _parse_block(lines, nxt, seq_indent + 1)
                else:
                    obj[k] = None
            else:
                obj[k] = _parse_scalar(v)
            # Parse remaining keys belonging to this same mapping item
            nxt = _skip_blank(lines, pos)
            if nxt < len(lines) and lines[nxt][1] is not None and lines[nxt][1] >= item_indent:
                more, pos = _parse_map(lines, nxt, lines[nxt][1])
                if not isinstance(more, dict):
                    raise ConfigError(f"line {lines[nxt][0]}: expected mapping continuation")
                obj.update(more)
            items.append(obj)
        else:
            items.append(_parse_scalar(rest))
    return items, pos


def _parse_map(lines, pos, map_indent):
    out = {}
    while True:
        pos = _skip_blank(lines, pos)
        if pos >= len(lines):
            break
        lineno, indent, _, content = lines[pos]
        if indent < map_indent:
            break
        if indent > map_indent:
            raise ConfigError(f"line {lineno}: unexpected indentation {indent} (expected {map_indent})")
        if content == "-" or content.startswith("- "):
            break
        k, v = _split_kv(content)
        if k is None:
            raise ConfigError(f"line {lineno}: expected 'key: value', got {content!r}")
        pos += 1
        if v in (">", "|-", ">-", "|"):
            out[k], pos = _read_block_scalar(lines, pos, map_indent, v)
        elif v == "":
            nxt = _skip_blank(lines, pos)
            if nxt < len(lines) and lines[nxt][1] is not None and lines[nxt][1] > map_indent:
                out[k], pos = _parse_block(lines, nxt, map_indent + 1)
            else:
                out[k] = None
        else:
            out[k] = _parse_scalar(v)
    return out, pos


def parse_yaml(text):
    """Parse YAML text using PyYAML if installed, else our pure-stdlib parser."""
    try:
        import yaml  # type: ignore
    except ImportError:
        lines = _tokenize_lines(text)
        data, pos = _parse_block(lines, 0, 0)
        pos = _skip_blank(lines, pos)
        if pos < len(lines):
            raise ConfigError(f"line {lines[pos][0]}: trailing unexpected content")
        return data
    try:
        return yaml.safe_load(text)
    except Exception as e:
        raise ConfigError(f"YAML parse error: {e}") from None


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def _balanced_parens(expr):
    depth = 0
    for ch in expr:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _nonempty_str_list(val, label):
    if not isinstance(val, list) or not val or not all(isinstance(x, str) and x.strip() for x in val):
        raise ConfigError(f"{label} must be a non-empty list of strings")
    return [x.strip() for x in val]


def validate_config(raw):
    """Validate and normalize a parsed config dict. Raises ConfigError on any violation."""
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a YAML mapping")

    settings = dict(DEFAULTS)
    raw_settings = raw.get("settings") or {}
    if not isinstance(raw_settings, dict):
        raise ConfigError("settings must be a mapping")
    settings.update(raw_settings)

    for key, lo, hi in (
        ("window_days", 1, 30),
        ("newest_cap", 1, 20),
        ("best_cap", 1, 30),
        ("threshold", 1, 10),
        ("best_threshold", 1, 10),
        ("triage_runs", 1, 5),
        ("max_candidates_per_topic", 5, 200),
    ):
        v = settings.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi):
            raise ConfigError(f"settings.{key} must be an integer between {lo} and {hi}, got {v!r}")

    for key in ("timezone", "site_url", "repo", "mailto"):
        if not isinstance(settings.get(key), str) or not settings[key].strip():
            raise ConfigError(f"settings.{key} must be a non-empty string")
        settings[key] = settings[key].strip()

    prefer = _nonempty_str_list(raw.get("prefer"), "prefer")
    reject = _nonempty_str_list(raw.get("reject"), "reject")

    raw_topics = raw.get("topics")
    if not isinstance(raw_topics, list) or not raw_topics:
        raise ConfigError("topics must be a non-empty list")

    topics = []
    seen_ids = set()
    for idx, t in enumerate(raw_topics, 1):
        prefix = f"topics[{idx}]"
        if not isinstance(t, dict):
            raise ConfigError(f"{prefix} must be a mapping")
        tid = t.get("id")
        if not isinstance(tid, str) or not SLUG.match(tid):
            raise ConfigError(f"{prefix}.id must be a lowercase kebab-case slug, got {tid!r}")
        if tid in seen_ids:
            raise ConfigError(f"duplicate topic id: {tid!r}")
        seen_ids.add(tid)

        name = t.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{prefix}.name must be a non-empty string")
        desc = t.get("description")
        if not isinstance(desc, str) or not desc.strip():
            raise ConfigError(f"{prefix}.description must be a non-empty string")

        t_prefer = []
        if t.get("prefer") is not None:
            t_prefer = _nonempty_str_list(t["prefer"], f"{prefix}.prefer")
        t_reject = []
        if t.get("reject") is not None:
            t_reject = _nonempty_str_list(t["reject"], f"{prefix}.reject")

        t_newest_cap = t.get("newest_cap", settings["newest_cap"])
        t_best_cap = t.get("best_cap", settings["best_cap"])
        if not isinstance(t_newest_cap, int) or isinstance(t_newest_cap, bool) or not (1 <= t_newest_cap <= 20):
            raise ConfigError(f"{prefix}.newest_cap must be int 1..20")
        if not isinstance(t_best_cap, int) or isinstance(t_best_cap, bool) or not (1 <= t_best_cap <= 30):
            raise ConfigError(f"{prefix}.best_cap must be int 1..30")

        sources = t.get("sources")
        if not isinstance(sources, dict) or not sources:
            raise ConfigError(f"{prefix}.sources must be a non-empty mapping")
        unknown = set(sources) - set(VALID_SOURCES)
        if unknown:
            raise ConfigError(f"{prefix}.sources has unknown source(s): {sorted(unknown)}")

        norm_sources = {}
        if "arxiv" in sources and sources["arxiv"] is not None:
            ax = sources["arxiv"]
            q = ax.get("query") if isinstance(ax, dict) else ax
            if not isinstance(q, str) or not q.strip():
                raise ConfigError(f"{prefix}.sources.arxiv.query must be a non-empty string")
            q = " ".join(q.split())
            if not _balanced_parens(q):
                raise ConfigError(f"{prefix}.sources.arxiv.query has unbalanced parentheses")
            norm_sources["arxiv"] = {"query": q}

        if "ssrn" in sources and sources["ssrn"] is not None:
            ss = sources["ssrn"]
            if not isinstance(ss, dict):
                raise ConfigError(f"{prefix}.sources.ssrn must be a mapping with primary and domain")
            norm_sources["ssrn"] = {
                "primary": _nonempty_str_list(ss.get("primary"), f"{prefix}.sources.ssrn.primary"),
                "domain": _nonempty_str_list(ss.get("domain"), f"{prefix}.sources.ssrn.domain"),
            }

        for qsrc in ("openalex", "hackernews", "github"):
            if qsrc in sources and sources[qsrc] is not None:
                entry = sources[qsrc]
                qs = entry.get("queries") if isinstance(entry, dict) else entry
                norm_sources[qsrc] = {
                    "queries": _nonempty_str_list(qs, f"{prefix}.sources.{qsrc}.queries")
                }

        if "rss" in sources and sources["rss"] is not None:
            feeds = sources["rss"]
            if not isinstance(feeds, list) or not feeds:
                raise ConfigError(f"{prefix}.sources.rss must be a non-empty list")
            norm_feeds = []
            for fidx, feed in enumerate(feeds, 1):
                if isinstance(feed, str):
                    if not feed.startswith(("http://", "https://")):
                        raise ConfigError(f"{prefix}.sources.rss[{fidx}] must be an http(s) URL")
                    norm_feeds.append({"name": "", "url": feed.strip(), "keywords": []})
                elif isinstance(feed, dict):
                    url = feed.get("url")
                    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                        raise ConfigError(f"{prefix}.sources.rss[{fidx}].url must be an http(s) URL")
                    fname = str(feed.get("name") or "").strip()
                    kws = feed.get("keywords") or []
                    if kws:
                        kws = _nonempty_str_list(kws, f"{prefix}.sources.rss[{fidx}].keywords")
                    norm_feeds.append({"name": fname, "url": url.strip(), "keywords": kws})
                else:
                    raise ConfigError(f"{prefix}.sources.rss[{fidx}] must be a URL string or mapping")
            norm_sources["rss"] = norm_feeds

        if not norm_sources:
            raise ConfigError(f"{prefix}.sources must enable at least one source")

        topics.append({
            "id": tid,
            "name": name.strip(),
            "description": " ".join(desc.split()),
            "prefer": t_prefer,
            "reject": t_reject,
            "newest_cap": t_newest_cap,
            "best_cap": t_best_cap,
            "sources": norm_sources,
        })

    return {
        "settings": settings,
        "prefer": prefer,
        "reject": reject,
        "topics": topics,
    }


def load_config(path="config.yaml"):
    """Read, parse, and validate config.yaml."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"{path}: {e}") from None
    return validate_config(parse_yaml(text))
