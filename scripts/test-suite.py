#!/usr/bin/env python3
"""Comprehensive offline test suite for the revamped research-tape pipeline."""
import datetime
import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import config as cfg_mod
import dedup as dedup_mod
import lane as lane_mod
import render as render_mod
import triage as triage_mod
import claim as claim_mod


def load_script(filename):
    path = os.path.join(SCRIPTS, filename)
    name = os.path.splitext(filename)[0].replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fetch_arxiv = load_script("fetch-arxiv.py")
fetch_ssrn = load_script("fetch-ssrn.py")
fetch_openalex = load_script("fetch-openalex.py")
fetch_hn = load_script("fetch-hn.py")
fetch_github = load_script("fetch-github.py")
fetch_rss = load_script("fetch-rss.py")
fetch_all_mod = load_script("fetch.py")
update_best = load_script("update-best.py")
digest_issue = load_script("digest-issue.py")


class TestConfig(unittest.TestCase):
    def test_repo_config_valid(self):
        cfg = cfg_mod.load_config(os.path.join(ROOT, "config.yaml"))
        self.assertEqual(len(cfg["topics"]), 4)
        self.assertEqual(
            [t["id"] for t in cfg["topics"]],
            [
                "auto-research-investments",
                "judgmental-forecasting",
                "fundamental-investment-harness",
                "knowledge-graphs",
            ],
        )
        self.assertEqual(cfg["settings"]["newest_cap"], 5)
        self.assertEqual(cfg["settings"]["best_cap"], 8)
        for t in cfg["topics"]:
            self.assertIn("arxiv", t["sources"])
            self.assertIn("ssrn", t["sources"])
            self.assertIn("openalex", t["sources"])
            self.assertIn("hackernews", t["sources"])
            self.assertIn("github", t["sources"])
            self.assertIn("rss", t["sources"])

    def test_yaml_constructs(self):
        sample = """
        # comment
        settings:
          newest_cap: 4
          best_cap: 6
          threshold: 7
          best_threshold: 8
        prefer:
          - "Quoted: with colon"
          - Simple bullet
        reject:
          - Noise
        topics:
          - id: my-topic
            name: My Topic
            description: >
              Line one
              line two.
            sources:
              arxiv:
                query: (cat:cs.AI AND abs:"agent")
              rss:
                - name: Demo
                  url: https://example.com/feed.xml
                  keywords: [alpha, beta]
        """
        cfg = cfg_mod.validate_config(cfg_mod.parse_yaml(sample))
        self.assertEqual(cfg["settings"]["newest_cap"], 4)
        self.assertEqual(cfg["topics"][0]["description"], "Line one line two.")
        self.assertEqual(cfg["topics"][0]["sources"]["rss"][0]["keywords"], ["alpha", "beta"])

    def test_invalid_configs_rejected(self):
        base = cfg_mod.load_config(os.path.join(ROOT, "config.yaml"))
        # Unbalanced parens
        bad = json.loads(json.dumps(base))
        bad["topics"][0]["sources"]["arxiv"]["query"] = "(cat:cs.AI"
        with self.assertRaises(cfg_mod.ConfigError):
            cfg_mod.validate_config(bad)
        # Duplicate topic id
        bad2 = json.loads(json.dumps(base))
        bad2["topics"][1]["id"] = bad2["topics"][0]["id"]
        with self.assertRaises(cfg_mod.ConfigError):
            cfg_mod.validate_config(bad2)
        # Bad slug
        bad3 = json.loads(json.dumps(base))
        bad3["topics"][0]["id"] = "Not A Slug!"
        with self.assertRaises(cfg_mod.ConfigError):
            cfg_mod.validate_config(bad3)
        # Bad RSS URL
        bad4 = json.loads(json.dumps(base))
        bad4["topics"][0]["sources"]["rss"] = ["ftp://example.com/feed"]
        with self.assertRaises(cfg_mod.ConfigError):
            cfg_mod.validate_config(bad4)
        # Tabs rejected
        with self.assertRaises(cfg_mod.ConfigError):
            cfg_mod.parse_yaml("settings:\n\tnewest_cap: 5\n")


