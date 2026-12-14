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


def a_day_ago():
    """Sample replies are stamped from here back. The period ends with yesterday
    (see collect), so a reply stamped "now" would fall outside it."""
    return datetime.now(timezone.utc) - timedelta(days=1)


def write_logs(root):
    """A small made-up transcript tree with two projects and three models."""
    now = a_day_ago().replace(microsecond=0)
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
        cls.saved = (cu.detect_plan, cu.name_projects, cu.resolve_project_path)
        cu.detect_plan = lambda *a: {"kind": "subscription", "label": "Claude subscription",
                                  "limits": [], "limits_age_h": None, "extra_usage": None}
        cu.name_projects = lambda real: {p: ("Group " + p, p) for p in real}
        cu.resolve_project_path = lambda encoded: (None, encoded)
        cls.data = cu.collect(cls.tmp, 30)
        cls.html = cu.build_html(cls.data, 30)

    @classmethod
    def tearDownClass(cls):
        cu.detect_plan, cu.name_projects, cu.resolve_project_path = cls.saved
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
        self.assertIn("Cost at API prices", self.html)

    def test_subscription_leads_with_limit_windows(self):
        self.assertIn("Your Use in Each Limit Period", self.html)
        self.assertIn("/usage", self.html)


def by_day_data(costs, end=None):
    """A minimal data dict for analyse(): one cost per day, ending on `end`."""
    # The period ends with yesterday: today isn't over (see collect).
    end = end or datetime.now().astimezone().date() - timedelta(days=1)
    days = [end - timedelta(days=len(costs) - 1 - i) for i in range(len(costs))]
    by_day = {d: c for d, c in zip(days, costs) if c}
    return {"by_day": by_day, "grand_cost": sum(costs), "last_day": end}


class Analysis(unittest.TestCase):
    def test_window_ends_on_the_last_day_not_on_the_last_busy_day(self):
        # busy for 7 days, then quiet for the last 14
        a = cu.analyse(by_day_data([10.0] * 7 + [0.0] * 14))
        self.assertEqual(a["span"][-1],
                         datetime.now().astimezone().date() - timedelta(days=1))
        self.assertEqual(a["rate7"], 0.0)
        self.assertEqual(a["idle"], 14)

    def test_halves_compared_per_day(self):
        # steady $10/day over an odd number of days is steady, not climbing
        a = cu.analyse(by_day_data([10.0] * 3))
        self.assertAlmostEqual(a["ratio"], 1.0)
        title, _ = cu.verdict(a, {})
        self.assertIn("About the Same", title)

    def test_single_day(self):
        a = cu.analyse(by_day_data([7.0]))
        title, body = cu.verdict(a, {})
        self.assertIn("One Day Has Use", title)
        self.assertNotIn("first 0 days", body)

    def test_peak_compared_with_the_week_before_it(self):
        costs = [10.0] * 9 + [200.0] + [5.0] * 10
        a = cu.analyse(by_day_data(costs))
        notes = cu.build_cadence(a)[5]
        self.assertIn("20.0", notes)   # $200 against the $10 days before it


class CacheSaving(unittest.TestCase):
    def test_write_premium_is_subtracted(self):
        tmp = tempfile.mkdtemp(prefix="cur-cache-")
        try:
            d = os.path.join(tmp, "p")
            os.makedirs(d)
            ts = a_day_ago().isoformat().replace("+00:00", "Z")
            usage = {"input_tokens": 0, "output_tokens": 0,
                     "cache_creation_input_tokens": 1_000_000,
                     "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000,
                                        "ephemeral_5m_input_tokens": 0},
                     "cache_read_input_tokens": 1_000_000}
            with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"timestamp": ts, "message": {
                    "id": "m1", "model": "claude-opus-5-5", "usage": usage}}) + "\n")
            data = cu.collect(tmp, 30)
        finally:
            shutil.rmtree(tmp)
        # read saves 4.00 - 0.20 = 3.80; the 1-hour write costs 8.00 - 4.00 = 4.00 extra
        self.assertAlmostEqual(data["cache_saved"], 3.80 - 4.00)


def names(real, home=None):
    """name_projects() with the home folder set to `home` for the call."""
    saved = cu.Path.home
    try:
        if home:
            cu.Path.home = staticmethod(lambda: cu.Path(home))
        return cu.name_projects(real)
    finally:
        cu.Path.home = saved


def shown(result):
    return " ".join(g + " " + c for g, c in result.values())


class Folders(unittest.TestCase):
    def test_project_at_the_base_stays_in_the_tree(self):
        paths = ["/x/Documents", "/x/Documents/Projects/a", "/x/Documents/Projects/b"]
        self.assertEqual(cu.choose_base(paths), "/x/Documents")

    def test_unresolved_windows_name_is_not_grouped_under_the_drive(self):
        group, child = names({"C--Users-me-app": None})["C--Users-me-app"]
        self.assertNotEqual(group, "C")
        self.assertNotIn("me", child.split())


ENV_KEYS = ("ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR")


class Plan(unittest.TestCase):
    def detect(self, cfg, env=None):
        """detect_plan() on a made-up home folder, with only `env` set of the
        variables it reads, so your own settings never leak into a test."""
        home = tempfile.mkdtemp(prefix="cur-home-")
        saved = cu.Path.home
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        os.environ.update(env or {})
        try:
            with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            return cu.detect_plan()
        finally:
            cu.Path.home = saved
            for k, v in saved_env.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(home)

    def test_any_subscription_billing_type(self):
        plan = self.detect({"oauthAccount": {"billingType": "apple_subscription"}})
        self.assertEqual(plan["kind"], "subscription")

    def test_stale_limits_are_dropped(self):
        now_ms = datetime.now(timezone.utc).timestamp() * 1000
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        fresh = self.detect({"cachedUsageUtilization": {"fetchedAtMs": now_ms, "utilization": {
            "five_hour": {"utilization": 92, "resets_at": past},
            "seven_day": {"utilization": 40, "resets_at": future}}}})
        self.assertEqual([l["label"] for l in fresh["limits"]], ["7-day limit"])
        old = self.detect({"cachedUsageUtilization": {
            "fetchedAtMs": now_ms - 3 * 86400 * 1000, "utilization": {
                "five_hour": {"utilization": 92}, "seven_day": {"utilization": 40}}}})
        self.assertEqual([l["label"] for l in old["limits"]], ["7-day limit"])


