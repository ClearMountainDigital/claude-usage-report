"""Standard-library tests: python3 -m unittest discover -s tests

They check the money first (prices, limit windows, web search fees), then
that a whole page builds from a made-up log with nothing left unfilled.
Nothing here reads your own logs or ~/.claude.json.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_usage as cu  # noqa: E402


def toks(i=0, o=0, w5=0, w1=0, r=0):
    return {"input": i, "output": o, "cache_write_5m": w5, "cache_write_1h": w1, "cache_read": r}


class Prices(unittest.TestCase):
    """Each case is worked from the published price list."""

    def check(self, got, want):
        self.assertAlmostEqual(got, want, places=9)

    def test_docs_worked_example(self):
        # 10k uncached input + 40k cache read + 15k output on Opus 5.5 = $0.348
        self.check(cu.request_cost("claude-opus-5-5", toks(i=10_000, r=40_000, o=15_000)), 0.348)

    def test_cache_writes_by_lifetime(self):
        self.check(cu.request_cost("claude-opus-5-5", toks(w5=1_000_000)), 5.0)   # 1.25x input
        self.check(cu.request_cost("claude-opus-5-5", toks(w1=1_000_000)), 8.0)   # 2x input

    def test_cache_read_ratio_differs_by_model(self):
        self.check(cu.request_cost("claude-fable-5-2", toks(r=1_000_000)), 0.20)  # 0.025x
        self.check(cu.request_cost("claude-sonnet-5-5", toks(r=1_000_000)), 0.10)  # 0.05x

    def test_fast_mode(self):
        self.check(cu.request_cost("claude-opus-5-5", toks(o=1_000_000), speed="fast"), 40.0)
        self.check(cu.request_cost("claude-opus-5-5", toks(r=1_000_000), speed="fast"), 0.40)

    def test_haiku_long_prompt(self):
        self.check(cu.request_cost("claude-haiku-5-5", toks(i=50_000, o=1_000)), 0.0055)
        self.check(cu.request_cost("claude-haiku-5-5", toks(i=50_000, r=60_000, o=1_000)),
                   0.025 + 0.003 + 0.0025)

    def test_us_geo(self):
        self.check(cu.request_cost("claude-sonnet-5-5", toks(i=1_000_000), geo="us"), 2.2)

    def test_dated_and_unknown_ids(self):
        self.check(cu.request_cost("claude-haiku-4-5-20251001", toks(o=1_000_000)), 5.0)
        self.assertFalse(cu.known_model("claude-opus-9"))
        # unknown models fall back to the default row
        self.check(cu.request_cost("claude-opus-9", toks(o=1_000_000)),
                   cu.request_cost(cu.DEFAULT_MODEL, toks(o=1_000_000)))

    def test_tiers(self):
        self.assertEqual(cu.tier_of("claude-fable-5-2"), "premium")
        self.assertEqual(cu.tier_of("claude-opus-5-5"), "standard")
        self.assertEqual(cu.tier_of("claude-sonnet-5-5"), "economy")
        self.assertEqual(cu.tier_of("claude-haiku-5-5"), "economy")
        self.assertEqual(cu.tier_of("something-else"), "standard")


class LimitWindows(unittest.TestCase):
    def test_current_and_heaviest(self):
        now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
        ev = [
            (now - timedelta(hours=30), 4.0),
            (now - timedelta(hours=28), 5.0),   # heaviest 5 hours: these two = 9.0
            (now - timedelta(hours=2), 1.0),
            (now - timedelta(hours=1), 2.0),    # last 5 hours = 3.0
            (now - timedelta(days=9), 100.0),   # outside the last 7 days
        ]
        w = cu.limit_windows(ev, now=now)
        self.assertAlmostEqual(w["five_hour"]["current"], 3.0)
        self.assertAlmostEqual(w["seven_day"]["current"], 12.0)
        self.assertAlmostEqual(w["seven_day"]["peak"], 100.0)
        ev = ev[:-1]
        w = cu.limit_windows(ev, now=now)
        self.assertAlmostEqual(w["five_hour"]["peak"], 9.0)
        self.assertEqual(w["five_hour"]["peak_start"], now - timedelta(hours=30))
        self.assertAlmostEqual(w["seven_day"]["peak"], 12.0)

    def test_empty(self):
        w = cu.limit_windows([])
        self.assertEqual(w["five_hour"]["peak"], 0.0)
        self.assertIsNone(w["five_hour"]["peak_start"])


def write_logs(root):
    """A small made-up transcript tree with two projects and three models."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = {
        "proj-a": [("claude-opus-5-5", 10), ("claude-sonnet-5-5", 6)],
        "proj-b": [("claude-fable-5-2", 4), ("claude-haiku-5-5", 3)],
    }
    n = 0
    for project, mix in rows.items():
        d = os.path.join(root, project)
        os.makedirs(d)
        with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
            for model, count in mix:
                for k in range(count):
                    n += 1
                    usage = {
                        "input_tokens": 20, "output_tokens": 800,
                        "cache_creation_input_tokens": 3_000,
                        "cache_creation": {"ephemeral_1h_input_tokens": 2_000,
                                           "ephemeral_5m_input_tokens": 1_000},
                        "cache_read_input_tokens": 20_000 + k * 5_000,
                    }
                    if n == 1:
                        usage["server_tool_use"] = {"web_search_requests": 3}
                    ts = now - timedelta(hours=n * 7)
                    fh.write(json.dumps({
                        "timestamp": ts.isoformat().replace("+00:00", "Z"),
                        "message": {"id": "m{}".format(n), "model": model, "usage": usage},
                    }) + "\n")
                    # a streamed duplicate of the same reply must count once
                    if k == 0:
                        fh.write(json.dumps({
                            "timestamp": ts.isoformat().replace("+00:00", "Z"),
                            "message": {"id": "m{}".format(n), "model": model, "usage": usage},
                        }) + "\n")
    return n


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cur-test-")
        cls.replies = write_logs(cls.tmp)
        cls.saved = (cu.detect_plan, cu.group_for, cu.resolve_project_path)
        cu.detect_plan = lambda: {"kind": "subscription", "label": "Claude subscription",
                                  "limits": [], "limits_age_h": None, "extra_usage": None}
        cu.group_for = lambda resolved, encoded, base: ("Group " + encoded, encoded)
        cu.resolve_project_path = lambda encoded: (None, encoded)
        cls.data = cu.collect(cls.tmp, 30)
        cls.html = cu.build_html(cls.data, 30)

    @classmethod
    def tearDownClass(cls):
        cu.detect_plan, cu.group_for, cu.resolve_project_path = cls.saved
        shutil.rmtree(cls.tmp)

    def test_counts_each_reply_once(self):
        self.assertEqual(self.data["responses"], self.replies)

    def test_web_search_fee(self):
        self.assertEqual(self.data["web_searches"], 3)
        self.assertAlmostEqual(self.data["web_search_cost"], 0.03)

    def test_total_is_sum_of_replies(self):
        want = 0.0
        for path in (os.path.join(self.tmp, p, "s.jsonl") for p in ("proj-a", "proj-b")):
            seen = set()
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    obj = json.loads(line)
                    m = obj["message"]
                    if m["id"] in seen:
                        continue
                    seen.add(m["id"])
                    u = m["usage"]
                    want += cu.request_cost(m["model"], toks(
                        i=u["input_tokens"], o=u["output_tokens"],
                        w5=u["cache_creation"]["ephemeral_5m_input_tokens"],
                        w1=u["cache_creation"]["ephemeral_1h_input_tokens"],
                        r=u["cache_read_input_tokens"]))
        want += 3 * cu.WEB_SEARCH_PER_1K / 1000
        self.assertAlmostEqual(self.data["grand_cost"], want, places=9)

    def test_page_is_complete_and_static(self):
        self.assertNotRegex(self.html, r"__[A-Z0-9_]+__")
        body = self.html.split("<body>", 1)[1]
        # no str.format field left unfilled in the markup
        self.assertIsNone(re.search(r"\{[a-z_][a-z_0-9:.]*\}", body))
        self.assertNotIn("<script", self.html.lower())
        self.assertIn("API-equivalent spend", self.html)

    def test_subscription_leads_with_limit_windows(self):
        self.assertIn("Usage in your limit windows", self.html)
        self.assertIn("/usage", self.html)


if __name__ == "__main__":
    unittest.main()