class TestFetchers(unittest.TestCase):
    def test_arxiv_parse_fixture(self):
        with open(os.path.join(SCRIPTS, "fixtures", "arxiv-feed.xml"), "rb") as f:
            xml = f.read()
        rows = fetch_arxiv.parse(xml, "auto-research-investments")
        self.assertTrue(len(rows) >= 1)
        for r in rows:
            self.assertTrue(r["key"].startswith("arxiv:"))
            self.assertEqual(r["topic"], "auto-research-investments")
            self.assertEqual(r["source"], "arXiv")
            self.assertTrue(r["link"].startswith("https://arxiv.org/abs/"))
        # Day-stamped window
        q = fetch_arxiv.search_query("cat:q-fin.*", datetime.datetime(2026, 12, 30, 14, 33))
        self.assertIn("202612230000 TO 202612302359", q)

    def test_ssrn_parse_fixture(self):
        with open(os.path.join(SCRIPTS, "fixtures", "crossref-works.json"), encoding="utf-8") as f:
            data = json.load(f)
        matchers = [(
            "auto-research-investments",
            fetch_ssrn.words(["llm", "large language models", "transformer", "machine learning", "ai"]),
            fetch_ssrn.words(["financial", "finance", "volatility", "portfolio", "credit", "s&p 500"]),
        )]
        kept = []
        for item in data["message"]["items"]:
            kept.extend(fetch_ssrn.match_topics(item, matchers))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["key"], "ssrn:10.2139/ssrn.5100001")
        self.assertEqual(kept[0]["title"], "Large Language Models and the S&P 500 Volatility Surface")
        self.assertEqual(kept[0]["published"], "2026-08-21")
        self.assertNotIn("<jats:", kept[0]["abstract"])

    def test_openalex_parse(self):
        data = {
            "results": [{
                "id": "https://openalex.org/W123456789",
                "doi": "https://doi.org/10.1000/test",
                "title": "Forecasting With Agents",
                "publication_date": "2026-12-28",
                "cited_by_count": 42,
                "primary_location": {"source": {"display_name": "Journal of Forecasting"}},
                "abstract_inverted_index": {"Calibration": [0], "improves": [1], "Brier": [2], "scores": [3]},
            }]
        }
        rows = fetch_openalex.parse_works(data, "judgmental-forecasting")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "openalex:W123456789")
        self.assertEqual(rows[0]["abstract"], "Calibration improves Brier scores")
        self.assertIn("42 cites", rows[0]["source_detail"])

    def test_hn_parse(self):
        data = {
            "hits": [{
                "objectID": "998877",
                "title": "How we built an equity research agent harness",
                "url": "https://blog.example.com/harness",
                "points": 140,
                "num_comments": 55,
                "created_at": "2026-12-29T10:00:00Z",
                "story_text": None,
            }]
        }
        rows = fetch_hn.parse_hits(data, "fundamental-investment-harness")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "hn:998877")
        self.assertEqual(rows[0]["source_detail"], "HN (blog.example.com)")

    def test_github_parse(self):
        data = {
            "items": [{
                "full_name": "acme/fin-harness",
                "html_url": "https://github.com/acme/fin-harness",
                "description": "Evaluation harness for SEC 10-K fundamental analysis agents",
                "stargazers_count": 320,
                "language": "Python",
                "topics": ["llm", "finance", "eval"],
                "pushed_at": "2026-12-29T08:00:00Z",
            }]
        }
        rows = fetch_github.parse_repos(data, "fundamental-investment-harness")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "github:acme/fin-harness")
        self.assertEqual(rows[0]["source_detail"], "GitHub · 320★")

    def test_rss_and_atom_parse(self):
        rss_xml = b"""<?xml version="1.0"?>
        <rss version="2.0"><channel><title>Test Substack</title>
          <item>
            <title>Brier Score Calibration in Practice</title>
            <link>https://test.substack.com/p/brier</link>
            <description><![CDATA[<p>Practical <b>superforecasting</b> workflow notes.</p>]]></description>
            <pubDate>Mon, 28 Dec 2026 12:00:00 GMT</pubDate>
          </item>
        </channel></rss>"""
        entries = fetch_rss.parse_feed(rss_xml, "Test Substack", "https://test.substack.com/feed")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["published"], "2026-12-28")
        self.assertEqual(entries[0]["abstract"], "Practical superforecasting workflow notes.")
        self.assertTrue(fetch_rss.matches_keywords(entries[0], ["brier"]))
        self.assertFalse(fetch_rss.matches_keywords(entries[0], ["crypto"]))

        atom_xml = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom"><title>Dev Blog</title>
          <entry>
            <title>Long-running agent harnesses</title>
            <link rel="alternate" href="https://dev.example.com/harness"/>
            <summary>State checkpoints and deterministic evals.</summary>
            <updated>2026-12-29T01:00:00Z</updated>
          </entry>
        </feed>"""
        a_entries = fetch_rss.parse_feed(atom_xml, "", "https://dev.example.com/atom.xml")
        self.assertEqual(len(a_entries), 1)
        self.assertEqual(a_entries[0]["link"], "https://dev.example.com/harness")

    def test_stratify_cap(self):
        items = (
            [{"key": f"ssrn:{i}", "topic": "t1", "source": "SSRN", "published": "2026-12-29"} for i in range(20)]
            + [{"key": f"arxiv:{i}", "topic": "t1", "source": "arXiv", "published": "2026-12-29"} for i in range(3)]
            + [{"key": f"hn:{i}", "topic": "t1", "source": "HN", "published": "2026-12-29"} for i in range(3)]
        )
        capped = fetch_all_mod.stratify_cap(items, 8)
        self.assertEqual(len(capped), 8)
        sources = [c["source"] for c in capped]
        self.assertGreaterEqual(sources.count("arXiv"), 2)
        self.assertGreaterEqual(sources.count("HN"), 2)


class TestDedup(unittest.TestCase):
    def test_cross_version_and_url_and_best_dedup(self):
        cands = [
            # Already published in v1 tape as bare key '2612.43433'
            {"key": "arxiv:2612.43433", "topic": "t1", "source": "arXiv",
             "link": "https://arxiv.org/abs/2612.43433", "title": "Old", "abstract": "alpha beta gamma delta epsilon zeta"},
            # Already in best/ for t1 by URL (with utm params)
            {"key": "hn:123", "topic": "t1", "source": "HN",
             "link": "https://github.com/karpathy/autoresearch/?utm_source=hn", "title": "Autoresearch", "abstract": "autonomous single gpu loop research experiments overnight"},
            # Duplicate pair: arXiv + HN pointing to same arXiv abstract -> arXiv wins
            {"key": "arxiv:2612.99999", "topic": "t1", "source": "arXiv",
             "link": "https://arxiv.org/abs/2612.99999", "title": "Fresh Paper",
             "abstract": "autonomous financial research agents evaluate multiple hypotheses with strict out of sample discipline"},
            {"key": "hn:888", "topic": "t1", "source": "HN",
             "link": "https://www.arxiv.org/abs/2612.99999v1", "title": "Fresh Paper on HN",
             "abstract": "discussion link to paper"},
            # Fingerprint duplicate from prior 30-day candidate
            {"key": "ssrn:10.2139/ssrn.999", "topic": "t1", "source": "SSRN",
             "link": "https://www.ssrn.com/abstract=999", "title": "Seen before",
             "abstract": "calibration superforecasting brier score tournament human forecasters randomized controlled experiment"},
        ]
        pub_keys = {dedup_mod.norm_key("2612.43433")}
        pub_urls = set()
        best_map = {"t1": (set(), {dedup_mod.canon_url("https://github.com/karpathy/autoresearch")})}
        seen = [{
            "key": "arxiv:2612.00001", "topic": "t1", "source": "arXiv",
            "link": "https://arxiv.org/abs/2612.00001",
            "abstract": "calibration superforecasting brier score tournament human forecasters randomized controlled experiment results",
        }]
        kept = dedup_mod.dedup(cands, pub_keys, pub_urls, seen, best_map)
        self.assertEqual([c["key"] for c in kept], ["arxiv:2612.99999"])


class TestJudgingAndBestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_mod.load_config(os.path.join(ROOT, "config.yaml"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _start_mock_openrouter(self, responder):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                req_body = json.loads(self.rfile.read(length))
                status, resp = responder(req_body)
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        return srv

    def test_end_to_end_triage_claim_best_render_digest(self):
        def responder(body):
            user_msg = body["messages"][1]["content"]
            if "CANDIDATES" in user_msg:
                # Score id=1 as 9, id=2 as 5
                ids = [int(x) for x in __import__("re").findall(r"^\[(\d+)\]", user_msg, __import__("re").M)]
                scores = [{"id": i, "score": 9 if i == 1 else 5, "why": "concrete method"} for i in ids]
                return 200, {"choices": [{"message": {"content": json.dumps({"scores": scores})}}]}
            if "ITEMS\n" in user_msg:
                ids = [int(x) for x in __import__("re").findall(r"^\[(\d+)\]", user_msg, __import__("re").M)]
                claims = [{"id": i, "sentence": "Strict walk-forward verification halves false discoveries in autonomous factor loops."} for i in ids]
                return 200, {"choices": [{"message": {"content": json.dumps({"claims": claims})}}]}
            if "TODAY'S HIGH-SCORING CHALLENGERS" in user_msg:
                promos = [{
                    "challenger_id": 1,
                    "displace_key": None,
                    "reason": "Direct walk-forward control for autonomous financial research loops.",
                }]
                return 200, {"choices": [{"message": {"content": json.dumps({"promotions": promos})}}]}
            return 500, {"error": {"code": 500, "message": "unexpected prompt"}}

        srv = self._start_mock_openrouter(responder)
        old_model, old_url = triage_mod.MODEL, triage_mod.OPENROUTER
        try:
            triage_mod.MODEL = "mock/model:free"
            triage_mod.OPENROUTER = f"http://127.0.0.1:{srv.server_port}"

            candidates = [
                {
                    "key": "arxiv:2612.88001", "topic": "auto-research-investments",
                    "source": "arXiv", "source_detail": "arXiv",
                    "title": "Walk-Forward Guardrails for Autonomous Quant Agents",
                    "abstract": "Walk-forward verification cuts false discoveries in half across 200 agentic alpha loops.",
                    "link": "https://arxiv.org/abs/2612.88001", "published": "2026-12-29",
                },
                {
                    "key": "hn:1001", "topic": "auto-research-investments",
                    "source": "HN", "source_detail": "HN (example.com)",
                    "title": "Generic AI Hype Post",
                    "abstract": "AI is changing everything in finance soon.",
                    "link": "https://example.com/hype", "published": "2026-12-29",
                },
            ]
            with open(os.path.join(ROOT, "schema/triage.json"), encoding="utf-8") as f:
                t_schema = f.read()
            with open(os.path.join(ROOT, "schema/claim.json"), encoding="utf-8") as f:
                c_schema = f.read()
            with open(os.path.join(ROOT, "schema/best.json"), encoding="utf-8") as f:
                b_schema = f.read()

            scored = triage_mod.triage_all(candidates, self.cfg, t_schema)
            self.assertEqual(len(scored), 2)
            self.assertEqual(scored[0]["score"], 9)
            self.assertEqual(scored[1]["score"], 5)

            tape = claim_mod.build_tape(scored, self.cfg, c_schema, "2026-12-30")
            self.assertEqual(tape["version"], 2)
            t0 = tape["topics"][0]
            self.assertEqual(len(t0["newest"]), 1)
            self.assertEqual(t0["newest"][0]["key"], "arxiv:2612.88001")
            self.assertEqual(len(tape["topics"][1]["newest"]), 0)

            # Copy seeded best/ into tmp and run update-best
            best_dir = os.path.join(self.tmp, "best")
            shutil.copytree(os.path.join(ROOT, "best"), best_dir)
            changed = update_best.update_all(tape, self.cfg, best_dir, b_schema)
            self.assertEqual(changed, 1)
            self.assertEqual(len(t0["best_updated"]), 1)
            self.assertEqual(t0["best_updated"][0]["promoted"], "arxiv:2612.88001")

            with open(os.path.join(best_dir, "auto-research-investments.json"), encoding="utf-8") as f:
                updated_best = json.load(f)
            self.assertEqual(len(updated_best["items"]), 7)
            self.assertEqual(updated_best["items"][0]["key"], "arxiv:2612.88001")

            # Render HTML + RSS (with a legacy v1 tape alongside to prove backward compatibility)
            best_map = render_mod.load_best_map(best_dir, self.cfg)
            html_out = render_mod.page(tape, best_map, self.cfg)
            self.assertIn("Auto-Research for Investments", html_out)
            self.assertIn("Judgmental Forecasting", html_out)
            self.assertIn("Building a Harness for Fundamental Investments", html_out)
            self.assertIn("★ promoted", html_out)
            self.assertIn("Nothing new cleared the bar today.", html_out)

            legacy_v1 = {
                "date": "2026-12-29", "scanned": 10, "lanes": ["arXiv"],
                "items": [{"key": "2612.11111", "source": "arXiv", "link": "https://arxiv.org/abs/2612.11111",
                           "title": "Legacy Paper", "claim": "Legacy claim."}],
            }
            rss_out = render_mod.feed([tape, legacy_v1], self.cfg)
            root = ET.fromstring(rss_out.encode("utf-8"))
            self.assertEqual(len(root.findall("./channel/item")), 2)

            # Digest issue markdown (no vote checkboxes!)
            md = digest_issue.body(tape, best_map, self.cfg, ["judge: mock/model:free"])
            self.assertIn("## 1. Auto-Research for Investments", md)
            self.assertIn("### Newest (1 of 2 scanned)", md)
            self.assertIn("### Best (7/8 evergreen canon)", md)
            self.assertNotIn("- [ ]", md)
            self.assertIn("judge: mock/model:free", md)
        finally:
            triage_mod.MODEL, triage_mod.OPENROUTER = old_model, old_url
            srv.shutdown()
            srv.server_close()

    def test_claim_hard_rules(self):
        self.assertEqual(claim_mod.check("Good one-sentence claim with concrete numbers."), "")
        self.assertEqual(claim_mod.check("First part; second part."), "semicolon")
        self.assertEqual(claim_mod.check("This paper introduces a method."), "banned opener")
        self.assertEqual(claim_mod.check("A groundbreaking system beats baselines."), "hype word")
        self.assertEqual(claim_mod.check("Sentence one ends here. Sentence two starts here."), "more than one sentence")
        self.assertIn("max 25", claim_mod.check("word " * 26))

    def test_best_refuses_pinned_displacement(self):
        best_items = [{"key": "k1", "title": "Pinned", "claim": "c", "pinned": True}]
        chals = [{"key": "k2", "title": "New", "claim": "c2", "score": 9}]
        proc = subprocess.CompletedProcess(
            [], 0,
            json.dumps({"structured_output": {"promotions": [
                {"challenger_id": 1, "displace_key": "k1", "reason": "try displace pinned"}
            ]}}),
            "",
        )
        with self.assertRaises(triage_mod.Retry):
            update_best.parse_promotions(proc, chals, best_items, cap=1)

    def test_openrouter_429_is_fatal(self):
        srv = self._start_mock_openrouter(lambda _: (429, {"error": {"code": 429, "message": "rate limited"}}))
        old_model, old_url = triage_mod.MODEL, triage_mod.OPENROUTER
        try:
            triage_mod.MODEL = "mock/model:free"
            triage_mod.OPENROUTER = f"http://127.0.0.1:{srv.server_port}"
            with self.assertRaises(triage_mod.Fatal):
                triage_mod.call("hi", '{"type":"object"}', "sys")
        finally:
            triage_mod.MODEL, triage_mod.OPENROUTER = old_model, old_url
            srv.shutdown()
            srv.server_close()


class TestLanes(unittest.TestCase):
    def test_dead_days_counts_correctly(self):
        tmp = tempfile.mkdtemp()
        try:
            for d, srcs in (
                ("2026-12-27", ["arXiv", "SSRN"]),
                ("2026-12-28", ["SSRN"]),
                ("2026-12-29", ["SSRN"]),
                ("2026-12-30", ["SSRN"]),
            ):
                with open(os.path.join(tmp, f"{d}.json"), "w", encoding="utf-8") as f:
                    json.dump([{"source": s} for s in srcs], f)
            self.assertEqual(lane_mod.dead_days(tmp, "arXiv"), 3)
            self.assertEqual(lane_mod.dead_days(tmp, "SSRN"), 0)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