class SecondReview(unittest.TestCase):
    def test_base_at_root_still_groups(self):
        self.assertEqual(cu.choose_base(["/srv/app", "/opt/tool"]), "/")
        got = names({"a": "/Users/me/app", "b": "/opt/tool"}, home="/Users/me")
        self.assertEqual(got["b"][0], "opt")

    def test_temp_root_is_scratch(self):
        self.assertTrue(cu._is_scratch("/private/tmp"))

    def test_deleted_folder_hides_the_home_folder(self):
        enc = cu._encode("/Users/zzuser") + "-Documents-old-app"
        got = names({enc: cu.project_path(enc, cu.Counter())}, home="/Users/zzuser")
        self.assertNotIn("zzuser", shown(got))

    def test_home_folder_is_shown_as_tilde(self):
        got = names({"x": "/Users/zzuser"}, home="/Users/zzuser")
        self.assertNotIn("zzuser", shown(got))
        self.assertTrue(got["x"][0].startswith("~"))

    def test_odd_effort_value_does_not_stop_the_report(self):
        tmp = tempfile.mkdtemp(prefix="cur-effort-")
        try:
            d = os.path.join(tmp, "p")
            os.makedirs(d)
            ts = a_day_ago().isoformat().replace("+00:00", "Z")
            with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"timestamp": ts, "effort": {"level": "high"}, "message": {
                    "id": "m1", "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
            data = cu.collect(tmp, 30)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["responses"], 1)

    def test_short_period_still_has_full_limit_periods(self):
        # --days 2 reads the last 7 days for the 7-day figures, so they are never too low.
        tmp = tempfile.mkdtemp(prefix="cur-short-")
        try:
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            now = a_day_ago()
            with open(path, "w", encoding="utf-8") as fh:
                for i, when in enumerate((now - timedelta(days=5), now - timedelta(minutes=1))):
                    fh.write(json.dumps({
                        "timestamp": when.isoformat().replace("+00:00", "Z"),
                        "message": {"id": "m{}".format(i), "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 0, "output_tokens": 1_000_000}}})
                             + "\n")
            data = cu.collect(tmp, 2)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["responses"], 1)
        self.assertAlmostEqual(data["windows"]["seven_day"]["current"], 40.0)
        self.assertIn("7 days", cu.build_window_cells(data))


class ThirdReview(unittest.TestCase):
    def test_home_folder_name_hidden_when_base_is_above_it(self):
        got = names({"a": "/zzroot/zzuser/code/app", "b": "/zzroot/other"},
                    home="/zzroot/zzuser")
        self.assertNotIn("zzuser", shown(got))
        self.assertEqual(got["a"][0], "code")

    def test_one_fast_reply_is_not_urgent(self):
        data = {"speeds": {"fast": 1, "standard": 9999}}
        self.assertEqual(cu.check_fast_mode(data, {}, {}).severity, "low")
        data = {"speeds": {"fast": 100, "standard": 900}}
        self.assertEqual(cu.check_fast_mode(data, {}, {}).severity, "high")

    def test_session_depth_counts_replies_before_the_window(self):
        tmp = tempfile.mkdtemp(prefix="cur-depth-")
        try:
            d = os.path.join(tmp, "p")
            os.makedirs(d)
            now = a_day_ago()
            with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
                for i in range(40):
                    when = now - timedelta(days=9) if i < 30 else now - timedelta(hours=40 - i)
                    fh.write(json.dumps({
                        "timestamp": when.isoformat().replace("+00:00", "Z"),
                        "message": {"id": "m{}".format(i), "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        # the 10 replies in the window are replies 31-40 of the session
        self.assertEqual(data["turn_bands"][(1, 10)]["n"], 0)
        self.assertEqual(data["responses"], 10)


class FourthReview(unittest.TestCase):
    def test_sparkline_parts_are_even(self):
        start = datetime(2026, 1, 1).date()
        span = [start + timedelta(days=i) for i in range(31)]
        sizes = [len(b) for b in cu.spark_buckets(span)]
        self.assertEqual(sum(sizes), 31)
        self.assertLessEqual(max(sizes) - min(sizes), 1)

    def test_cache_finding_follows_the_saving(self):
        # 5 reads per write saves a lot of money: no "isn't paying off" warning
        data = {"tt_tokens": {"cache_write": 1_000_000, "cache_read": 5_000_000},
                "cache_saved": 4.0, "cache_plain": 6.0, "grand_cost": 10.0}
        f = cu.check_cache(data, {}, {})
        self.assertTrue(f is None or f.severity == "good")
        # writes that are never re-read lose money
        data = {"tt_tokens": {"cache_write": 1_000_000, "cache_read": 100_000},
                "cache_saved": -0.2, "cache_plain": 1.1, "grand_cost": 10.0}
        self.assertEqual(cu.check_cache(data, {}, {}).severity, "medium")

    def test_falling_cost_is_not_called_a_trend(self):
        a = cu.analyse(by_day_data([10.0] * 10 + [1.0] * 8 + [30.0] + [1.0]))
        title, body = cu.verdict(a, {})
        self.assertIn("Going Down", title)
        self.assertNotIn("real trend", body)

    def test_one_busy_day_is_not_a_trend(self):
        a = cu.analyse(by_day_data([5.0] * 18 + [100.0] + [5.0]))
        _, body = cu.verdict(a, {})
        self.assertNotIn("real trend", body)
        self.assertIn("one busy day", body)

    def test_api_key_alongside_subscription_is_mentioned(self):
        plan = Plan.detect(None, {"oauthAccount": {"billingType": "stripe_subscription"}},
                           env={"ANTHROPIC_API_KEY": "test-not-a-key"})
        self.assertTrue(plan.get("api_key_set"))
        data = {"days": 30, "windows": {}}
        saved_cells = cu.build_window_cells
        cu.build_window_cells = lambda d: ""
        try:
            banner = cu.build_plan_banner(plan, data)
        finally:
            cu.build_window_cells = saved_cells
        self.assertIn("ANTHROPIC_API_KEY", banner)

    def test_y_axis_matches_the_bars(self):
        html = cu.TEMPLATE.replace("__LABELPAD__", str(cu.CHART_LABEL_PAD))
        rule = re.search(r"\.yaxis\{[^}]*\}", html).group(0)
        self.assertIn("padding-top:{}px".format(cu.CHART_LABEL_PAD), rule)

    def test_home_reached_through_a_link_is_hidden(self):
        # not in the system temp folder: the report names those "Sandbox worktrees"
        tmp = os.path.realpath(tempfile.mkdtemp(
            prefix="cur-link-", dir=os.path.dirname(os.path.abspath(__file__))))
        saved = cu.Path.home
        try:
            real = os.path.join(tmp, "real", "zzusername")
            os.makedirs(os.path.join(real, "app"))
            os.symlink(os.path.join(tmp, "real"), os.path.join(tmp, "link"))
            cu.Path.home = staticmethod(lambda: cu.Path(os.path.join(tmp, "link", "zzusername")))
            got = cu.name_projects({"a": os.path.join(real, "app")})
        finally:
            cu.Path.home = saved
            shutil.rmtree(tmp)
        self.assertNotIn("zzusername", shown(got))

    def test_partial_match_above_home_hides_the_user_name(self):
        # Only part of the folder is found: no guessed name reaches the page.
        enc = "-zzroot-zzusername-Documents-app"
        got = names({enc: cu.project_path(enc, cu.Counter())}, home="/zzroot/zzusername")
        self.assertNotIn("zzusername", shown(got))


class FifthReview(unittest.TestCase):
    def test_caching_card_and_advice_agree(self):
        # $5 saved on $50 of cached tokens is only 10% off: the advice warns,
        # so the card must not say caching is doing its job.
        data = {"tt_tokens": {"cache_write": 1_000_000, "cache_read": 200_000},
                "cache_saved": 5.0, "cache_plain": 50.0, "grand_cost": 500.0}
        self.assertEqual(cu.check_cache(data, {}, {}).severity, "medium")
        a = {"daily": [1.0] * 10, "mean": 50.0, "pace": 1500.0}
        kpis = cu.build_kpis(a, data, 50.0, cu.cache_share(data))
        self.assertNotIn("doing its job", kpis)

    def test_subagent_replies_do_not_deepen_the_main_session(self):
        tmp = tempfile.mkdtemp(prefix="cur-lanes-")
        try:
            d = os.path.join(tmp, "p")
            os.makedirs(d)
            now = a_day_ago()
            rows = [False] * 10 + [True] * 40 + [False]
            with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
                for i, side in enumerate(rows):
                    when = now - timedelta(minutes=len(rows) - i)
                    fh.write(json.dumps({
                        "timestamp": when.isoformat().replace("+00:00", "Z"),
                        "isSidechain": side,
                        "message": {"id": "m{}".format(i), "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        # The main session has 11 replies and the subagent 40: none is past the 40th.
        deep = sum(b["n"] for band, b in data["turn_bands"].items() if band[0] > 40)
        self.assertEqual(deep, 0)

    def test_odd_settings_file_does_not_stop_the_report(self):
        plan = Plan.detect(None, {"oauthAccount": {"billingType": 1},
                                  "cachedUsageUtilization": {"utilization": []}})
        self.assertEqual(plan["limits"], [])
        plan = Plan.detect(None, [1, 2, 3])
        self.assertEqual(plan["kind"], "unknown")


def write_replies(path, rows):
    """rows: (session id, agent id or None) per reply, one minute apart, ending now."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    now = a_day_ago()
    with open(path, "a", encoding="utf-8") as fh:
        for i, (sid, agent) in enumerate(rows):
            obj = {"timestamp": (now - timedelta(minutes=len(rows) - i)).isoformat()
                   .replace("+00:00", "Z"),
                   "sessionId": sid, "isSidechain": agent is not None,
                   "message": {"id": "{}-{}-{}-{}".format(path, sid, agent, i),
                               "model": "claude-opus-5-5",
                               "usage": {"input_tokens": 1, "output_tokens": 1}}}
            if agent and agent is not True:     # True: a subagent reply with no id
                obj["agentId"] = agent
            fh.write(json.dumps(obj) + "\n")


class SixthReview(unittest.TestCase):
    def test_subagent_files_belong_to_their_session(self):
        tmp = tempfile.mkdtemp(prefix="cur-sess-")
        try:
            proj = os.path.join(tmp, "p")
            write_replies(os.path.join(proj, "s1.jsonl"), [("s1", None)] * 3)
            for n in range(5):
                write_replies(os.path.join(proj, "s1", "subagents", "agent-{}.jsonl".format(n)),
                              [("s1", "a{}".format(n))] * 2)
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["sessions"], 1)

    def test_each_subagent_counts_its_own_depth(self):
        tmp = tempfile.mkdtemp(prefix="cur-agents-")
        try:
            rows = [("s1", "a{}".format(n)) for n in range(6) for _ in range(10)]
            write_replies(os.path.join(tmp, "p", "s1.jsonl"), rows)
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        deep = sum(b["n"] for band, b in data["turn_bands"].items() if band[0] > 10)
        self.assertEqual(deep, 0)

    def test_one_folder_elsewhere_keeps_home_projects_apart(self):
        saved = cu.Path.home
        try:
            cu.Path.home = staticmethod(lambda: cu.Path("/zzroot/zzuser"))
            paths = ["/zzroot/zzuser/Documents/A", "/zzroot/zzuser/Documents/B",
                     "/zzroot/zzuser/code/C", "/Volumes/Ext/D"]
            got = cu.name_projects({p: p for p in paths})
            groups = {p: got[p][0] for p in paths}
        finally:
            cu.Path.home = saved
        self.assertEqual(groups["/zzroot/zzuser/Documents/A"], "Documents")
        self.assertEqual(groups["/zzroot/zzuser/code/C"], "code")
        self.assertNotIn("zzuser", "".join(groups.values()))


class SeventhReview(unittest.TestCase):
    def test_old_user_name_is_hidden(self):
        # A renamed account: the logs name a home folder that no longer exists.
        enc = "-Users-zzoldname-Documents-app"
        got = names({"logged": "/Users/zzoldname/Documents/app",
                     enc: cu.project_path(enc, cu.Counter())}, home="/Users/zznewname")
        self.assertNotIn("zzoldname", shown(got))
        self.assertEqual(got["logged"], ("Documents", "app"))

    def test_short_period_has_no_week_on_week_change(self):
        last = datetime(2026, 12, 13).date()
        span = [last - timedelta(days=9 - i) for i in range(10)]
        by_day = {d: 10.0 for d in span}
        self.assertEqual(cu.week_change(by_day, span, span[0]), None)
        span = [last - timedelta(days=20 - i) for i in range(21)]
        by_day = {d: 10.0 for d in span}
        self.assertEqual(cu.week_change(by_day, span, span[0]), 0.0)

    def test_first_week_label_starts_at_the_period(self):
        # Sunday Nov 9 week, period starts Friday Nov 13
        label = cu.week_label(datetime(2026, 11, 9).date(), datetime(2026, 11, 13).date(),
                              datetime(2026, 12, 13).date())
        self.assertTrue(label.startswith("Nov 13"), label)

    def test_old_subagents_without_ids_count_their_own_depth(self):
        tmp = tempfile.mkdtemp(prefix="cur-oldagents-")
        try:
            rows = []
            for _ in range(6):
                rows += [("s1", None)] * 2 + [("s1", True)] * 10
            write_replies(os.path.join(tmp, "p", "s1.jsonl"), rows)
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        deep = sum(b["n"] for band, b in data["turn_bands"].items() if band[0] > 25)
        self.assertEqual(deep, 0)

    def test_claude_dir_above_projects(self):
        tmp = tempfile.mkdtemp(prefix="cur-above-")
        try:
            for name in ("-a-one", "-a-two"):
                write_replies(os.path.join(tmp, "projects", name, "s.jsonl"), [("s", None)])
            saved = cu.resolve_project_path
            cu.resolve_project_path = lambda encoded: (None, encoded)
            try:
                data = cu.collect(tmp, 7)
            finally:
                cu.resolve_project_path = saved
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(len(data["projects"]), 2)

    def test_plan_comes_from_the_config_folder(self):
        home = tempfile.mkdtemp(prefix="cur-home2-")
        conf = tempfile.mkdtemp(prefix="cur-conf-")
        saved_home, saved_env = cu.Path.home, os.environ.get("CLAUDE_CONFIG_DIR")
        try:
            with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"oauthAccount": {"billingType": "stripe_subscription"}}, fh)
            with open(os.path.join(conf, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"oauthAccount": {"billingType": "zz_other_billing"}}, fh)
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            os.environ["CLAUDE_CONFIG_DIR"] = conf
            from_env = cu.detect_plan()
            del os.environ["CLAUDE_CONFIG_DIR"]
            from_logs = cu.detect_plan(os.path.join(conf, "projects"))
        finally:
            cu.Path.home = saved_home
            if saved_env is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = saved_env
            shutil.rmtree(home)
            shutil.rmtree(conf)
        self.assertEqual(from_env["kind"], "other")
        self.assertEqual(from_logs["kind"], "other")


class SeventhReviewFollowUp(unittest.TestCase):
    def test_stray_file_in_dot_claude_does_not_hide_the_plan(self):
        # Without CLAUDE_CONFIG_DIR, Claude Code keeps its settings in ~/.claude.json.
        # A leftover ~/.claude/.claude.json must not win over it.
        home = tempfile.mkdtemp(prefix="cur-home3-")
        saved_home, saved_env = cu.Path.home, os.environ.pop("CLAUDE_CONFIG_DIR", None)
        try:
            os.makedirs(os.path.join(home, ".claude", "projects"))
            with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"oauthAccount": {"billingType": "stripe_subscription"}}, fh)
            with open(os.path.join(home, ".claude", ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"leftover": True}, fh)
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            plan = cu.detect_plan(os.path.join(home, ".claude", "projects"))
        finally:
            cu.Path.home = saved_home
            if saved_env is not None:
                os.environ["CLAUDE_CONFIG_DIR"] = saved_env
            shutil.rmtree(home)
        self.assertEqual(plan["kind"], "subscription")

    def test_one_day_week_label(self):
        d = datetime(2026, 12, 13).date()
        self.assertEqual(cu.week_label(d, d, d), cu.fmt_day(d))


class EighthReview(unittest.TestCase):
    def test_exact_path_from_the_logs(self):
        # "john.smith" codes to "john-smith": only the logged path says where the name ends.
        enc = "-Users-john-smith-repo"
        path = cu.project_path(enc, cu.Counter({"/Users/john.smith/repo": 3, "/tmp/x": 9}))
        self.assertEqual(path, "/Users/john.smith/repo")
        got = names({enc: path}, home="/Users/zzme")
        self.assertNotIn("john", shown(got))
        self.assertNotIn("smith", shown(got))

    def test_other_systems_home_folders_are_hidden(self):
        got = names({"a": "/home/bob/code/api", "b": "C:\\Users\\john.smith\\repo",
                     "c": "/root/tools"}, home="/Users/zzme")
        for name in ("bob", "john", "smith", "root"):
            self.assertNotIn(name, shown(got))

    def test_copied_logs_do_not_borrow_this_computers_plan(self):
        home = tempfile.mkdtemp(prefix="cur-home4-")
        copy = tempfile.mkdtemp(prefix="cur-copy-")
        saved = cu.Path.home
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"oauthAccount": {"billingType": "stripe_subscription"}}, fh)
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            plan = cu.detect_plan(os.path.join(copy, "projects"))
        finally:
            cu.Path.home = saved
            for k, v in saved_env.items():
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(home)
            shutil.rmtree(copy)
        self.assertEqual(plan["kind"], "unknown")

    def test_plan_tests_ignore_your_environment(self):
        plan = Plan.detect(None, [1, 2, 3], env={})
        saved = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "test-not-a-key"
        try:
            again = Plan.detect(None, [1, 2, 3])
        finally:
            if saved is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = saved
        self.assertEqual(plan["kind"], "unknown")
        self.assertEqual(again["kind"], "unknown")


class NinthReview(unittest.TestCase):
    def test_period_starts_at_midnight(self):
        # A reply on the day before the period must not count, or the period
        # gains a day and its first week label runs backwards.
        tmp = tempfile.mkdtemp(prefix="cur-midnight-")
        try:
            yesterday = datetime.now().astimezone().date() - timedelta(days=1)
            first = yesterday - timedelta(days=2)
            before = (datetime.combine(first, datetime.min.time()).astimezone()
                      - timedelta(minutes=1))
            after = datetime.combine(first, datetime.min.time()).astimezone() + timedelta(minutes=1)
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                for i, when in enumerate((before, after)):
                    fh.write(json.dumps({
                        "timestamp": when.astimezone(timezone.utc).isoformat()
                        .replace("+00:00", "Z"),
                        "message": {"id": "m{}".format(i), "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
            data = cu.collect(tmp, 3)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["since"], first)
        self.assertEqual(data["responses"], 1)
        self.assertEqual(min(data["by_day"]), first)

    def run_plan(self, claude_dir_name, env=None):
        home = tempfile.mkdtemp(prefix="cur-home5-")
        saved = cu.Path.home
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        os.environ.update(env or {})
        try:
            with open(os.path.join(home, ".claude.json"), "w", encoding="utf-8") as fh:
                json.dump({"oauthAccount": {"billingType": "stripe_subscription"}}, fh)
            os.makedirs(os.path.join(home, claude_dir_name))
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            return cu.detect_plan(os.path.join(home, claude_dir_name))
        finally:
            cu.Path.home = saved
            for k, v in saved_env.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(home)

    def test_other_folders_in_home_do_not_borrow_this_computers_plan(self):
        self.assertEqual(self.run_plan(".claude-work")["kind"], "unknown")
        self.assertEqual(self.run_plan("projects")["kind"], "unknown")
        # nor this shell's API key
        plan = self.run_plan(".claude-work", env={"ANTHROPIC_API_KEY": "test-not-a-key"})
        self.assertEqual(plan["kind"], "unknown")
        self.assertFalse(plan.get("api_key_set"))
        # the usual folder still reads ~/.claude.json
        self.assertEqual(self.run_plan(os.path.join(".claude", "projects"))["kind"],
                         "subscription")

    def test_home_folders_on_other_disks_are_hidden(self):
        got = names({"a": "/mnt/c/Users/zzalice/code/app",
                     "b": "/Volumes/Backup/Users/zzbob/x"}, home="/Users/zzme")
        self.assertNotIn("zzalice", shown(got))
        self.assertNotIn("zzbob", shown(got))


class TenthReview(unittest.TestCase):
    def settings(self, make, env=None):
        home = os.path.realpath(tempfile.mkdtemp(prefix="cur-home6-"))
        saved = cu.Path.home
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            claude_dir = make(home)
            os.environ.update({k: v.format(home=home) for k, v in (env or {}).items()})
            return home, cu.settings_for(claude_dir)
        finally:
            cu.Path.home = saved
            for k, v in saved_env.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(home)

    def test_linked_projects_folder_is_still_this_computers(self):
        def make(home):
            target = os.path.join(home, "synced-disk", "claude-projects")
            os.makedirs(target)
            os.makedirs(os.path.join(home, ".claude"))
            os.symlink(target, os.path.join(home, ".claude", "projects"))
            return os.path.join(home, ".claude", "projects")
        home, (settings, local) = self.settings(make)
        self.assertTrue(local)
        self.assertEqual(settings, os.path.join(home, ".claude.json"))

    def test_config_dir_set_to_dot_claude_uses_its_own_file(self):
        def make(home):
            os.makedirs(os.path.join(home, ".claude", "projects"))
            return os.path.join(home, ".claude", "projects")
        home, (settings, local) = self.settings(
            make, env={"CLAUDE_CONFIG_DIR": "{home}/.claude"})
        self.assertTrue(local)
        self.assertEqual(settings, os.path.join(home, ".claude", ".claude.json"))

    def test_dot_claude_reads_only_its_projects_folder(self):
        tmp = tempfile.mkdtemp(prefix="cur-dot-")
        try:
            write_replies(os.path.join(tmp, "projects", "-a-one", "s.jsonl"), [("s", None)])
            write_replies(os.path.join(tmp, "jobs", "x", "copy.jsonl"), [("t", None)] * 3)
            saved = cu.resolve_project_path
            cu.resolve_project_path = lambda encoded: (None, encoded)
            try:
                data = cu.collect(tmp, 7)
            finally:
                cu.resolve_project_path = saved
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(len(data["projects"]), 1)
        self.assertEqual(data["responses"], 1)


class EleventhReview(unittest.TestCase):
    def test_resumed_session_depth_does_not_depend_on_file_order(self):
        # A resumed log copies the first log's 40 replies and adds 20: the new ones
        # are replies 41 to 60, whichever file is read first. Both name orders run,
        # so one of them always reads the original first.
        now = a_day_ago()

        def reply(i, mid):
            return json.dumps({
                "timestamp": (now - timedelta(minutes=100 - i)).isoformat()
                .replace("+00:00", "Z"),
                "message": {"id": mid, "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n"
        for original, resumed in (("a", "b"), ("b", "a")):
            tmp = tempfile.mkdtemp(prefix="cur-resume-")
            try:
                d = os.path.join(tmp, "p")
                os.makedirs(d)
                with open(os.path.join(d, original + ".jsonl"), "w", encoding="utf-8") as fh:
                    fh.writelines(reply(i, "m{}".format(i)) for i in range(40))
                with open(os.path.join(d, resumed + ".jsonl"), "w", encoding="utf-8") as fh:
                    fh.writelines(reply(i, "m{}".format(i)) for i in range(40))
                    fh.writelines(reply(40 + i, "n{}".format(i)) for i in range(20))
                data = cu.collect(tmp, 7)
            finally:
                shutil.rmtree(tmp)
            bands = {band: b["n"] for band, b in data["turn_bands"].items()}
            self.assertEqual(data["responses"], 60)
            self.assertEqual(bands[(1, 10)], 10, original)
            self.assertEqual(bands[(51, 100)], 10, original)

    def test_copied_home_reads_the_file_beside_dot_claude(self):
        copy = os.path.realpath(tempfile.mkdtemp(prefix="cur-copy2-"))
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            os.makedirs(os.path.join(copy, ".claude", "projects"))
            settings, local = cu.settings_for(os.path.join(copy, ".claude", "projects"))
        finally:
            for k, v in saved_env.items():
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(copy)
        self.assertFalse(local)
        self.assertEqual(settings, os.path.join(copy, ".claude.json"))

    def test_long_periods_keep_a_readable_chart(self):
        a = cu.analyse(by_day_data([5.0] * 365))
        labels = cu.build_cadence(a)[1]
        shown_days = re.findall(r'class="xd"[^>]*>(\d+)<', labels)
        self.assertLessEqual(len(shown_days), 16)
        self.assertEqual(cu.chart_gap(365), 0)
        self.assertEqual(cu.chart_gap(30), 4)


class TwelfthReview(unittest.TestCase):
    def test_one_reply_on_several_lines_is_one_turn(self):
        # Claude Code logs one reply as thinking, text and tool lines that share
        # its id and usage: 20 replies are 20 turns, not 60.
        tmp = tempfile.mkdtemp(prefix="cur-lines-")
        try:
            now = a_day_ago()
            d = os.path.join(tmp, "p")
            os.makedirs(d)
            with open(os.path.join(d, "s.jsonl"), "w", encoding="utf-8") as fh:
                for i in range(20):
                    for part in ("thinking", "text", "tool_use"):
                        fh.write(json.dumps({
                            "timestamp": (now - timedelta(minutes=60 - i)).isoformat()
                            .replace("+00:00", "Z"),
                            "message": {"id": "m{}".format(i), "model": "claude-opus-5-5",
                                        "content": [{"type": part}],
                                        "usage": {"input_tokens": 1, "output_tokens": 1}}})
                                 + "\n")
            data = cu.collect(tmp, 7)
        finally:
            shutil.rmtree(tmp)
        bands = {band: b["n"] for band, b in data["turn_bands"].items()}
        self.assertEqual(data["responses"], 20)
        self.assertEqual(bands[(1, 10)], 10)
        self.assertEqual(bands[(11, 25)], 10)

    def test_copied_config_folder_named_dot_claude(self):
        copy = os.path.realpath(tempfile.mkdtemp(prefix="cur-copy3-"))
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            os.makedirs(os.path.join(copy, ".claude", "projects"))
            inside = os.path.join(copy, ".claude", ".claude.json")
            with open(inside, "w", encoding="utf-8") as fh:
                fh.write("{}")
            only_inside = cu.settings_for(os.path.join(copy, ".claude"))[0]
            beside = os.path.join(copy, ".claude.json")
            with open(beside, "w", encoding="utf-8") as fh:
                fh.write("{}")
            both = cu.settings_for(os.path.join(copy, ".claude"))[0]
        finally:
            for k, v in saved_env.items():
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(copy)
        self.assertEqual(only_inside, inside)
        self.assertEqual(both, beside)


class ThirteenthReview(unittest.TestCase):
    def test_one_project_folder_keeps_its_subagents(self):
        tmp = tempfile.mkdtemp(prefix="cur-oneproj-")
        try:
            proj = os.path.join(tmp, "-Users-me-app")
            write_replies(os.path.join(proj, "s1.jsonl"), [("s1", None)] * 2)
            write_replies(os.path.join(proj, "s1", "subagents", "agent-a.jsonl"),
                          [("s1", "a")] * 2)
            saved = cu.resolve_project_path
            cu.resolve_project_path = lambda encoded: (None, encoded)
            try:
                data = cu.collect(proj, 7)
            finally:
                cu.resolve_project_path = saved
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(len(data["projects"]), 1)
        self.assertEqual(data["sessions"], 1)

    def test_reply_across_the_first_midnight_is_counted_once(self):
        tmp = tempfile.mkdtemp(prefix="cur-cross-")
        try:
            first = datetime.now().astimezone().date() - timedelta(days=2)
            midnight = datetime.combine(first, datetime.min.time()).astimezone()
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                for when, part in ((midnight - timedelta(seconds=1), "thinking"),
                                   (midnight + timedelta(seconds=1), "text")):
                    fh.write(json.dumps({
                        "timestamp": when.astimezone(timezone.utc).isoformat()
                        .replace("+00:00", "Z"),
                        "message": {"id": "m1", "model": "claude-opus-5-5",
                                    "content": [{"type": part}],
                                    "usage": {"input_tokens": 0, "output_tokens": 1_000_000}}})
                             + "\n")
            data = cu.collect(tmp, 3)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["responses"], 1)
        self.assertAlmostEqual(data["grand_cost"], 20.0)
        self.assertAlmostEqual(data["windows"]["seven_day"]["current"], 20.0)


class FourteenthReview(unittest.TestCase):
    def test_reply_across_the_first_midnight_reaches_the_limit_periods(self):
        tmp = tempfile.mkdtemp(prefix="cur-cross30-")
        try:
            first = datetime.now().astimezone().date() - timedelta(days=29)
            midnight = datetime.combine(first, datetime.min.time()).astimezone()
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                for when, part in ((midnight - timedelta(seconds=1), "thinking"),
                                   (midnight + timedelta(seconds=1), "text")):
                    fh.write(json.dumps({
                        "timestamp": when.astimezone(timezone.utc).isoformat()
                        .replace("+00:00", "Z"),
                        "message": {"id": "m1", "model": "claude-opus-5-5",
                                    "content": [{"type": part}],
                                    "usage": {"input_tokens": 0, "output_tokens": 1_000_000}}})
                             + "\n")
            data = cu.collect(tmp, 30)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(data["responses"], 1)
        self.assertAlmostEqual(data["windows"]["seven_day"]["peak"], 20.0)

    def test_own_project_folder_is_this_computers(self):
        home = os.path.realpath(tempfile.mkdtemp(prefix="cur-home7-"))
        saved = cu.Path.home
        saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            proj = os.path.join(home, ".claude", "projects", "-x-app")
            os.makedirs(proj)
            cu.Path.home = staticmethod(lambda: cu.Path(home))
            settings, local = cu.settings_for(proj)
        finally:
            cu.Path.home = saved
            for k, v in saved_env.items():
                if v is not None:
                    os.environ[k] = v
            shutil.rmtree(home)
        self.assertTrue(local)
        self.assertEqual(settings, os.path.join(home, ".claude.json"))


class FifteenthReview(unittest.TestCase):
    def data(self):
        return {"tt_tokens": {"input": 1, "output": 1, "cache_write": 1, "cache_read": 1},
                "tt_cost": {"input": 100.0, "output": 100.0, "cache_write": 100.0,
                            "cache_read": 200.0},
                "grand_cost": 520.0, "web_searches": 2000, "web_search_cost": 20.0}

    def test_re_reading_share_uses_the_whole_total(self):
        # $300 of $520 went on saving and re-reading: 57.7%, not 60% of the tokens alone.
        self.assertAlmostEqual(cu.context_tax_pct(self.data()), 300 / 520 * 100)

    def test_re_reading_advice_matches_the_card(self):
        f = cu.check_context_tax(self.data(), {}, {})
        self.assertIn(cu.fmt_pct(300 / 520 * 100), f.stat)

    def test_cost_bar_names_the_search_fees(self):
        bars = cu.build_comp_bars(self.data())
        self.assertIn("$520.00", bars)
        self.assertIn("$20.00", bars)


class SixteenthReview(unittest.TestCase):
    def test_catch_all_groups_are_not_called_a_project(self):
        data = {"grand_cost": 100.0}
        groups = [("Folders not found", 60.0), ("app", 20.0), ("site", 10.0), ("cli", 10.0)]
        f = cu.check_concentration(data, {}, {}, groups)
        self.assertTrue(f is None or "Folders not found" not in f.stat + f.action)
        groups = [("Sandbox worktrees", 60.0), ("app", 30.0), ("site", 5.0), ("cli", 5.0)]
        f = cu.check_concentration(data, {}, {}, groups)
        self.assertTrue(f is None or "Sandbox" not in f.stat + f.action)

    def test_today_counts_only_in_the_limits(self):
        # $20 yesterday and $20 so far today
        tmp = tempfile.mkdtemp(prefix="cur-today-")
        try:
            now = datetime.now().astimezone()
            today = now.date()
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            midnight = datetime.combine(today, datetime.min.time()).astimezone()
            with open(path, "w", encoding="utf-8") as fh:
                for n, when in enumerate((midnight - timedelta(hours=12),
                                          midnight + (now - midnight) / 2)):
                    fh.write(json.dumps({
                        "timestamp": when.astimezone(timezone.utc).isoformat()
                        .replace("+00:00", "Z"),
                        "message": {"id": "m{}".format(n), "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 0, "output_tokens": 1_000_000}}})
                             + "\n")
            data = cu.collect(tmp, 7)
            first_day = cu.collect(tmp, 7, include_today=True)
        finally:
            shutil.rmtree(tmp)
        yesterday = today - timedelta(days=1)
        self.assertEqual(data["responses"], 1)
        self.assertAlmostEqual(data["grand_cost"], 20.0)
        self.assertEqual(data["last_day"], yesterday)
        self.assertAlmostEqual(data["windows"]["seven_day"]["current"], 40.0)
        a = cu.analyse(data)
        self.assertEqual(a["span"][-1], yesterday)
        self.assertNotIn(today, [d for b in cu.spark_buckets(a["span"]) for d in b])
        self.assertAlmostEqual(cu.week_change(data["by_day"], a["span"], a["span"][0]) or 0, 0)
        # The first day of use: today so far is the period.
        self.assertAlmostEqual(first_day["grand_cost"], 40.0)

    def test_pace_rows_use_full_days(self):
        rows = cu.build_pace_rows(cu.analyse(by_day_data([10.0] * 20)))
        self.assertIn("$300", rows)          # a month like the last days
        self.assertIn("0 of 20", rows)       # days without use

    def test_stray_file_does_not_merge_projects(self):
        tmp = tempfile.mkdtemp(prefix="cur-stray-")
        try:
            for name in ("-a-one", "-a-two"):
                write_replies(os.path.join(tmp, name, "s.jsonl"), [("s", None)])
            with open(os.path.join(tmp, "notes.jsonl"), "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            saved = cu.resolve_project_path
            cu.resolve_project_path = lambda encoded: (None, encoded)
            try:
                data = cu.collect(tmp, 7)
            finally:
                cu.resolve_project_path = saved
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(len(data["projects"]), 2)

    def test_long_folder_names_still_match(self):
        # Coded paths over 200 characters are cut to 200, then "-" and a hash.
        cwd = "/Users/zzme/" + "/".join(["a-very-long-folder-name-{}".format(i) for i in range(9)])
        coded = cu._encode(cwd)
        self.assertGreater(len(coded), 200)
        folder = coded[:200] + "-x1y2z3"
        self.assertEqual(cu.project_path(folder, cu.Counter({cwd: 2})), cwd)


class SeventeenthReview(unittest.TestCase):
    def test_flat_use_shows_no_rise(self):
        a = cu.analyse(by_day_data([10.0] * 20))
        self.assertAlmostEqual(a["mean"], 10.0)
        self.assertAlmostEqual(a["ratio"], 1.0)
        self.assertNotIn("\u25b2", cu.build_pace_rows(a))

    def test_yesterday_only(self):
        # one day in the period: no halves to compare
        a = cu.analyse(by_day_data([10.0]))
        rows = cu.build_pace_rows(a)
        self.assertNotIn("last 0", rows)
        title, _ = cu.verdict(a, {})
        self.assertNotIn("Going Down", title)
        self.assertIn("One Day Has Use", title)


class EighteenthReview(unittest.TestCase):
    def test_busy_first_day_is_not_called_one_busy_day(self):
        a = cu.analyse(by_day_data([10.0, 0, 0, 0, 4, 4, 4, 4]))
        title, body = cu.verdict(a, {})
        self.assertIn("Going Up", title)
        self.assertNotIn("one busy day", body)



class NineteenthReview(unittest.TestCase):
    def test_fast_mode_without_a_listed_price_costs_twice(self):
        toks = {"input": 1_000_000, "output": 0, "cache_write_5m": 0,
                "cache_write_1h": 0, "cache_read": 0}
        normal = cu.request_cost("claude-opus-4-8", toks)
        self.assertAlmostEqual(cu.request_cost("claude-opus-4-8", toks, speed="fast"), 2 * normal)

    def test_days_before_1970(self):
        tmp = tempfile.mkdtemp(prefix="cur-1970-")
        try:
            write_replies(os.path.join(tmp, "p", "s.jsonl"), [("s", None)])
            data = cu.collect(tmp, 99999)
        finally:
            shutil.rmtree(tmp)
        self.assertGreaterEqual(data["since"], cu.date(1970, 1, 2))


class TwentiethReview(unittest.TestCase):
    def test_first_day_of_use_shows_today(self):
        tmp = tempfile.mkdtemp(prefix="cur-first-")
        try:
            path = os.path.join(tmp, "p", "s.jsonl")
            os.makedirs(os.path.dirname(path))
            now = datetime.now(timezone.utc)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "timestamp": now.isoformat().replace("+00:00", "Z"),
                    "message": {"id": "m1", "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 0, "output_tokens": 1_000_000}}})
                         + "\n")
            data = cu.load(tmp, 30)
        finally:
            shutil.rmtree(tmp)
        self.assertIsNotNone(data)
        self.assertTrue(data["include_today"])
        self.assertAlmostEqual(data["grand_cost"], 20.0)


class TwentyFirstReview(unittest.TestCase):
    def test_same_name_in_two_places_is_two_groups(self):
        got = names({"a": "/zzhome/code/app/x", "b": "/zzhome/code/site",
                     "c": "/opt/app/y", "d": "/opt/tool"}, home="/zzhome")
        self.assertNotEqual(got["a"][0], got["c"][0])
        self.assertIn("app", got["a"][0])
        self.assertIn("app", got["c"][0])

    def test_folder_named_like_a_catch_all_group(self):
        got = names({"a": "/zzhome/code/Folders not found", "b": "/zzhome/code/site",
                     "c": None}, home="/zzhome")
        self.assertNotEqual(got["a"][0], got["c"][0])


class TwentySecondReview(unittest.TestCase):
    def test_one_day_headline_is_about_the_period(self):
        title, body = cu.verdict(cu.analyse(by_day_data([10.0])), {})
        self.assertNotIn("So Far", title)
        self.assertIn("This Period", title)
        self.assertIn("--days", body)


if __name__ == "__main__":
    unittest.main()
