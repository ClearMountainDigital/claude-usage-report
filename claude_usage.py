#!/usr/bin/env python3
"""claude-usage-report — a local token & cost dashboard for Claude Code.

Reads the session transcripts Claude Code already keeps on your machine
(~/.claude/projects/**/*.jsonl), aggregates token usage over a trailing
window, applies published per-model list prices, and writes a single
self-contained static HTML dashboard. No dependencies, no network calls,
no JavaScript, nothing leaves your machine.

Usage:
    python3 claude_usage.py                 # last 30 days -> claude-usage-report.html, opens browser
    python3 claude_usage.py --days 7
    python3 claude_usage.py --out ~/Desktop/usage.html --no-open
    python3 claude_usage.py --claude-dir /path/to/.claude/projects

The numbers are ESTIMATES computed from local logs at list prices — not
your official Anthropic bill. For that, see console.anthropic.com.
"""

import argparse
import glob
import html as H
import json
import os
import re
import sys
import webbrowser
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Pricing — $ per 1M tokens, copied from the published price list.
# Source: platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-13).
# Edit here as prices change.
#
# Each row: (input, 5-min cache write, 1-hour cache write, cache read, output).
# Cache writes are 1.25x (5 min) and 2x (1 hour) the input price on every model.
# Cache reads are NOT one multiplier: 0.025x on Fable/Mythos 5.1-5.2, 0.05x on
# Opus 5.5 and Sonnet 5.5, 0.1x on everything else. So each row lists all five.
# ---------------------------------------------------------------------------
RATES = {
    "claude-fable-5-2":  (8.0,  10.0,  16.0, 0.20, 40.0),
    "claude-mythos-5-2": (8.0,  10.0,  16.0, 0.20, 40.0),
    "claude-fable-5-1":  (10.0, 12.50, 20.0, 0.25, 50.0),
    "claude-mythos-5-1": (10.0, 12.50, 20.0, 0.25, 50.0),
    "claude-fable-5":    (10.0, 12.50, 20.0, 1.00, 50.0),
    "claude-mythos-5":   (10.0, 12.50, 20.0, 1.00, 50.0),
    "claude-opus-5-5":   (4.0,  5.0,   8.0,  0.20, 20.0),
    "claude-opus-5":     (5.0,  6.25,  10.0, 0.50, 25.0),
    "claude-opus-4-8":   (5.0,  6.25,  10.0, 0.50, 25.0),
    "claude-opus-4-7":   (5.0,  6.25,  10.0, 0.50, 25.0),
    "claude-opus-4-6":   (5.0,  6.25,  10.0, 0.50, 25.0),
    "claude-opus-4-5":   (5.0,  6.25,  10.0, 0.50, 25.0),
    "claude-opus-4-1":   (15.0, 18.75, 30.0, 1.50, 75.0),
    "claude-opus-4":     (15.0, 18.75, 30.0, 1.50, 75.0),
    "claude-sonnet-5-5": (2.0,  2.50,  4.0,  0.10, 10.0),
    "claude-sonnet-5":   (2.0,  2.50,  4.0,  0.20, 10.0),  # intro price became the standard price
    "claude-sonnet-4-6": (3.0,  3.75,  6.0,  0.30, 15.0),
    "claude-sonnet-4-5": (3.0,  3.75,  6.0,  0.30, 15.0),
    "claude-sonnet-4":   (3.0,  3.75,  6.0,  0.30, 15.0),
    "claude-haiku-5-5":  (0.10, 0.125, 0.20, 0.01, 0.50),  # prompts up to 100K tokens
    "claude-haiku-4-5":  (1.0,  1.25,  2.0,  0.10, 5.0),
}
# Claude Haiku 5.5 charges more when one request's prompt (input + cache write
# + cache read) is over 100,000 tokens. The whole request pays the higher row.
HAIKU_LONG_PROMPT = 100_000
LONG_PROMPT_RATES = {
    "claude-haiku-5-5":  (0.50, 0.625, 1.0, 0.05, 2.50),
}
# Fast mode: (input, output). Cache multipliers apply on top of these, using
# the same ratios as the model's standard row.
FAST_RATES = {
    "claude-fable-5-2":  (16.0, 80.0),
    "claude-mythos-5-2": (16.0, 80.0),
    "claude-opus-5-5":   (8.0, 40.0),
    "claude-opus-5":     (10.0, 50.0),
}
# US-only processing (inference_geo "us") costs 1.1x on every token type.
US_GEO_MULT = 1.1
# Web search is billed per search on top of tokens.
WEB_SEARCH_PER_1K = 10.0
# Models missing from the table are priced as the current default model and
# marked "(default)" in the report footer. Add a row when a new model ships.
DEFAULT_MODEL = "claude-opus-5-5"

DISPLAY_NAMES = {
    "claude-fable-5-2": "Fable 5.2",
    "claude-mythos-5-2": "Mythos 5.2",
    "claude-fable-5-1": "Fable 5.1",
    "claude-mythos-5-1": "Mythos 5.1",
    "claude-fable-5": "Fable 5",
    "claude-mythos-5": "Mythos 5",
    "claude-opus-5-5": "Opus 5.5",
    "claude-opus-5": "Opus 5",
    "claude-opus-4-8": "Opus 4.8",
    "claude-opus-4-7": "Opus 4.7",
    "claude-opus-4-6": "Opus 4.6",
    "claude-opus-4-5": "Opus 4.5",
    "claude-opus-4-1": "Opus 4.1",
    "claude-opus-4": "Opus 4",
    "claude-sonnet-5-5": "Sonnet 5.5",
    "claude-sonnet-5": "Sonnet 5",
    "claude-sonnet-4-6": "Sonnet 4.6",
    "claude-sonnet-4-5": "Sonnet 4.5",
    "claude-sonnet-4": "Sonnet 4",
    "claude-haiku-5-5": "Haiku 5.5",
    "claude-haiku-4-5": "Haiku 4.5",
}

# Six MountainLabs.ai hues, defined once per theme in CSS as --mc0..--mc5:
# forest/sage, slate/sky, rust, amber, red, stone. Models take one by cost rank.
N_MODEL_COLORS = 6

TOKEN_TYPES = ["output", "input", "cache_write", "cache_read"]
TOKEN_LABELS = {"output": "output", "input": "input",
                "cache_write": "cache write", "cache_read": "cache read"}
TOKEN_COLORS = {"output": "var(--mc2)", "input": "var(--mc5)",
                "cache_write": "var(--mc3)", "cache_read": "var(--mc1)"}

WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

CHART_H = 236          # px, cadence plot area
CHART_LABEL_PAD = 24   # px reserved above the tallest bar for its $ label
SPARK_SEGMENTS = 6     # buckets in each project sparkline

# Turn-depth bands: context grows as a session runs, so cost per turn climbs.
TURN_BANDS = [(1, 10), (11, 25), (26, 50), (51, 100), (101, 10 ** 9)]

# Model tiers, used to tell "you could do this on a cheaper model" from
# "these models are peers". Set by model family, not by price: prices fall
# between generations (Opus 5.5 costs less than Opus 4.8), but a family keeps
# its place. Unknown families count as standard.
TIER_BY_FAMILY = {"fable": "premium", "mythos": "premium", "opus": "standard",
                  "sonnet": "economy", "haiku": "economy"}


def tier_of(model):
    parts = canonical_model(model).split("-")
    family = parts[1] if len(parts) > 1 and parts[0] == "claude" else ""
    return TIER_BY_FAMILY.get(family, "standard")


_DATE_SUFFIX = re.compile(r"-\d{8}$")


def canonical_model(model):
    """Model id as the rate table spells it: drop a dated snapshot suffix."""
    return _DATE_SUFFIX.sub("", model)


def known_model(model):
    return canonical_model(model) in RATES


def rate_row(model):
    return RATES.get(canonical_model(model), RATES[DEFAULT_MODEL])


def request_prices(model, toks, speed=None, geo=None):
    """$ per 1M tokens that apply to one reply:
    (input, 5-min cache write, 1-hour cache write, cache read, output).

    toks holds input, output, cache_write_5m, cache_write_1h and cache_read.
    Prices are chosen per reply because fast mode, US-only processing and the
    Haiku 5.5 long-prompt price all depend on the single request.
    """
    m = canonical_model(model)
    inp, w5, w1, rd, out = rate_row(m)
    prompt = toks["input"] + toks["cache_write_5m"] + toks["cache_write_1h"] + toks["cache_read"]
    if m in LONG_PROMPT_RATES and prompt > HAIKU_LONG_PROMPT:
        inp, w5, w1, rd, out = LONG_PROMPT_RATES[m]
    if speed == "fast" and m in FAST_RATES:
        f_in, f_out = FAST_RATES[m]
        scale = f_in / inp
        inp, w5, w1, rd, out = f_in, w5 * scale, w1 * scale, rd * scale, f_out
    g = US_GEO_MULT if geo == "us" else 1.0
    return inp * g, w5 * g, w1 * g, rd * g, out * g


def request_cost_parts(model, toks, speed=None, geo=None):
    """Dollar cost of one reply, split by the four token types the report shows."""
    inp, w5, w1, rd, out = request_prices(model, toks, speed, geo)
    return {
        "input": toks["input"] * inp / 1e6,
        "output": toks["output"] * out / 1e6,
        "cache_write": (toks["cache_write_5m"] * w5 + toks["cache_write_1h"] * w1) / 1e6,
        "cache_read": toks["cache_read"] * rd / 1e6,
    }


def request_cost(model, toks, speed=None, geo=None):
    """Dollar cost of one reply."""
    return sum(request_cost_parts(model, toks, speed, geo).values())


def display_name(model):
    m = canonical_model(model)
    return DISPLAY_NAMES.get(m, m)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def fmt_cost(v):
    return "${:,.2f}".format(v)


def fmt_cost0(v):
    return "${:,.0f}".format(v)


def fmt_tokens(v):
    v = float(v)
    if v >= 1e9:
        return "{:.2f}B".format(v / 1e9)
    if v >= 1e6:
        return "{:.1f}M".format(v / 1e6)
    if v >= 1e3:
        return "{:.0f}K".format(v / 1e3)
    return str(int(v))


def fmt_pct(v):
    if 0 < v < 1:
        return "{:.1f}%".format(v)
    return "{:.0f}%".format(v)


def fmt_mult(v):
    return "{:.1f}×".format(v)


def fmt_day(d):
    return "{} {}".format(MONTHS[d.month - 1], d.day)


def safe_div(a, b, default=0.0):
    return a / b if b else default


# ---------------------------------------------------------------------------
# Plan detection
#
# How you pay changes what these numbers mean. On a subscription the dollar
# figures are a *proxy for how fast you consume your usage limits*, not a bill.
# Claude Code records the billing type and caches real limit utilization, so we
# read those rather than guessing.
#
# PRIVACY: this reads only the plan class and utilization percentages. Email,
# account/org UUIDs, display name and machine ID are deliberately never touched
# — the generated HTML is a file people share.
# ---------------------------------------------------------------------------

PLAN_LABELS = {
    "stripe_subscription": ("subscription", "Claude subscription"),
    "subscription": ("subscription", "Claude subscription"),
    "api": ("api", "API credits"),
    "credits": ("api", "API credits"),
    "invoice": ("api", "Invoiced API account"),
}


def detect_plan():
    """Best-effort ('kind', 'label', utilization dict) for the local install."""
    plan = {"kind": "unknown", "label": "Unknown billing", "limits": [],
            "limits_age_h": None, "extra_usage": None}
    try:
        with open(os.path.join(str(Path.home()), ".claude.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        if os.environ.get("ANTHROPIC_API_KEY"):
            plan.update(kind="api", label="API key (from environment)")
        return plan

    billing = ((cfg.get("oauthAccount") or {}).get("billingType") or "").lower()
    if billing in PLAN_LABELS:
        plan["kind"], plan["label"] = PLAN_LABELS[billing]
    elif billing:
        plan["kind"], plan["label"] = "other", billing.replace("_", " ").title()
    elif os.environ.get("ANTHROPIC_API_KEY"):
        plan.update(kind="api", label="API key (from environment)")

    cached = cfg.get("cachedUsageUtilization") or {}
    util = cached.get("utilization") or {}
    fetched = cached.get("fetchedAtMs")
    if isinstance(fetched, (int, float)):
        plan["limits_age_h"] = max(0.0, (datetime.now(timezone.utc).timestamp()
                                         - fetched / 1000.0) / 3600.0)
    # Only the windows Claude Code actually populates; the rest are nulls.
    for key, label in (("five_hour", "5-hour window"), ("seven_day", "7-day window"),
                       ("seven_day_opus", "7-day Opus"), ("seven_day_sonnet", "7-day Sonnet")):
        row = util.get(key)
        if not isinstance(row, dict):
            continue
        pct = row.get("utilization")
        if not isinstance(pct, (int, float)):
            continue
        plan["limits"].append({"label": label, "pct": float(pct),
                               "resets_at": row.get("resets_at")})
    extra = util.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled"):
        plan["extra_usage"] = extra
    return plan


# ---------------------------------------------------------------------------
# Path recovery — turn Claude Code's flattened log-dir names back into real
# filesystem paths, so projects can be grouped by the folder tree they live in.
#
#   -Users-chriscooley-Documents-Business-Projects-Mountain-Labs-Code-video
#     -> /Users/chriscooley/Documents/Business Projects/Mountain Labs/Code/video
#
# The encoding replaces every non-alphanumeric character with "-", so it is
# lossy; we recover it by matching each candidate against directories that
# actually exist, longest name first.
# ---------------------------------------------------------------------------

_SCAN_CACHE = {}
_SCAN_BUDGET = [20000]


def _subdirs(path):
    if path not in _SCAN_CACHE:
        try:
            names = [e.name for e in os.scandir(path) if e.is_dir()]
        except OSError:
            names = []
        names.sort(key=lambda n: -len(n))
        _SCAN_CACHE[path] = names
    return _SCAN_CACHE[path]


def _encode(name):
    return re.sub(r"[^A-Za-z0-9]", "-", name)


def _walk(base, rest, depth=0):
    """Deepest existing directory matching `rest`, plus whatever didn't match."""
    if not rest:
        return base, ""
    if depth > 14 or _SCAN_BUDGET[0] <= 0:
        return base, rest
    _SCAN_BUDGET[0] -= 1
    best = None
    for name in _subdirs(base):
        enc = _encode(name)
        if rest == enc:
            return os.path.join(base, name), ""
        if rest.startswith(enc + "-"):
            cand = _walk(os.path.join(base, name), rest[len(enc) + 1:], depth + 1)
            if not cand[1]:
                return cand
            # Keep the deepest partial match in case nothing resolves fully.
            if best is None or len(cand[1]) < len(best[1]):
                best = cand
    return best if best else (base, rest)


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-?")


def resolve_project_path(encoded):
    """Best-effort (real path, unresolved tail) for a project dir name."""
    rest = encoded[1:] if encoded.startswith("-") else encoded
    path, left = _walk(os.sep, rest)
    if path == os.sep:
        return None, encoded
    return path, UUID_RE.sub("", left)


TMP_ROOTS = ("/private/tmp", "/tmp", "/private/var/folders", "/var/folders")


def _is_scratch(path):
    return any(path.startswith(r + os.sep) for r in TMP_ROOTS)


def _tidy_segments(segs):
    """Collapse the noisy machinery in a path tail into one readable label."""
    out = []
    i = 0
    while i < len(segs):
        s = segs[i]
        if s == ".claude" and i + 1 < len(segs) and segs[i + 1] == "worktrees":
            out.append("worktree")
            i += 2
            continue
        if s in (".scratch", "scratchpad"):
            out.append("scratch")
            i += 1
            continue
        out.append(s)
        i += 1
    return out


def choose_base(paths):
    """Deepest directory that still leaves >=2 projects sorted beneath it."""
    real = [p for p in paths if p]
    if not real:
        return None
    try:
        base = os.path.commonpath(real)
    except ValueError:
        return None
    while True:
        nxt = set()
        deeper = 0
        for p in real:
            if p == base or not p.startswith(base + os.sep):
                continue
            deeper += 1
            nxt.add(os.path.relpath(p, base).split(os.sep)[0])
        if len(nxt) == 1 and deeper >= 2:
            base = os.path.join(base, nxt.pop())
            continue
        return base


def group_for(resolved, encoded, base):
    """(group name, child name) for one project."""
    path, extra = resolved
    if path is None:
        segs = [s for s in encoded.split("-") if s]
        return (segs[0] if segs else encoded, "-".join(segs[1:]) or encoded)
    if _is_scratch(path):
        # The tail below a temp session dir is the only part worth naming.
        return ("Sandbox worktrees", extra or os.path.basename(path))
    if base and path == base and not extra:
        return ("{} (unscoped)".format(os.path.basename(base)), os.path.basename(base))
    if base and (path == base or path.startswith(base + os.sep)):
        segs = os.path.relpath(path, base).split(os.sep) if path != base else []
        if extra:
            segs = segs + [extra]
        segs = _tidy_segments([s for s in segs if s and s != "."])
        if not segs:
            return ("{} (unscoped)".format(os.path.basename(base)), os.path.basename(base))
        head, tail = segs[0], segs[1:]
        return (head, " › ".join(tail) if tail else head)
    home = str(Path.home())
    label = "~" + path[len(home):] if path.startswith(home) else path
    return ("Elsewhere", label + (" › " + extra if extra else ""))


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

LIMIT_WINDOWS = (("five_hour", timedelta(hours=5)), ("seven_day", timedelta(days=7)))


def limit_windows(events, now=None):
    """Usage measured over the same windows Claude's plan limits use.

    For each window: cost in the window ending now, and the heaviest such
    window anywhere in the data (its cost and start time). Two pointers over
    the replies sorted by time keep this linear.
    """
    now = now or datetime.now(timezone.utc)
    ev = sorted(events, key=lambda e: e[0])
    out = {}
    for key, span in LIMIT_WINDOWS:
        current = sum(c for t, c in ev if t > now - span)
        best, best_start, total, lo = 0.0, None, 0.0, 0
        for hi in range(len(ev)):
            total += ev[hi][1]
            while ev[hi][0] - ev[lo][0] >= span:
                total -= ev[lo][1]
                lo += 1
            if total > best:
                best, best_start = total, ev[lo][0]
        out[key] = {"current": current, "peak": best, "peak_start": best_start}
    return out


def week_start(d):
    """Sunday that begins the calendar week containing date d."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def collect(claude_dir, days):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    files = glob.glob(os.path.join(claude_dir, "**", "*.jsonl"), recursive=True)
    if not files:
        return None

    proj_model = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    proj_day = defaultdict(lambda: defaultdict(float))
    proj_sessions = defaultdict(set)
    day_cost = defaultdict(float)
    heat = defaultdict(float)                       # (weekday_idx, hour) -> cost
    week_model = defaultdict(lambda: defaultdict(float))
    tt_tokens = defaultdict(int)
    tt_cost = defaultdict(float)
    cache_saved = 0.0
    web_searches = 0
    web_search_cost = 0.0
    seen = set()
    responses = 0

    # Signals the review engine reads.
    speeds = defaultdict(int)                       # "standard" / "fast"
    efforts = defaultdict(int)                      # low..max
    lane_cost = {"main": 0.0, "subagent": 0.0}
    model_turns = defaultdict(int)
    turn_bands = {b: {"ctx": 0, "n": 0, "cost": 0.0} for b in TURN_BANDS}
    session_turns = defaultdict(int)                # file -> turns, for shape analysis
    session_cost = defaultdict(float)
    events = []                                     # (utc datetime, cost) per reply

    for f in files:
        try:
            rel = f.split(os.sep + "projects" + os.sep, 1)[1]
            proj = rel.split(os.sep, 1)[0]
        except IndexError:
            proj = os.path.basename(os.path.dirname(f))
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                msg = obj.get("message") or {}
                usage = msg.get("usage")
                if not usage:
                    continue
                ts = obj.get("timestamp")
                if not ts:
                    continue
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if dt < cutoff:
                    continue
                mid = msg.get("id")
                key = (mid, usage.get("output_tokens"))
                if mid and key in seen:
                    continue
                if mid:
                    seen.add(key)
                model = msg.get("model") or "unknown"
                if model.startswith("<"):  # skip synthetic placeholder entries
                    continue
                model = canonical_model(model)
                cache_write = usage.get("cache_creation_input_tokens", 0) or 0
                split = usage.get("cache_creation") or {}
                w1h = split.get("ephemeral_1h_input_tokens", 0) or 0
                w5m = split.get("ephemeral_5m_input_tokens", 0) or 0
                if w1h + w5m != cache_write:
                    # Older logs have no split: treat unaccounted writes as 5-minute.
                    w5m = max(cache_write - w1h, 0)
                priced = {
                    "input": usage.get("input_tokens", 0) or 0,
                    "output": usage.get("output_tokens", 0) or 0,
                    "cache_write_5m": w5m,
                    "cache_write_1h": w1h,
                    "cache_read": usage.get("cache_read_input_tokens", 0) or 0,
                }
                if not any(priced.values()):
                    continue
                speed, geo = usage.get("speed"), usage.get("inference_geo")
                parts = request_cost_parts(model, priced, speed, geo)
                cost = sum(parts.values())
                searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
                if isinstance(searches, int) and searches > 0:
                    fee = searches * WEB_SEARCH_PER_1K / 1000
                    cost += fee
                    web_searches += searches
                    web_search_cost += fee
                toks = {
                    "input": priced["input"],
                    "output": priced["output"],
                    "cache_write": w5m + w1h,
                    "cache_read": priced["cache_read"],
                }
                bucket = proj_model[proj][model]
                for k, v in toks.items():
                    bucket[k] += v
                    tt_tokens[k] += v
                    tt_cost[k] += parts[k]
                bucket["cost"] += cost
                # What the cache reads would have cost at this reply's full input price.
                p_in, _, _, p_rd, _ = request_prices(model, priced, speed, geo)
                cache_saved += priced["cache_read"] * (p_in - p_rd) / 1e6

                local = dt.astimezone()
                d = local.date()
                day_cost[d] += cost
                proj_day[proj][d] += cost
                heat[((d.weekday() + 1) % 7, local.hour)] += cost
                week_model[week_start(d)][model] += cost
                proj_sessions[proj].add(f)
                responses += 1

                model_turns[model] += 1
                speeds[usage.get("speed") or "standard"] += 1
                if obj.get("effort"):
                    efforts[obj["effort"]] += 1
                lane_cost["subagent" if obj.get("isSidechain") else "main"] += cost
                session_turns[f] += 1
                session_cost[f] += cost
                events.append((dt, cost))
                # Context = everything re-read or written this turn, minus output.
                ctx = toks["cache_read"] + toks["cache_write"] + toks["input"]
                n = session_turns[f]
                for band in TURN_BANDS:
                    if band[0] <= n <= band[1]:
                        b = turn_bands[band]
                        b["ctx"] += ctx
                        b["n"] += 1
                        b["cost"] += cost
                        break

    if not proj_model:
        return None

    # ---- resolve project dirs to real paths, then fold into a folder tree ----
    encoded_names = list(proj_model)
    resolved = {p: resolve_project_path(p) for p in encoded_names}
    base = choose_base([v[0] for v in resolved.values()
                        if v[0] and not _is_scratch(v[0])])

    projects = []
    model_totals = defaultdict(lambda: {"tokens": 0, "cost": 0.0, "output": 0, "turns": 0})
    grand_cost = 0.0
    grand_tok = 0
    for proj, models in proj_model.items():
        p_tok, p_cost, p_models = 0, 0.0, {}
        for model, acc in models.items():
            c = acc["cost"]
            toks = {k: acc[k] for k in ("input", "output", "cache_write", "cache_read")}
            t = sum(toks.values())
            p_models[model] = {"tokens": dict(toks), "total_tokens": t, "cost": c}
            p_tok += t
            p_cost += c
            model_totals[model]["tokens"] += t
            model_totals[model]["cost"] += c
            model_totals[model]["output"] += toks["output"]
        if p_cost <= 0:
            continue
        grp, child = group_for(resolved[proj], proj, base)
        projects.append({
            "group": grp,
            "child": child,
            "total_tokens": p_tok,
            "cost": p_cost,
            "models": p_models,
            "by_day": dict(proj_day[proj]),
            "sessions": len(proj_sessions[proj]),
        })
        grand_cost += p_cost
        grand_tok += p_tok

    if not projects:
        return None

    # Turn counts are global, not per-project — assign once to avoid double counting.
    for m, n in model_turns.items():
        if m in model_totals:
            model_totals[m]["turns"] = n

    return {
        "projects": sorted(projects, key=lambda p: -p["cost"]),
        "model_totals": {m: v for m, v in model_totals.items() if v["cost"] > 0},
        "by_day": dict(day_cost),
        "heat": dict(heat),
        "week_model": {w: dict(v) for w, v in week_model.items()},
        "tt_tokens": dict(tt_tokens),
        "tt_cost": dict(tt_cost),
        "cache_saved": cache_saved,
        "web_searches": web_searches,
        "windows": limit_windows(events),
        "web_search_cost": web_search_cost,
        "grand_cost": grand_cost,
        "grand_tokens": grand_tok,
        "responses": responses,
        "sessions": sum(len(v) for v in proj_sessions.values()),
        "speeds": dict(speeds),
        "efforts": dict(efforts),
        "lane_cost": lane_cost,
        "turn_bands": turn_bands,
        "session_shape": sorted(
            ((session_turns[f], session_cost[f]) for f in session_turns), reverse=True),
    }


# ---------------------------------------------------------------------------
# Derived metrics
# ---------------------------------------------------------------------------

def analyse(data):
    """Everything the page needs that isn't a raw sum."""
    active = sorted(data["by_day"])
    first, last = active[0], active[-1]
    span = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    daily = [data["by_day"].get(d, 0.0) for d in span]

    n = len(daily)
    max_day = max(daily)
    peak_i = daily.index(max_day)
    mean = safe_div(data["grand_cost"], n)

    # trailing 7-day mean, one value per day in the span
    trail = []
    for i in range(n):
        window = daily[max(0, i - 6):i + 1]
        trail.append(sum(window) / len(window))

    half = n // 2
    first_half, last_half = sum(daily[:half]), sum(daily[half:])

    return {
        "span": span,
        "daily": daily,
        "max_day": max_day,
        "peak_date": span[peak_i],
        "peak_i": peak_i,
        "mean": mean,
        "trail": trail,
        "rate7": trail[-1],
        "pace": trail[-1] * 30,
        "idle": sum(1 for v in daily if v == 0),
        "active_days": len(active),
        "first_half": first_half,
        "last_half": last_half,
        "half": half,
        "ratio": safe_div(last_half, first_half, 0.0),
    }


def verdict(a, data):
    n = len(a["daily"])
    ratio, first_half, last_half = a["ratio"], a["first_half"], a["last_half"]
    early, late = a["half"], n - a["half"]

    if first_half <= 0:
        title = "All of this window's spend landed in its second half."
    elif ratio >= 2:
        title = "Spend more than doubled in the second half of this window."
    elif ratio >= 1.25:
        title = "Spend is climbing — the back half cost {} the front.".format(fmt_mult(ratio))
    elif ratio <= 0.6:
        title = "Spend is cooling — the back half cost {} the front.".format(fmt_mult(ratio))
    elif ratio <= 0.8:
        title = "Spend eased off in the second half of this window."
    else:
        title = "Spend held roughly steady across this window."

    tail = ("That is a trend, not a spike." if a["peak_i"] >= n - max(2, n // 3)
            else "The peak sits mid-window, so the trend is flatter than the top line suggests.")
    body = ("The first {} days cost {}. The last {} cost {}{}, with the single most "
            "expensive day, {} on {}, landing {}. {}").format(
        early, fmt_cost(first_half), late, fmt_cost(last_half),
        " — {} as much".format(fmt_mult(ratio)) if first_half > 0 else "",
        fmt_cost(a["max_day"]), fmt_day(a["peak_date"]),
        "last" if a["peak_i"] >= n - max(2, n // 3) else "mid-window", tail)
    return title, body


# ---------------------------------------------------------------------------
# Review engine
#
# Every check reads thresholds off the user's own distribution rather than
# hard-coded numbers, so the report says something different — and true — for
# each person who runs it. A check returns None when it has nothing to say.
# Findings carry `impact` (share of spend the advice could move) for ranking,
# and always explain the mechanism, not just the number.
# ---------------------------------------------------------------------------

TIER_RANK = {"economy": 0, "standard": 1, "premium": 2}


class Finding:
    def __init__(self, key, severity, title, stat, why, action, impact=0.0):
        self.key = key
        self.severity = severity      # high | medium | low | good
        self.title = title
        self.stat = stat              # the evidence, in one phrase
        self.why = why                # the mechanism, in plain language
        self.action = action          # what to actually do
        self.impact = impact


def model_stats(data):
    """Per-model turn counts and average context — the basis for tier advice."""
    out = {}
    for m, v in data["model_totals"].items():
        turns = v["turns"]
        if not turns:
            continue
        out[m] = {
            "cost": v["cost"], "turns": turns, "output": v["output"],
            "per_turn": v["cost"] / turns,
            "avg_ctx": (v["tokens"] - v["output"]) / turns,
            "tier": tier_of(m),
        }
    return out


def check_model_tier(data, a, plan):
    """Is expensive-tier capacity doing work a cheaper tier already handles?"""
    ms = model_stats(data)
    if len(ms) < 2:
        return None
    top = max(ms, key=lambda m: ms[m]["cost"])
    t = ms[top]
    if t["tier"] == "economy" or t["cost"] / data["grand_cost"] < 0.25:
        return None
    # A fair comparison needs a cheaper model that carried comparable context.
    peers = [m for m, v in ms.items()
             if TIER_RANK[v["tier"]] < TIER_RANK[t["tier"]]
             and v["turns"] >= max(50, t["turns"] * 0.05)
             and v["avg_ctx"] >= t["avg_ctx"] * 0.7
             and v["per_turn"] < t["per_turn"]]
    if not peers:
        return None
    # Recommend the *closest* cheaper option, not the cheapest — a one-step
    # drop is credible advice; "switch everything to the budget model" isn't.
    best = max(peers, key=lambda m: ms[m]["per_turn"])
    b = ms[best]
    saving = 0.5 * t["turns"] * (t["per_turn"] - b["per_turn"])
    ctx_note = ("a similar average context" if b["avg_ctx"] < t["avg_ctx"] * 1.15
                else "an even larger average context")
    cheaper = min(peers, key=lambda m: ms[m]["per_turn"])
    tail = ""
    if cheaper != best:
        tail = (" {} is cheaper still at {}/turn if the work is routine."
                .format(display_name(cheaper), "${:,.3f}".format(ms[cheaper]["per_turn"])))
    return Finding(
        "model-tier", "high",
        "{} is your most expensive habit".format(display_name(top)),
        "{} of turns but {} of spend — {}/turn against {}/turn on {}, which carried "
        "{} ({} vs {})".format(
            fmt_pct(t["turns"] / data["responses"] * 100),
            fmt_pct(t["cost"] / data["grand_cost"] * 100),
            "${:,.3f}".format(t["per_turn"]), "${:,.3f}".format(b["per_turn"]),
            display_name(best), ctx_note,
            fmt_tokens(t["avg_ctx"]), fmt_tokens(b["avg_ctx"])),
        "Both models were handling context of a comparable size, so most of that gap "
        "is the published rate rather than harder work. A model only earns its tier "
        "when the task genuinely needs the extra capability.",
        "Use /model to drop to {} for routine work, keeping {} for genuinely hard or "
        "long-horizon tasks. Moving half those turns would save roughly {} — about {} "
        "of everything here.{}".format(
            display_name(best), display_name(top), fmt_cost0(saving),
            fmt_pct(saving / data["grand_cost"] * 100), tail),
        impact=saving / data["grand_cost"])


def check_context_growth(data, a, plan):
    """Context accumulates as a session runs; late turns cost multiples of early ones."""
    bands = [(b, v) for b, v in sorted(data["turn_bands"].items()) if v["n"] >= 25]
    if len(bands) < 2:
        return None
    (_, first), (_, last) = bands[0], bands[-1]
    early = first["ctx"] / first["n"]
    late = last["ctx"] / last["n"]
    if not early or late / early < 2.0:
        return None
    deep = sum(v["cost"] for b, v in data["turn_bands"].items() if b[0] > 25)
    return Finding(
        "context-growth", "high" if late / early >= 3 else "medium",
        "Long sessions get expensive per turn",
        "context grows from {} early in a session to {} deep in one — {} more "
        "per turn for the same work".format(
            fmt_tokens(early), fmt_tokens(late), fmt_mult(late / early)),
        "Every turn re-reads the whole conversation. That re-reading is cheap per "
        "token but you pay it on every single turn, so a long session quietly "
        "multiplies the cost of each new question.",
        "Use /clear between unrelated tasks instead of continuing one long session, "
        "and /compact at natural boundaries. Delegating search-heavy work to "
        "subagents helps too — they run in their own context and hand back only a "
        "summary. Turns past #25 are {} of your spend.".format(
            fmt_pct(deep / data["grand_cost"] * 100)),
        impact=min(0.35, deep / data["grand_cost"] * 0.3))


def check_concentration(data, a, plan, groups):
    """One workstream dominating is the highest-leverage place to change habits."""
    if not groups:
        return None
    name, cost = groups[0]
    share = cost / data["grand_cost"]
    if share < 0.25 or len(groups) < 3:
        return None
    runner = groups[1]
    return Finding(
        "concentration", "medium",
        "One workstream is most of your usage",
        "{} accounts for {} of all spend ({}) — {} more than {}, the next "
        "largest, across {} workstreams total".format(
            name, fmt_pct(share * 100), fmt_cost(cost),
            fmt_mult(safe_div(cost, runner[1], 1.0)), runner[0], len(groups)),
        "Habits are easier to change in one place than everywhere at once. When a "
        "single project dominates, tuning how you work there moves the whole number.",
        "Start any change — model choice, session hygiene — in {} before rolling it "
        "out anywhere else.".format(name),
        impact=share * 0.15)


def check_cache(data, a, plan):
    """Cache reads are ~10x cheaper than fresh input; a poor ratio means cold starts."""
    cw = data["tt_tokens"].get("cache_write", 0)
    cr = data["tt_tokens"].get("cache_read", 0)
    if not cw:
        return None
    ratio = cr / cw
    pct = safe_div(data["cache_saved"], data["grand_cost"] + data["cache_saved"]) * 100
    if ratio >= 8:
        return Finding(
            "cache", "good", "Caching is working well",
            "{:.0f} tokens read from cache for every 1 written — {} off list "
            "prices".format(ratio, fmt_pct(pct)),
            "Repeated context is cached and re-read at a small fraction of the normal "
            "price (a tenth to a fortieth, depending on the model). A high read-to-write ratio means your sessions are long enough "
            "for that cache to pay off.",
            "Nothing to do here — this is already close to the best case.")
    return Finding(
        "cache", "medium", "Cache isn't paying off yet",
        "only {:.1f} tokens read per token written into cache".format(ratio),
        "Starting a session writes its context into cache at a small premium; you "
        "earn that back on later turns, which re-read it cheaply. Lots of very "
        "short sessions pay the premium without collecting the refund.",
        "Ask follow-ups in the same session rather than restarting, and prefer "
        "resuming a session over opening a fresh one for related work.",
        impact=0.1)


def check_fast_mode(data, a, plan):
    fast = data["speeds"].get("fast", 0)
    total = sum(data["speeds"].values())
    if not fast or not total:
        return None
    return Finding(
        "fast-mode", "high", "Fast mode is on for some turns",
        "{} of turns ran in fast mode".format(fmt_pct(fast / total * 100)),
        "Fast mode returns tokens quicker but bills at roughly double the standard "
        "rate, so it consumes your budget about twice as fast for the same work.",
        "Toggle it with /fast. Worth it when you're waiting on output interactively; "
        "wasteful when left on for background or long-running work.",
        impact=0.5 * fast / total)


def check_subagents(data, a, plan):
    lane = data["lane_cost"]
    tot = lane["main"] + lane["subagent"]
    if not tot:
        return None
    share = lane["subagent"] / tot
    if share < 0.35:
        return None
    return Finding(
        "subagents", "low", "Most of your usage is subagents",
        "{} of spend came from subagent turns rather than your direct "
        "conversation".format(fmt_pct(share * 100)),
        "Subagents run in their own context and return only a summary, which keeps "
        "your main conversation small. That's usually a win — but each one also "
        "re-reads its own context, so spawning them for trivial work costs more "
        "than just doing it inline.",
        "Keep delegating genuinely parallel or search-heavy work. Skip the subagent "
        "when the task is a couple of file reads you could do directly.")


def check_effort(data, a, plan):
    eff = data["efforts"]
    total = sum(eff.values())
    if total < 50:
        return None
    heavy = eff.get("xhigh", 0) + eff.get("max", 0)
    if heavy / total < 0.2:
        return None
    return Finding(
        "effort", "medium", "You're running at high effort most of the time",
        "{} of turns ran at xhigh or max effort".format(fmt_pct(heavy / total * 100)),
        "Effort controls how much the model thinks before answering. Higher effort "
        "genuinely helps on hard problems, but on routine work it spends extra "
        "tokens for an answer you'd have got anyway.",
        "Set a lower default and raise it per task. Many people find the step down "
        "costs them nothing on everyday work.",
        impact=0.08)


def check_burstiness(data, a, plan):
    if a["mean"] <= 0 or a["max_day"] / a["mean"] < 3:
        return None
    return Finding(
        "burst", "low", "Your usage is bursty",
        "peak day was {} — {} the daily average, with {} of {} days idle".format(
            fmt_cost(a["max_day"]), fmt_mult(a["max_day"] / a["mean"]),
            a["idle"], len(a["daily"])),
        "Limits refill on a rolling window, so a single heavy day can hit a ceiling "
        "even when your average is comfortable. Spread work out and the same total "
        "volume fits more easily.",
        "If you hit a limit mid-task, it's usually the burst — not the month — that "
        "caused it.")


def check_context_tax(data, a, plan):
    tt = data["tt_cost"]
    total = sum(tt.values()) or 1.0
    tax = (tt.get("cache_read", 0) + tt.get("cache_write", 0)) / total
    if tax < 0.5:
        return None
    out_share = tt.get("output", 0) / total
    return Finding(
        "context-tax", "low", "You're paying for context, not answers",
        "{} of spend is re-reading and re-writing context; only {} is the model "
        "actually writing".format(fmt_pct(tax * 100), fmt_pct(out_share * 100)),
        "This is normal for coding work — the model has to see your files to help. "
        "It's worth knowing because it means the lever is how much context you keep "
        "in play, not how much output you ask for. Shorter answers save almost "
        "nothing; smaller sessions save a lot.",
        "Point the model at the specific files that matter instead of letting it "
        "explore broadly, and clear context between unrelated tasks.")


def check_limits(data, a, plan):
    """Real limit utilization beats any dollar proxy — surface it when we have it."""
    hot = [l for l in plan["limits"] if l["pct"] >= 75]
    if not hot:
        return None
    worst = max(hot, key=lambda l: l["pct"])
    return Finding(
        "limits", "high", "You're close to a usage limit",
        "{} is at {:.0f}% used".format(worst["label"], worst["pct"]),
        "This is your actual limit status as Claude Code last saw it — not an "
        "estimate. Limits refill on a rolling window rather than resetting monthly.",
        "The fastest relief is dropping to a cheaper model for routine work; that "
        "changes consumption immediately, while session hygiene compounds slowly.",
        impact=0.2)


def review(data, a, plan, groups):
    """Run every check; return (issues ranked by impact, healthy signals)."""
    checks = [check_limits, check_fast_mode, check_model_tier, check_context_growth,
              check_cache, check_effort, check_subagents, check_context_tax,
              check_burstiness]
    found = []
    for fn in checks:
        try:
            f = fn(data, a, plan)
        except Exception:      # a bad check must never break the report
            continue
        if f:
            found.append(f)
    try:
        c = check_concentration(data, a, plan, groups)
        if c:
            found.append(c)
    except Exception:
        pass
    issues = sorted([f for f in found if f.severity != "good"],
                    key=lambda f: (-{"high": 2, "medium": 1, "low": 0}[f.severity],
                                   -f.impact))
    return issues, [f for f in found if f.severity == "good"]


# ---------------------------------------------------------------------------
# HTML fragments
# ---------------------------------------------------------------------------

def esc(s):
    return H.escape(str(s))


def build_facts(a, data, n_models):
    facts = [
        (fmt_cost(data["grand_cost"]),
         "Estimated spend, {} days observed".format(len(a["daily"])), "var(--ink)"),
        (fmt_tokens(data["grand_tokens"]),
         "Tokens billed across {} model{}".format(n_models, "" if n_models == 1 else "s"),
         "var(--ink)"),
        (fmt_cost(a["max_day"]),
         "Peak day — {}, {} the daily mean".format(
             fmt_day(a["peak_date"]), fmt_mult(safe_div(a["max_day"], a["mean"], 0))),
         "var(--accent)"),
    ]
    return "\n".join(
        '<div class="fact"><div class="fact-v" style="color:{c}">{v}</div>'
        '<div class="fact-l">{l}</div></div>'.format(c=c, v=esc(v), l=esc(l))
        for v, l, c in facts)


def build_pace_rows(a):
    n = len(a["daily"])
    late = n - a["half"]
    rows = [
        ("Window average", fmt_cost(a["mean"]) + "/day", "var(--ink)"),
        ("Trailing 7-day", fmt_cost(a["rate7"]) + "/day",
         "var(--neg)" if a["rate7"] > a["mean"] else "var(--pos)"),
        ("If the last {} days repeat".format(late),
         fmt_cost0(safe_div(a["last_half"], late) * 30) + "/mo",
         "var(--neg)" if safe_div(a["last_half"], late) > a["mean"] else "var(--pos)"),
        ("Idle days in window", "{} of {}".format(a["idle"], n), "var(--muted)"),
    ]
    return "\n".join(
        '<div class="pace-row"><div class="pace-l">{l}</div>'
        '<div class="pace-v" style="color:{c}">{v}</div></div>'.format(l=esc(l), v=esc(v), c=c)
        for l, v, c in rows)


def build_kpis(a, data, context_tax, cache_pct):
    kpis = [
        ("Estimated spend", fmt_cost(data["grand_cost"]),
         "{} days · {}/day average".format(len(a["daily"]), fmt_cost(a["mean"])),
         "var(--accent)", True),
        ("Monthly pace", fmt_cost0(a["pace"]), "at the trailing 7-day rate", "var(--ink)", False),
        ("Saved by caching", fmt_cost0(data["cache_saved"]),
         "{} off list — the cache is working".format(fmt_pct(cache_pct)), "var(--pos)", False),
        ("Context tax", fmt_pct(context_tax), "of spend is re-reading context", "var(--neg)", False),
    ]
    return "\n".join(
        '<div class="kpi{a}"><div class="kpi-l">{l}</div>'
        '<div class="kpi-v" style="color:{c}">{v}</div>'
        '<div class="kpi-s">{s}</div></div>'.format(
            a=" kpi-accent" if acc else "", l=esc(l), v=esc(v), s=esc(s), c=c)
        for l, v, s, c, acc in kpis)


def build_cadence(a):
    daily, span, max_day = a["daily"], a["span"], a["max_day"]
    n = len(daily)
    plot = CHART_H - CHART_LABEL_PAD
    show_cost = n <= 20

    bars, labels = [], []
    for i, (d, c) in enumerate(zip(span, daily)):
        is_peak = c == max_day and c > 0
        h = max(3, round(c / max_day * plot)) if c > 0 and max_day else 2
        fill = ("var(--accent)" if is_peak else "var(--mc1)") if c > 0 else "transparent"
        border = "0" if c > 0 else "1px dashed var(--line)"
        cost_lbl = fmt_cost0(c) if (c > 0 and show_cost) else ""
        title = "{} · {}".format(d.isoformat(), fmt_cost(c) if c > 0 else "no sessions")
        bars.append(
            '<div class="bar" title="{t}"><div class="bar-lbl" style="color:{lc}">{cl}</div>'
            '<div class="bar-col" style="height:{h}px;background:{f};border:{b}"></div></div>'
            .format(t=esc(title), lc="var(--accent)" if is_peak else "var(--muted)",
                    cl=esc(cost_lbl), h=h, f=fill, b=border))
        labels.append(
            '<div class="xlab"><div class="xd" style="color:{dc};font-weight:{fw}">{dom}</div>'
            '<div class="xw">{wd}</div></div>'.format(
                dc="var(--ink)" if c > 0 else "var(--faint)",
                fw="700" if is_peak else "400", dom=d.day,
                wd=WEEKDAYS[(d.weekday() + 1) % 7][0].upper()))

    scale = 100.0 * plot / CHART_H
    pts = " ".join("{:.2f},{:.2f}".format((i + 0.5) / n * 100,
                                          100 - safe_div(v, max_day) * scale)
                   for i, v in enumerate(a["trail"]))
    mean_y = "{:.2f}".format(100 - safe_div(a["mean"], max_day) * scale)
    ticks = "\n".join("<div>{}</div>".format(fmt_cost0(max_day * f))
                      for f in (1, 0.75, 0.5, 0.25, 0))

    prior = a["trail"][-2] if len(a["trail"]) > 1 else a["trail"][-1]
    notes = [
        "{} of {} days had no sessions at all — the average per active day is {}.".format(
            a["idle"], n, fmt_cost(safe_div(a["mean"] * n, a["active_days"]))),
        "Peak day {} is {} the window mean and {} the prior 7-day average.".format(
            fmt_cost(a["max_day"]), fmt_mult(safe_div(a["max_day"], a["mean"], 0)),
            fmt_mult(safe_div(a["max_day"], prior, 0))),
        "Trailing mean moved from {} to {} across the window.".format(
            fmt_cost0(a["trail"][min(a["half"], n - 1)]), fmt_cost0(a["rate7"])),
    ]
    notes_html = "\n".join(
        '<div class="note-item"><span class="mk">&#9656;</span><span>{}</span></div>'.format(esc(t))
        for t in notes)
    return "\n".join(bars), "\n".join(labels), pts, mean_y, ticks, notes_html


def build_comp_bars(data):
    tt_tokens, tt_cost = data["tt_tokens"], data["tt_cost"]
    tot_tok = sum(tt_tokens.values())
    tot_cost = sum(tt_cost.values())

    def segs(vals, total, fmt):
        out = []
        for k in TOKEN_TYPES:
            share = safe_div(vals.get(k, 0), total) * 100
            if share <= 0:
                continue
            out.append(
                '<div class="seg" style="width:{w:.3f}%;background:{c}" title="{t}">'
                '<span>{p}</span></div>'.format(
                    w=share, c=TOKEN_COLORS[k], p=fmt_pct(share) if share >= 6 else "",
                    t=esc("{} · {} · {}".format(
                        TOKEN_LABELS[k], fmt(vals.get(k, 0)), fmt_pct(share)))))
        return "".join(out)

    rows = [("By token volume", fmt_tokens(tot_tok) + " tokens", segs(tt_tokens, tot_tok, fmt_tokens)),
            ("By dollars", fmt_cost(tot_cost), segs(tt_cost, tot_cost, fmt_cost))]
    return "\n".join(
        '<div class="comp"><div class="comp-hd"><div class="comp-t">{t}</div>'
        '<div class="comp-n">{n}</div></div><div class="comp-bar">{s}</div></div>'
        .format(t=esc(t), n=esc(nn), s=s) for t, nn, s in rows)


def build_token_legend(cls="legend"):
    return ('<div class="{}">'.format(cls) + "".join(
        '<span class="li"><span class="sw" style="background:{c}"></span>{n}</span>'.format(
            c=TOKEN_COLORS[k], n=TOKEN_LABELS[k]) for k in TOKEN_TYPES) + "</div>")


def build_anatomy(data, context_tax, cache_pct, would_be):
    resp = data["responses"] or 1
    cards = [
        (fmt_cost0(data["cache_saved"]), "Avoided by caching", "var(--pos)",
         "Without the cache these turns list at {}. Caching cut {} off the bill.".format(
             fmt_cost0(would_be), fmt_pct(cache_pct))),
        (fmt_pct(context_tax), "Context tax", "var(--accent)",
         "Share of spend that is re-reading and re-writing context rather than "
         "generating anything new."),
        ("${:,.3f}".format(safe_div(data["grand_cost"], resp)), "Per model response", "var(--ink)",
         "{:,} responses · {} tokens in, {} output tokens out, per response.".format(
             data["responses"], fmt_tokens(safe_div(data["grand_tokens"], resp)),
             fmt_tokens(safe_div(data["tt_tokens"].get("output", 0), resp)))),
    ]
    return "\n".join(
        '<div class="anat"><div class="anat-v" style="color:{c}">{v}</div>'
        '<div class="anat-l">{l}</div><div class="anat-d">{d}</div></div>'.format(
            c=c, v=esc(v), l=esc(l), d=esc(d)) for v, l, c, d in cards)


def build_model_rows(data, order, mcolor):
    totals = data["model_totals"]
    top_cost = totals[order[0]]["cost"]
    effs = {m: safe_div(totals[m]["cost"], totals[m]["output"]) * 1000 for m in order}
    eff_max = max(effs.values()) if effs else 0

    rows = []
    for m in order:
        v = totals[m]
        e = effs[m]
        col = ("var(--neg)" if e > eff_max * 0.66 else
               "var(--pos)" if e < eff_max * 0.33 else "var(--ink)")
        rows.append(
            '<div class="mrow">'
            '<div class="mname"><span class="chip" style="background:{c}"></span>'
            '<span class="mn">{n}</span></div>'
            '<div class="mshare"><div class="mtrack"><div class="mfill" '
            'style="width:{w:.1f}%;background:{c}"></div></div><span class="mpct">{p}</span></div>'
            '<div class="mcost">{cost}</div><div class="mout">{out}</div>'
            '<div class="meff" style="color:{ec}">{eff}</div></div>'.format(
                c=mcolor[m], n=esc(display_name(m)), w=safe_div(v["cost"], top_cost) * 100,
                p=fmt_pct(safe_div(v["cost"], data["grand_cost"]) * 100),
                cost=fmt_cost(v["cost"]), out=fmt_tokens(v["output"]),
                eff="${:,.2f}".format(e) if v["output"] else "—", ec=col))

    # Insight: most vs least expensive per 1K of finished output, ignoring
    # models too small to be a fair baseline.
    material = [m for m in order if totals[m]["output"] >= 1e6]
    insight = ("Every dollar here is list price applied to local token counts; "
               "the cache read column is what keeps it from being much larger.")
    if len(material) >= 2:
        worst = max(material, key=lambda m: effs[m])
        rest = [m for m in material if m != worst]
        best = min(rest, key=lambda m: effs[m])
        if effs[best] > 0:
            insight = (
                "{} costs {} more than {} per thousand tokens of finished output "
                "(${:,.2f} vs ${:,.2f}). Cheap per-token rates do not survive a long "
                "context window — the model that re-reads the most pays the most.".format(
                    display_name(worst), fmt_mult(effs[worst] / effs[best]),
                    display_name(best), effs[worst], effs[best]))
    return "\n".join(rows), insight


def build_groups(data, a, mcolor):
    """Section 05 — projects folded into the folder tree they came from."""
    span, grand = a["span"], data["grand_cost"]
    groups = defaultdict(lambda: {"children": [], "cost": 0.0, "tokens": 0,
                                  "sessions": 0, "by_day": defaultdict(float)})
    for p in data["projects"]:
        g = groups[p["group"]]
        g["children"].append(p)
        g["cost"] += p["cost"]
        g["tokens"] += p["total_tokens"]
        g["sessions"] += p["sessions"]
        for d, c in p["by_day"].items():
            g["by_day"][d] += c

    # sparkline buckets: the window cut into SPARK_SEGMENTS contiguous slices
    size = max(1, -(-len(span) // SPARK_SEGMENTS))
    buckets = [span[i:i + size] for i in range(0, len(span), size)]
    last = span[-1]
    wk_now = [d for d in span if d > last - timedelta(days=7)]
    wk_prev = [d for d in span if last - timedelta(days=14) < d <= last - timedelta(days=7)]

    out = []
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1]["cost"]):
        by_model = defaultdict(float)
        for p in g["children"]:
            for m, v in p["models"].items():
                by_model[m] += v["cost"]
        dominant = max(by_model, key=lambda m: by_model[m])
        gcolor = mcolor.get(dominant, "var(--accent)")

        vals = [sum(g["by_day"].get(d, 0.0) for d in b) for b in buckets]
        vmax = max(vals) or 1.0
        spark = "".join(
            '<div class="sp" style="height:{h}px;background:{c};opacity:{o}"></div>'.format(
                h=max(2, round(v / vmax * 26)), c=gcolor if v > 0 else "var(--faint)",
                o="{:.2f}".format(0.35 + 0.65 * (v / vmax)) if v > 0 else "0.3")
            for v in vals)

        now = sum(g["by_day"].get(d, 0.0) for d in wk_now)
        prev = sum(g["by_day"].get(d, 0.0) for d in wk_prev)
        if prev <= 0:
            delta, dcolor = ("new" if now > 0 else "—"), "var(--faint)"
        else:
            pct = (now / prev - 1) * 100
            delta = "{}{:.0f}%".format("+" if pct > 0 else "", pct)
            dcolor = "var(--neg)" if pct > 0 else "var(--pos)"

        comp = "".join(
            '<div style="width:{w:.2f}%;background:{c}" title="{t}"></div>'.format(
                w=safe_div(by_model[m], g["cost"]) * 100, c=mcolor.get(m, "var(--accent)"),
                t=esc("{} · {}".format(display_name(m), fmt_cost(by_model[m]))))
            for m in sorted(by_model, key=lambda m: -by_model[m]))

        kids = []
        for p in sorted(g["children"], key=lambda p: -p["cost"]):
            lines = []
            for m, v in sorted(p["models"].items(), key=lambda kv: -kv[1]["cost"]):
                tot = v["total_tokens"] or 1
                stack = "".join(
                    '<div style="width:{w:.2f}%;background:{c}" title="{t}"></div>'.format(
                        w=v["tokens"].get(k, 0) / tot * 100, c=TOKEN_COLORS[k],
                        t=esc("{} · {:,}".format(TOKEN_LABELS[k], v["tokens"].get(k, 0))))
                    for k in TOKEN_TYPES if v["tokens"].get(k, 0) > 0)
                lines.append(
                    '<div class="mm"><div class="mm-n"><span class="chip sm" '
                    'style="background:{c}"></span><span>{n}</span></div>'
                    '<div class="mm-stack">{s}</div><div class="mm-c">{cost}</div></div>'.format(
                        c=mcolor.get(m, "var(--accent)"), n=esc(display_name(m)),
                        s=stack, cost=fmt_cost(v["cost"])))
            kids.append(
                '<details class="kid"><summary class="kid-hd">'
                '<div class="kid-n"><span class="arw">&#9654;</span><span class="kid-t">{n}</span></div>'
                '<div class="kid-k">{tok} tok</div><div class="kid-c">{cost}</div></summary>'
                '<div class="kid-body">{lines}{legend}</div></details>'.format(
                    n=esc(p["child"]), tok=fmt_tokens(p["total_tokens"]),
                    cost=fmt_cost(p["cost"]), lines="".join(lines),
                    legend=build_token_legend("legend sub")))

        meta = "{} path{} · {} session{}".format(
            len(g["children"]), "" if len(g["children"]) == 1 else "s",
            g["sessions"], "" if g["sessions"] == 1 else "s")
        out.append(
            '<details class="grp"><summary class="grp-hd">'
            '<div class="grp-n"><span class="arw">&#9654;</span>'
            '<span class="rail" style="background:{gc}"></span>'
            '<div class="grp-tt"><div class="grp-t">{name}</div><div class="grp-m">{meta}</div></div></div>'
            '<div class="spark" title="{sptitle}">{spark}</div>'
            '<div class="grp-d"><div class="grp-dv" style="color:{dc}">{delta}</div>'
            '<div class="grp-dl">wk / wk</div></div>'
            '<div class="grp-k">{tok} tok</div>'
            '<div class="grp-c"><div class="grp-cv">{cost}</div>'
            '<div class="grp-cp">{pct} of spend</div></div></summary>'
            '<div class="grp-comp">{comp}</div><div class="grp-body">{kids}</div></details>'.format(
                gc=gcolor, name=esc(name), meta=esc(meta),
                sptitle=esc("Cost across {} equal slices of the window".format(len(buckets))),
                spark=spark, dc=dcolor, delta=esc(delta),
                tok=fmt_tokens(g["tokens"]), cost=fmt_cost(g["cost"]),
                pct=fmt_pct(safe_div(g["cost"], grand) * 100), comp=comp, kids="".join(kids)))
    return "\n".join(out)


def heat_color(level):
    if level <= 0:
        return "var(--line2)"
    return "color-mix(in srgb, var(--accent) {:.0f}%, var(--panel2))".format(14 + level * 9.5)


def build_heat(data):
    heat = data["heat"]
    peak = max(heat.values()) if heat else 0
    rows = []
    for wd in range(7):
        cells = []
        for hr in range(24):
            c = heat.get((wd, hr), 0.0)
            # Square-root scale: hourly cost is heavily skewed, so a linear ramp
            # would flatten almost every active hour onto level 1.
            lvl = 0 if c <= 0 or not peak else max(1, round((c / peak) ** 0.5 * 9))
            cells.append('<div class="cell" style="background:{c}" title="{t}"></div>'.format(
                c=heat_color(lvl),
                t=esc("{} {:02d}:00 · {}".format(
                    WEEKDAYS[wd], hr, fmt_cost(c) if c > 0 else "idle"))))
        rows.append('<div class="heat-row"><div class="heat-wd">{}</div>'
                    '<div class="heat-cells">{}</div></div>'.format(
                        WEEKDAYS[wd].upper(), "".join(cells)))
    scale = "".join('<span class="hs" style="background:{}"></span>'.format(heat_color(l))
                    for l in (0, 3, 5, 7, 9))
    ticks = "".join('<div class="ht">{}</div>'.format(h if h % 3 == 0 else "")
                    for h in range(24))
    busiest = max(heat, key=lambda k: heat[k]) if heat else None
    note = ("Busiest hour: {} {:02d}:00 at {}.".format(
        WEEKDAYS[busiest[0]], busiest[1], fmt_cost(heat[busiest])) if busiest else "")
    return "\n".join(rows), scale, ticks, note


def build_drift(data, order, mcolor, last_day):
    weeks = sorted(data["week_model"])[-6:]
    rows = []
    seen = set()
    for w in weeks:
        by_model = data["week_model"][w]
        total = sum(by_model.values())
        if total <= 0:
            continue
        end = min(w + timedelta(days=6), last_day)  # don't label past the window
        label = ("{} – {}".format(fmt_day(w), end.day) if w.month == end.month
                 else "{} – {}".format(fmt_day(w), fmt_day(end)))
        segs = []
        for m in order:
            c = by_model.get(m, 0.0)
            if c <= 0:
                continue
            seen.add(m)
            share = c / total * 100
            segs.append('<div style="width:{w:.2f}%;background:{c}" title="{t}"></div>'.format(
                w=share, c=mcolor.get(m, "var(--accent)"),
                t=esc("{} · {} of week · {}".format(
                    display_name(m), fmt_pct(share), fmt_cost(c)))))
        rows.append(
            '<div class="drift"><div class="drift-hd"><span>{l}</span><span>{t}</span></div>'
            '<div class="drift-bar">{s}</div></div>'.format(
                l=esc(label), t=fmt_cost0(total), s="".join(segs)))
    legend = "".join(
        '<span class="li"><span class="sw" style="background:{c}"></span>{n}</span>'.format(
            c=mcolor[m], n=esc(display_name(m))) for m in order if m in seen)
    return "\n".join(rows), legend


SEV = {"high": ("var(--neg)", "Act on this"), "medium": ("var(--accent)", "Worth changing"),
       "low": ("var(--muted)", "Good to know"), "good": ("var(--pos)", "Healthy")}


def fmt_when(dt):
    """Local 'Dec 12, 14:00' for a UTC datetime."""
    local = dt.astimezone()
    return "{} {}, {:02d}:{:02d}".format(MONTHS[local.month - 1], local.day, local.hour, local.minute)


def build_window_cells(data):
    """The plan-limit windows measured from the logs, in API-equivalent dollars."""
    w = data.get("windows") or {}
    cells = []
    for key, label in (("five_hour", "5 hours"), ("seven_day", "7 days")):
        v = w.get(key)
        if not v:
            continue
        cells.append(
            '<div class="lim"><div class="lim-l">Last {l}</div>'
            '<div class="lim-v">{c}</div><div class="lim-s">ending now</div></div>'
            .format(l=label, c=fmt_cost(v["current"])))
        if v["peak_start"] is not None:
            cells.append(
                '<div class="lim"><div class="lim-l">Heaviest {l}</div>'
                '<div class="lim-v">{c}</div><div class="lim-s">from {t}</div></div>'
                .format(l=label, c=fmt_cost(v["peak"]), t=esc(fmt_when(v["peak_start"]))))
    return "".join(cells)


def build_plan_banner(plan, data):
    """Explain what the dollar figures mean for *this* reader's billing.

    On a subscription the limits decide whether work stops, so they come first:
    real percentages when Claude Code has stored them, otherwise the same
    5-hour and 7-day windows measured from the logs.
    """
    if plan["kind"] == "subscription":
        lede = ("You're on a <b>Claude subscription</b>. Your plan limits decide when "
                "work stops, so they come first. The dollar figures on this page are "
                "<b>not a bill</b>: they show what the same work would cost at API "
                "prices, which tracks how fast you use your limits.")
    elif plan["kind"] == "api":
        lede = ("You're on <b>API billing</b>, so these figures approximate real "
                "charges — list prices applied to local token counts. Your invoice "
                "is the authority; discounts and negotiated rates aren't reflected here.")
    else:
        lede = ("We couldn't tell how this account is billed, so treat the dollars as "
                "a <b>relative measure</b> — good for comparing projects and models "
                "against each other, not for predicting a bill.")

    limits = ""
    if plan["limits"]:
        cells = []
        for l in plan["limits"]:
            pct = max(0.0, min(100.0, l["pct"]))
            band, col = (("high", "var(--neg)") if pct >= 75 else
                         ("medium", "var(--accent)") if pct >= 40 else ("low", "var(--pos)"))
            cells.append(
                '<div class="lim"><div class="lim-l">{l}</div>'
                '<div class="lim-v">{p:.0f}% <span class="lim-s">used ({b})</span></div>'
                '<div class="lim-track" role="img" aria-label="{p:.0f}% used">'
                '<div style="width:{p:.0f}%;background:{c}"></div></div>'
                '</div>'.format(l=esc(l["label"]), c=col, p=pct, b=band))
        age = plan["limits_age_h"]
        stamp = ("as of {:.0f}h ago".format(age) if age and age >= 1
                 else "just now" if age is not None else "cached")
        limits = ('<div class="limits"><div class="limits-hd">Plan limit use '
                  '<span>({})</span></div><div class="limits-row">{}</div></div>'
                  .format(esc(stamp), "".join(cells)))
    if plan["kind"] == "subscription":
        note = ("" if plan["limits"] else
                '<p class="lim-note">Claude Code doesn&rsquo;t store your limit percentages '
                'on this computer, so this measures the same windows from your logs. '
                'The <code class="mono">/usage</code> command in Claude Code shows the real '
                'percentages.</p>')
        limits += ('<div class="limits"><div class="limits-hd">Usage in your limit windows '
                   '<span>(API-equivalent)</span></div><div class="limits-row">{}</div>{}</div>'
                   .format(build_window_cells(data), note))
    return ('<div class="plan"><div class="plan-tag">{}</div>'
            '<div class="plan-body"><p>{}</p>{}</div></div>'
            .format(esc(plan["label"]), lede, limits))


def build_findings(issues, healthy):
    if not issues and not healthy:
        return ('<p class="desc">Not enough activity in this window to review. '
                'Try a longer window with <code class="mono">--days 30</code>.</p>')
    out = []
    for i, f in enumerate(issues, 1):
        col, lbl = SEV[f.severity]
        out.append(
            '<details class="find"{open}>'
            '<summary class="find-hd">'
            '<span class="arw">&#9654;</span>'
            '<span class="find-n">{n:02d}</span>'
            '<span class="find-t">{title}</span>'
            '<span class="find-sev" style="color:{col};border-color:{col}">{lbl}</span>'
            '</summary>'
            '<div class="find-body">'
            '<div class="find-stat">{stat}</div>'
            '<div class="find-why"><span class="k">Why it matters</span>{why}</div>'
            '<div class="find-act"><span class="k">What to do</span>{act}</div>'
            '</div></details>'.format(
                open=" open" if i <= 2 else "", n=i, title=esc(f.title), col=col,
                lbl=esc(lbl), stat=esc(f.stat), why=esc(f.why), act=esc(f.action)))
    if healthy:
        rows = "".join(
            '<div class="ok"><span class="mk" style="color:var(--pos)">&#10003;</span>'
            '<span><b>{}</b> &mdash; {}</span></div>'.format(esc(f.title), esc(f.stat))
            for f in healthy)
        out.append('<div class="oks"><div class="oks-hd">Already in good shape</div>'
                   + rows + '</div>')
    return "\n".join(out)


PRIMER = [
    ("What is a token?",
     "Roughly three quarters of a word. Everything you send and everything the model "
     "writes is counted in tokens, and that count is what you're charged for — or, on "
     "a subscription, what counts against your limits."),
    ("Why is most of my usage &ldquo;cache read&rdquo;?",
     "The model has no memory between turns, so your whole conversation is re-sent "
     "every single time it answers. Repeated content is cached and re-read at a "
     "small fraction of the normal price (a tenth to a fortieth, depending on the model) — cheap per token, but you pay it on every turn, which "
     "is why it dominates the totals."),
    ("Why is output such a small share?",
     "You're mostly paying for the model to <em>read</em> — your files, your history, "
     "your tool results — not to write. That means asking for shorter answers saves "
     "almost nothing. Keeping less context in play saves a lot."),
    ("What actually reduces my usage?",
     "Three things, in order of effect: use a cheaper model when the task doesn't need "
     "a stronger one, keep sessions short and focused, and point the model at specific "
     "files rather than letting it explore. The review above tells you which of these "
     "is your bottleneck."),
]


def build_primer():
    return "".join(
        '<details class="faq"><summary><span class="arw">&#9654;</span>{q}</summary>'
        '<p>{a}</p></details>'.format(q=q, a=aa) for q, aa in PRIMER)


def build_rates(order):
    out = []
    for m in order:
        inp, w5, w1, rd, o = rate_row(m)
        note = "" if known_model(m) else '<span class="dflt">&nbsp;(default)</span>'
        out.append('<div class="rate"><span class="rn">{n}</span> &nbsp;in ${i:g} &nbsp;cache write '
                   '${w5:g} (5&nbsp;min) / ${w1:g} (1&nbsp;h) &nbsp;cache read ${rd:g} &nbsp;out ${o:g}{x}</div>'
                   .format(n=esc(display_name(m)), i=inp, w5=w5, w1=w1, rd=rd, o=o, x=note))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Page template — fully static: no JavaScript, so it renders anywhere.
# Theme switching uses CSS :has() on hidden radios.
# ---------------------------------------------------------------------------

LIGHT_VARS = """
  --paper:#f2eee4;--panel:#fbf9f4;--panel2:#f6f2e7;--ink:#26140a;--muted:#5d564a;--faint:#7d7564;
  --line:#e2dbc9;--line2:#ece6d7;--accent:#866320;--accent-soft:#f0e4c8;
  --pos:#3f5147;--neg:#9c423c;
  --mc0:#3f5147;--mc1:#495b6c;--mc2:#a4561f;--mc3:#8c6a25;--mc4:#9c423c;--mc5:#716a56;
  --shadow:0 1px 2px rgba(38,20,10,.05);"""

DARK_VARS = """
  --paper:#26140a;--panel:#301d0e;--panel2:#3a2513;--ink:#f4f1ea;--muted:#c2b49b;--faint:#9a8c72;
  --line:#43301c;--line2:#382817;--accent:#d0aa68;--accent-soft:#3a2a12;
  --pos:#96c8a5;--neg:#ee6c64;
  --mc0:#96c8a5;--mc1:#96b4cd;--mc2:#e28a4a;--mc3:#d0aa68;--mc4:#ee6c64;--mc5:#a89e88;
  --shadow:0 1px 3px rgba(0,0,0,.4);"""

TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="description" content="Estimated Claude Code token usage and spend — by day, model, and project — computed locally from your session logs. A zero-dependency dashboard by MountainLabs.ai.">
<title>Claude Code — Token &amp; Cost Report</title>
<style>
/* MountainLabs.ai palette — forest/stone/slate identity hues, warm #26140A base,
   amber spend accent; sage->rust->red reserved for semantic use. */
:root{__LIGHT__
  --serif:"Iowan Old Style","Palatino Linotype",Palatino,Georgia,"Times New Roman",serif;
  --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
}
@media (prefers-color-scheme:dark){:root{__DARK__
}}
/* Manual override (zero-JS, CSS :has). Auto follows the OS; Light/Dark force it. */
html:has(#t-light:checked){__LIGHT__
}
html:has(#t-dark:checked){__DARK__
}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);
  line-height:1.5;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:underline;text-underline-offset:2px}
a:hover{color:var(--ink)}
summary{cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}
details[open]>summary .arw{transform:rotate(90deg)}
.wrap{max-width:1140px;margin:0 auto;padding:56px 32px 96px}
.mono{font-family:var(--mono)}
.eyebrow{font-family:var(--mono);font-size:10.5px;letter-spacing:.2em;text-transform:uppercase;color:var(--faint)}

/* header */
header.top{display:flex;justify-content:space-between;align-items:flex-end;gap:36px;flex-wrap:wrap;
  border-bottom:2px solid var(--ink);padding-bottom:20px}
h1{font-family:var(--serif);font-size:52px;font-weight:600;letter-spacing:-.025em;line-height:1;
  margin:14px 0 0;color:var(--ink)}
.lede{margin:14px 0 0;max-width:56ch;font-size:15px;line-height:1.6;color:var(--muted);text-wrap:pretty}
.hright{flex:1 1 320px;display:flex;flex-direction:column;align-items:flex-end;gap:14px}
.themebar{position:relative;display:inline-flex;border:1px solid var(--line);border-radius:8px;
  overflow:hidden;background:var(--panel)}
.themebar label{font-family:var(--mono);font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;
  padding:6px 12px;cursor:pointer;color:var(--muted);user-select:none;border-left:1px solid var(--line2)}
.themebar label:first-of-type{border-left:0}
.themebar label:hover{color:var(--ink)}
.themebar .vh:checked + label{background:var(--accent-soft);color:var(--ink);font-weight:600}
.themebar .vh:focus-visible + label{outline:2px solid var(--accent);outline-offset:-2px}
.vh{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);
  white-space:nowrap;border:0}
.rangebox{text-align:right}
.rangebox .r{font-family:var(--mono);font-size:13px;color:var(--ink);font-variant-numeric:tabular-nums;
  letter-spacing:-.01em}
.rangebox .s{font-size:12px;color:var(--muted);margin-top:3px}

.note{display:flex;gap:12px;align-items:baseline;font-size:12.5px;line-height:1.55;color:var(--muted);
  background:var(--accent-soft);border:1px solid var(--line);border-radius:10px;padding:13px 16px;margin:22px 0 0}
.note .tag{font-family:var(--mono);font-size:10px;letter-spacing:.1em;color:var(--accent);
  text-transform:uppercase;white-space:nowrap;padding-top:2px}
.note b{color:var(--ink)}
.note code{font-family:var(--mono);font-size:11.5px}

/* section furniture */
section{margin:76px 0 0}
.sec-head{border-bottom:1px solid var(--line);padding-bottom:14px;max-width:660px}
.sec-head.wide{max-width:none;display:flex;align-items:flex-end;justify-content:space-between;
  gap:28px;flex-wrap:wrap}
.sec-head h2{font-family:var(--serif);font-size:29px;font-weight:600;letter-spacing:-.02em;
  margin:9px 0 0;color:var(--ink)}
.sec-head .desc{margin:9px 0 0;font-size:14px;line-height:1.6;color:var(--muted);text-wrap:pretty}
.snum{font-family:var(--mono);font-size:10.5px;letter-spacing:.18em;text-transform:uppercase;color:var(--faint)}
.panel{background:var(--panel);border:1px solid var(--line);border-top:0;border-radius:0 0 14px 14px;
  box-shadow:var(--shadow)}
.mk{font-family:var(--mono);font-size:10px;color:var(--accent)}

/* 01 headline */
.headline{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:44px;margin-top:20px;
  align-items:start}
.verdict h2{font-family:var(--serif);font-size:38px;font-weight:600;line-height:1.14;letter-spacing:-.02em;
  margin:0;color:var(--ink);text-wrap:pretty}
.verdict p{margin:16px 0 0;font-size:15.5px;line-height:1.65;color:var(--muted);max-width:52ch;text-wrap:pretty}
.facts{display:flex;gap:28px;flex-wrap:wrap;margin-top:28px;padding-top:24px;border-top:1px solid var(--line2)}
.fact{min-width:150px}
.fact-v{font-family:var(--mono);font-size:22px;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.fact-l{font-size:12.5px;color:var(--muted);margin-top:5px;max-width:22ch;line-height:1.45}
.pacecard{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:22px 24px 20px;
  box-shadow:var(--shadow)}
.pace-lbl{font-family:var(--mono);font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--faint)}
.pace-big{display:flex;align-items:baseline;gap:10px;margin-top:12px}
.pace-big .v{font-family:var(--mono);font-size:38px;font-weight:600;letter-spacing:-.03em;
  font-variant-numeric:tabular-nums;color:var(--accent);line-height:1}
.pace-big .u{font-size:13px;color:var(--muted)}
.pace-sub{font-size:12.5px;color:var(--muted);margin-top:10px;line-height:1.5}
.pace-sub b{color:var(--ink);font-family:var(--mono)}
.pace-rule{height:1px;background:var(--line2);margin:18px 0}
.pace-row{display:flex;justify-content:space-between;align-items:baseline;gap:14px;padding:7px 0}
.pace-l{font-size:12.5px;color:var(--muted)}
.pace-v{font-family:var(--mono);font-size:13px;font-weight:600;font-variant-numeric:tabular-nums}

/* kpi strip */
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(212px,1fr));border:1px solid var(--line);
  border-radius:14px;overflow:hidden;background:var(--panel);box-shadow:var(--shadow);margin-top:64px}
.kpi{padding:22px 24px 24px;border-left:1px solid var(--line2)}
.kpi:first-child{border-left:0}
.kpi-accent{background:linear-gradient(165deg,var(--accent-soft),var(--panel) 70%)}
.kpi-l{font-family:var(--mono);font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--faint)}
.kpi-v{font-family:var(--mono);font-size:27px;font-weight:600;letter-spacing:-.025em;margin-top:14px;
  font-variant-numeric:tabular-nums;line-height:1}
.kpi-s{font-size:12px;color:var(--muted);margin-top:9px;line-height:1.45}

/* 02 cadence */
.chart-legend{display:flex;gap:18px;font-size:11px;color:var(--muted);align-items:center;white-space:nowrap;
  flex-wrap:wrap}
.chart-legend span.k{display:flex;align-items:center;gap:7px}
.chart-legend .sw{width:11px;height:11px;border-radius:2px}
.chart-body{padding:30px 26px 18px}
.plot{display:flex;gap:26px}
.yaxis{display:flex;flex-direction:column;justify-content:space-between;height:__CHARTH__px;text-align:right;
  font-family:var(--mono);font-size:9.5px;color:var(--faint);font-variant-numeric:tabular-nums}
.plotarea{flex:1;min-width:0}
.chart{position:relative;height:__CHARTH__px;display:flex;align-items:flex-end;gap:5px;
  border-bottom:1px solid var(--line)}
.bar{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:stretch}
.bar-lbl{font-family:var(--mono);font-size:9.5px;font-weight:600;text-align:center;
  font-variant-numeric:tabular-nums;margin-bottom:5px;white-space:nowrap}
.bar-col{border-radius:3px 3px 0 0}
.overlay{position:absolute;left:0;right:0;top:0;bottom:0;width:100%;height:100%;pointer-events:none;overflow:visible}
.xaxis{display:flex;gap:5px;margin-top:9px}
.xlab{flex:1;min-width:0;text-align:center}
.xd{font-family:var(--mono);font-size:11px;font-variant-numeric:tabular-nums}
.xw{font-family:var(--mono);font-size:8.5px;letter-spacing:.06em;color:var(--faint);margin-top:2px}
.notes{display:flex;flex-wrap:wrap;gap:10px 28px;margin-top:22px;padding-top:16px;
  border-top:1px solid var(--line2);font-size:12.5px;color:var(--muted)}
.note-item{display:flex;gap:8px;align-items:baseline}

/* 03 anatomy */
.anat-body{padding:30px 28px}
.comp{margin-bottom:26px}
.comp-hd{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:9px}
.comp-t{font-family:var(--mono);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;
  color:var(--ink);font-weight:600}
.comp-n{font-family:var(--mono);font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.comp-bar{display:flex;height:34px;border-radius:5px;overflow:hidden;background:var(--line2)}
.seg{display:flex;align-items:center;justify-content:center;overflow:hidden}
.seg span{font-family:var(--mono);font-size:10px;font-weight:600;color:rgba(255,255,255,.94);
  white-space:nowrap;letter-spacing:.02em}
.legend{display:flex;gap:20px;flex-wrap:wrap;margin-top:4px;font-size:12px;color:var(--muted)}
.legend .li{display:flex;align-items:center;gap:8px}
.legend .sw{width:11px;height:11px;border-radius:2px}
.legend.sub{gap:16px;margin-top:9px;padding-left:138px;font-size:10.5px;color:var(--faint)}
.legend.sub .sw{width:8px;height:8px}
.anats{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:1px;background:var(--line2);
  border:1px solid var(--line2);border-radius:12px;overflow:hidden;margin-top:30px}
.anat{background:var(--panel2);padding:20px 22px}
.anat-v{font-family:var(--mono);font-size:26px;font-weight:600;letter-spacing:-.025em;
  font-variant-numeric:tabular-nums;line-height:1}
.anat-l{font-family:var(--mono);font-size:9.5px;letter-spacing:.13em;text-transform:uppercase;
  color:var(--faint);margin-top:11px}
.anat-d{font-size:12.5px;color:var(--muted);margin-top:7px;line-height:1.5;text-wrap:pretty}

/* 04 model economics */
.mbody{padding:28px 28px 24px}
.mhead,.mrow{display:grid;grid-template-columns:150px 1fr 96px 88px 104px;gap:14px}
.mhead{padding:0 0 10px;border-bottom:1px solid var(--line);font-family:var(--mono);font-size:9.5px;
  letter-spacing:.12em;text-transform:uppercase;color:var(--faint)}
.mhead .r{text-align:right}
.mrow{align-items:center;padding:13px 0;border-bottom:1px solid var(--line2)}
.mname{display:flex;align-items:center;gap:9px;min-width:0}
.chip{width:10px;height:10px;border-radius:2px;flex:none}
.chip.sm{width:8px;height:8px}
.mn{font-size:13.5px;font-weight:600;letter-spacing:-.01em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mshare{display:flex;align-items:center;gap:10px}
.mtrack{flex:1;height:8px;border-radius:4px;background:var(--line2);overflow:hidden}
.mfill{height:100%;border-radius:4px}
.mpct{font-family:var(--mono);font-size:11px;color:var(--faint);font-variant-numeric:tabular-nums;
  width:34px;text-align:right}
.mcost{font-family:var(--mono);font-size:13px;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}
.mout{font-family:var(--mono);font-size:12px;text-align:right;color:var(--muted);font-variant-numeric:tabular-nums}
.meff{font-family:var(--mono);font-size:13px;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}
.insight{display:flex;gap:9px;align-items:baseline;margin-top:16px;font-size:12.5px;color:var(--muted);
  line-height:1.55;max-width:74ch}

/* 05 projects */
.groups{display:flex;flex-direction:column;gap:10px;margin-top:20px}
.grp{background:var(--panel);border:1px solid var(--line);border-radius:13px;box-shadow:var(--shadow);
  overflow:hidden}
.grp-hd{display:grid;grid-template-columns:1fr 96px 104px 78px 108px;gap:16px;align-items:center;padding:16px 20px}
.grp-n{display:flex;align-items:center;gap:11px;min-width:0}
.arw{color:var(--faint);font-size:9px;display:inline-block;transition:transform .18s;flex:none}
.rail{width:9px;height:26px;border-radius:2px;flex:none}
.grp-tt{min-width:0}
.grp-t{font-size:15px;font-weight:600;letter-spacing:-.012em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.grp-m{font-family:var(--mono);font-size:10.5px;color:var(--faint);margin-top:2px}
.spark{display:flex;align-items:flex-end;gap:2px;height:26px}
.sp{flex:1;border-radius:1px}
.grp-d{text-align:right}
.grp-dv{font-family:var(--mono);font-size:12.5px;font-weight:600;font-variant-numeric:tabular-nums}
.grp-dl{font-family:var(--mono);font-size:9px;letter-spacing:.1em;text-transform:uppercase;color:var(--faint);margin-top:2px}
.grp-k{font-family:var(--mono);font-size:12px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}
.grp-c{text-align:right}
.grp-cv{font-family:var(--mono);font-size:17px;font-weight:600;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.grp-cp{font-family:var(--mono);font-size:10px;color:var(--faint);margin-top:2px}
.grp-comp{height:7px;display:flex;margin:0 20px;border-radius:4px;overflow:hidden;background:var(--line2)}
.grp-body{padding:16px 20px 18px}
.kid{border-top:1px solid var(--line2)}
.kid-hd{display:grid;grid-template-columns:1fr 90px 86px;gap:14px;align-items:center;padding:11px 0 11px 4px}
.kid-n{display:flex;align-items:center;gap:10px;min-width:0}
.kid-n .arw{font-size:8px}
.kid-t{font-family:var(--mono);font-size:12.5px;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kid-k{font-family:var(--mono);font-size:11px;color:var(--faint);text-align:right;font-variant-numeric:tabular-nums}
.kid-c{font-family:var(--mono);font-size:13px;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}
.kid-body{padding:4px 0 14px 22px}
.mm{display:grid;grid-template-columns:130px 1fr 74px;gap:13px;align-items:center;padding:6px 0}
.mm-n{display:flex;align-items:center;gap:8px;min-width:0;font-family:var(--mono);font-size:11px}
.mm-n span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mm-stack{display:flex;height:10px;border-radius:2px;overflow:hidden;background:var(--line2)}
.mm-c{font-family:var(--mono);font-size:11.5px;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}

/* 06 rhythm */
.rhythm{display:grid;grid-template-columns:1.5fr 1fr;gap:16px;margin-top:20px;align-items:start}
.card{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:22px 24px;box-shadow:var(--shadow)}
.card-hd{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:12px}
.card-t{font-size:14.5px;font-weight:600;letter-spacing:-.01em}
.card-p{margin:6px 0 20px;font-size:12.5px;color:var(--muted);line-height:1.5}
.hscale{display:flex;align-items:center;gap:7px;font-family:var(--mono);font-size:9.5px;color:var(--faint);
  letter-spacing:.08em;text-transform:uppercase}
.hs{width:13px;height:9px;border-radius:1px;border:1px solid var(--line)}
.heat{margin-top:18px}
.heat-row{display:flex;align-items:center;gap:9px;margin-bottom:3px}
.heat-wd{font-family:var(--mono);font-size:9.5px;letter-spacing:.08em;color:var(--faint);width:24px}
.heat-cells{display:flex;gap:2px;flex:1}
.cell{flex:1;height:15px;border-radius:2px}
.hticks{display:flex;gap:2px;margin:6px 0 0 33px}
.ht{flex:1;text-align:center;font-family:var(--mono);font-size:8px;color:var(--faint)}
.heat-note{margin:12px 0 0;font-size:12px;color:var(--muted)}
.drift{margin-bottom:16px}
.drift-hd{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px;
  font-family:var(--mono);font-size:10.5px;font-variant-numeric:tabular-nums}
.drift-hd span:first-child{color:var(--ink)}
.drift-hd span:last-child{color:var(--faint)}
.drift-bar{display:flex;height:22px;border-radius:4px;overflow:hidden;background:var(--line2)}
.dlegend{display:flex;gap:12px;flex-wrap:wrap;margin-top:4px;font-size:10.5px;color:var(--faint)}
.dlegend .li{display:flex;align-items:center;gap:6px}
.dlegend .sw{width:8px;height:8px;border-radius:2px}

/* plan banner */
.plan{display:flex;gap:14px;align-items:flex-start;background:var(--panel);border:1px solid var(--line);
  border-radius:12px;padding:16px 18px;margin:22px 0 0;box-shadow:var(--shadow)}
.plan-tag{font-family:var(--mono);font-size:10px;letter-spacing:.1em;text-transform:uppercase;
  color:var(--accent);white-space:nowrap;padding:4px 9px;border:1px solid var(--line);
  border-radius:99px;background:var(--accent-soft);flex:none;margin-top:1px}
.plan-body{min-width:0;flex:1}
.plan-body p{margin:0;font-size:13px;line-height:1.6;color:var(--muted);text-wrap:pretty}
.plan-body b{color:var(--ink)}
.limits{margin-top:14px;padding-top:13px;border-top:1px solid var(--line2)}
.limits-hd{font-family:var(--mono);font-size:9.5px;letter-spacing:.13em;text-transform:uppercase;
  color:var(--faint);margin-bottom:10px}
.limits-hd span{text-transform:none;letter-spacing:0}
.limits-row{display:flex;gap:26px;flex-wrap:wrap}
.lim{min-width:132px;flex:1 1 132px}
.lim-l{font-size:11.5px;color:var(--muted)}
.lim-v{font-family:var(--mono);font-size:19px;font-weight:600;font-variant-numeric:tabular-nums;
  letter-spacing:-.02em;margin-top:2px}
.lim-s{font-size:12px;color:var(--muted);font-weight:400;font-family:inherit}
.lim-note{margin:10px 0 0;font-size:13px;color:var(--muted);max-width:68ch}
.lim-track{height:5px;border-radius:3px;background:var(--line2);overflow:hidden;margin-top:6px}
.lim-track div{height:100%;border-radius:3px}

/* 07 review */
.finds{display:flex;flex-direction:column;gap:9px;margin-top:20px}
.find{background:var(--panel);border:1px solid var(--line);border-radius:12px;
  box-shadow:var(--shadow);overflow:hidden}
.find-hd{display:flex;align-items:center;gap:12px;padding:15px 18px}
.find-n{font-family:var(--mono);font-size:11px;color:var(--faint);font-variant-numeric:tabular-nums;flex:none}
.find-t{font-size:14.5px;font-weight:600;letter-spacing:-.012em;flex:1;min-width:0;text-wrap:pretty}
.find-sev{font-family:var(--mono);font-size:9px;letter-spacing:.1em;text-transform:uppercase;
  border:1px solid;border-radius:99px;padding:3px 8px;white-space:nowrap;flex:none}
.find-body{padding:0 18px 18px 42px}
.find-stat{font-size:13px;color:var(--ink);background:var(--panel2);border-left:2px solid var(--accent);
  border-radius:0 6px 6px 0;padding:10px 13px;line-height:1.55;text-wrap:pretty}
.find-why,.find-act{margin-top:14px;font-size:13px;line-height:1.65;color:var(--muted);text-wrap:pretty}
.find-why .k,.find-act .k{display:block;font-family:var(--mono);font-size:9.5px;letter-spacing:.13em;
  text-transform:uppercase;color:var(--faint);margin-bottom:5px}
.oks{margin-top:6px;background:var(--panel2);border:1px solid var(--line2);border-radius:12px;padding:16px 18px}
.oks-hd{font-family:var(--mono);font-size:9.5px;letter-spacing:.13em;text-transform:uppercase;
  color:var(--faint);margin-bottom:10px}
.ok{display:flex;gap:9px;align-items:baseline;font-size:12.5px;color:var(--muted);line-height:1.55;
  margin-top:6px;text-wrap:pretty}
.ok b{color:var(--ink);font-weight:600}
.faq{border-top:1px solid var(--line2)}
.faq summary{display:flex;gap:10px;align-items:center;padding:13px 2px;font-size:13.5px;
  font-weight:600;letter-spacing:-.01em;color:var(--ink)}
.faq p{margin:0 0 15px 22px;font-size:13px;line-height:1.65;color:var(--muted);max-width:74ch;text-wrap:pretty}

/* footer */
footer{margin:80px 0 0;padding-top:28px;border-top:2px solid var(--ink)}
.fcols{display:grid;grid-template-columns:1fr 1fr;gap:52px}
.fhd{font-family:var(--mono);font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--faint)}
.rates{display:grid;grid-template-columns:1fr 1fr;gap:6px 24px;margin-top:14px}
.rate{font-family:var(--mono);font-size:11.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.rate .rn{color:var(--ink)}
.rate .dflt{color:var(--faint)}
.fnote{margin:18px 0 0;font-size:12px;line-height:1.6;color:var(--muted);max-width:52ch;text-wrap:pretty}
.fmeth{margin-top:14px;display:flex;flex-direction:column;gap:8px}
.fmeth div{display:flex;gap:9px;align-items:baseline;font-size:12px;color:var(--muted);line-height:1.5}

@media(max-width:900px){
  .rhythm{grid-template-columns:1fr}
  .mhead,.mrow{grid-template-columns:120px 1fr 84px 76px}
  .mhead .h-out,.mrow .mout{display:none}
  .grp-hd{grid-template-columns:1fr 78px 92px}
  .spark,.grp-k{display:none}
}
@media(max-width:720px){
  .wrap{padding:36px 18px 64px}
  h1{font-size:36px}
  .verdict h2{font-size:28px}
  .sec-head h2{font-size:23px}
  .fcols{grid-template-columns:1fr;gap:32px}
  .rates{grid-template-columns:1fr}
  .mm{grid-template-columns:100px 1fr 66px}
  .legend.sub{padding-left:0}
  .chart{gap:2px}.xaxis{gap:2px}
  .plot{gap:12px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="wrap">

  <header class="top">
    <div>
      <div class="eyebrow">MountainLabs.ai &nbsp;&middot;&nbsp; Claude Code Telemetry</div>
      <h1>Token &amp; Cost Report</h1>
      <p class="lede">Estimated spend reconstructed from the Claude Code session transcripts on this machine. Nothing left your computer to build this page.</p>
    </div>
    <div class="hright">
      <div class="themebar" role="group" aria-label="Color theme">
        <input class="vh" type="radio" name="theme" id="t-auto" checked>
        <label for="t-auto">auto</label>
        <input class="vh" type="radio" name="theme" id="t-light">
        <label for="t-light">light</label>
        <input class="vh" type="radio" name="theme" id="t-dark">
        <label for="t-dark">dark</label>
      </div>
      <div class="rangebox">
        <div class="r">__RANGE__</div>
        <div class="s">__SPANDAYS__ calendar days &nbsp;&middot;&nbsp; __ACTIVEDAYS__ with activity &nbsp;&middot;&nbsp; __RESPONSES__ responses</div>
      </div>
    </div>
  </header>

  <div class="note">
    <span class="tag">Estimate</span>
    <span>List-price math applied to local token counts &mdash; <b>not your Anthropic invoice</b>. Each reply is priced at its model&rsquo;s published rates, with 5-minute and 1-hour cache writes priced separately. Deduplicated by message ID. Official figures live at console.anthropic.com.</span>
  </div>

  __PLAN__

  <section style="margin:52px 0 0;border-top:1px solid var(--line);padding-top:36px">
    <div class="snum">01 &nbsp;&middot;&nbsp; The headline</div>
    <div class="headline">
      <div class="verdict">
        <h2>__VERDICT_TITLE__</h2>
        <p>__VERDICT_BODY__</p>
        <div class="facts">__FACTS__</div>
      </div>
      <div class="pacecard">
        <div class="pace-lbl">Pace</div>
        <div class="pace-big"><div class="v">__PACE__</div><div class="u">/ 30 days</div></div>
        <div class="pace-sub">Extrapolated from the trailing 7-day average of <b>__RATE7__</b>/day.</div>
        <div class="pace-rule"></div>
        __PACEROWS__
      </div>
    </div>
  </section>

  <div class="kpis">__KPIS__</div>

  <section>
    <div class="sec-head wide">
      <div style="max-width:620px">
        <div class="snum">02 &nbsp;&middot;&nbsp; Cadence</div>
        <h2>Where the days went</h2>
        <p class="desc">Every calendar day in the window, including the quiet ones. The line is a trailing 7-day mean.</p>
      </div>
      <div class="chart-legend">
        <span class="k"><span class="sw" style="background:var(--mc1)"></span>daily</span>
        <span class="k"><span class="sw" style="height:2px;border-radius:0;background:var(--accent)"></span>7-day mean</span>
        <span class="k"><span class="sw" style="height:0;border-radius:0;border-top:1px dashed var(--faint)"></span>window mean</span>
      </div>
    </div>
    <div class="panel chart-body">
      <div class="plot">
        <div class="yaxis">__YTICKS__</div>
        <div class="plotarea">
          <div class="chart">
            __BARS__
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" class="overlay" aria-hidden="true">
              <line x1="0" y1="__MEANY__" x2="100" y2="__MEANY__" stroke="var(--faint)" stroke-width="1" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"></line>
              <polyline points="__TRENDPTS__" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"></polyline>
            </svg>
          </div>
          <div class="xaxis">__DAYLABELS__</div>
        </div>
      </div>
      <div class="notes">__CADENCE_NOTES__</div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <div class="snum">03 &nbsp;&middot;&nbsp; Anatomy of the bill</div>
      <h2>You are not paying for output. You are paying for context.</h2>
      <p class="desc">The same four token types, weighted two ways: by volume, then by dollars. The gap between the bars is the story.</p>
    </div>
    <div class="panel anat-body">
      __COMPBARS__
      __TOKEN_LEGEND__
      <div class="anats">__ANATOMY__</div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <div class="snum">04 &nbsp;&middot;&nbsp; Model economics</div>
      <h2>What each model actually costs you</h2>
      <p class="desc">Share of spend, then the number list prices hide: all-in dollars per thousand tokens of real output, context overhead included.</p>
    </div>
    <div class="panel mbody">
      <div class="mhead"><div>Model</div><div>Share of spend</div><div class="r">Spend</div>
        <div class="r h-out">Output</div><div class="r">$ / 1K out</div></div>
      __MODELROWS__
      <div class="insight"><span class="mk">&#9656;</span><span>__MODEL_INSIGHT__</span></div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <div class="snum">05 &nbsp;&middot;&nbsp; Projects</div>
      <h2>Spend by workstream</h2>
      <p class="desc">Folded into the folder tree they came from, so the number you can defend to a client sits at the top level. Open a row for its session paths; open a path for its token split.</p>
    </div>
    <div class="groups">__GROUPS__</div>
  </section>

  <section>
    <div class="sec-head wide">
      <div style="max-width:620px">
        <div class="snum">06 &nbsp;&middot;&nbsp; Rhythm &amp; drift</div>
        <h2>When you burn, and what you burn it on</h2>
        <p class="desc">The same spend bucketed two more ways: by local hour of the week, and by calendar week per model.</p>
      </div>
    </div>
    <div class="rhythm">
      <div class="card">
        <div class="card-hd">
          <div class="card-t">Hour of day &times; weekday</div>
          <div class="hscale"><span>cool</span>__HEATSCALE__<span>hot</span></div>
        </div>
        <div class="heat">
          __HEAT__
          <div class="hticks">__HOURTICKS__</div>
        </div>
        <p class="heat-note">__HEATNOTE__</p>
      </div>
      <div class="card">
        <div class="card-t">Model mix drift</div>
        <p class="card-p">Share of weekly spend. Watch the expensive tiers creep upward.</p>
        __DRIFT__
        <div class="dlegend">__DRIFT_LEGEND__</div>
      </div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <div class="snum">07 &nbsp;&middot;&nbsp; Review</div>
      <h2>What to change, and why</h2>
      <p class="desc">Generated from the numbers above, not a checklist &mdash; each item below fired because something in <em>your</em> usage triggered it, and carries the evidence that set it off. Ordered by how much it would move.</p>
    </div>
    <div class="finds">__FINDINGS__</div>

    <div style="margin-top:34px">
      <div class="snum">Plain-language primer</div>
      <div style="margin-top:12px;border-bottom:1px solid var(--line2)">__PRIMER__</div>
    </div>
  </section>

  <footer>
    <div class="fcols">
      <div>
        <div class="fhd">Rates applied &mdash; $ per 1M tokens</div>
        <div class="rates">__RATES__</div>
        <p class="fnote">Cache writes bill at 1.25&times; the input price (5-minute) or 2&times; (1-hour). Cache reads cost 0.025&times;&ndash;0.1&times; the input price, depending on the model. Fast mode, US-only processing and long Haiku&nbsp;5.5 prompts use their own published prices. Web search is billed at $10 per 1,000 searches. Unknown model IDs are priced as Opus&nbsp;5.5 and flagged above.</p>
      </div>
      <div>
        <div class="fhd">How this was counted</div>
        <div class="fmeth">__METHOD__</div>
        <p class="fnote">Everything on this page is computed from the token counts already present in <code class="mono">~/.claude/projects</code>. Generated by claude-usage-report &nbsp;&middot;&nbsp; <a href="https://mountainlabs.ai">MountainLabs.ai</a></p>
      </div>
    </div>
  </footer>

</div>
</body>
</html>"""


def build_html(data, days):
    a = analyse(data)
    order = sorted(data["model_totals"], key=lambda m: -data["model_totals"][m]["cost"])
    mcolor = {m: "var(--mc{})".format(i % N_MODEL_COLORS) for i, m in enumerate(order)}

    tot_cost = sum(data["tt_cost"].values()) or 1.0
    context_tax = (data["tt_cost"].get("cache_read", 0) +
                   data["tt_cost"].get("cache_write", 0)) / tot_cost * 100
    would_be = data["grand_cost"] + data["cache_saved"]
    cache_pct = safe_div(data["cache_saved"], would_be) * 100

    v_title, v_body = verdict(a, data)
    bars, daylabels, pts, mean_y, yticks, notes = build_cadence(a)
    model_rows, insight = build_model_rows(data, order, mcolor)
    heat_rows, heat_scale, hour_ticks, heat_note = build_heat(data)
    drift_rows, drift_legend = build_drift(data, order, mcolor, a["span"][-1])

    plan = detect_plan()
    group_costs = defaultdict(float)
    for p in data["projects"]:
        group_costs[p["group"]] += p["cost"]
    groups_ranked = sorted(group_costs.items(), key=lambda kv: -kv[1])
    issues, healthy = review(data, a, plan, groups_ranked)

    method = "\n".join(
        '<div><span class="mk">&#9656;</span><span>{}</span></div>'.format(esc(t)) for t in [
            "{:,} model responses across {:,} session transcripts, de-duplicated by message ID.".format(
                data["responses"], data["sessions"]),
            "Timestamps converted to local time before day, weekday and hour bucketing.",
            "Projects resolved back to their real folder paths and grouped by workstream.",
            "Window requested: trailing {} days; charted from the first day with activity.".format(days),
            "{:,} web searches, billed at $10 per 1,000: {}.".format(
                data["web_searches"], fmt_cost(data["web_search_cost"])),
            "Billing type and limit percentages read from local Claude Code config. "
            "No email, account ID or machine ID is read or included in this file.",
        ])

    reps = {
        "__LIGHT__": LIGHT_VARS,
        "__DARK__": DARK_VARS,
        "__CHARTH__": str(CHART_H),
        "__RANGE__": "{} &rarr; {}".format(a["span"][0].isoformat(), a["span"][-1].isoformat()),
        "__SPANDAYS__": str(len(a["daily"])),
        "__ACTIVEDAYS__": str(a["active_days"]),
        "__RESPONSES__": "{:,}".format(data["responses"]),
        "__VERDICT_TITLE__": esc(v_title),
        "__VERDICT_BODY__": esc(v_body),
        "__FACTS__": build_facts(a, data, len(order)),
        "__PACE__": fmt_cost0(a["pace"]),
        "__RATE7__": fmt_cost(a["rate7"]),
        "__PACEROWS__": build_pace_rows(a),
        "__KPIS__": build_kpis(a, data, context_tax, cache_pct),
        "__YTICKS__": yticks,
        "__BARS__": bars,
        "__DAYLABELS__": daylabels,
        "__MEANY__": mean_y,
        "__TRENDPTS__": pts,
        "__CADENCE_NOTES__": notes,
        "__COMPBARS__": build_comp_bars(data),
        "__TOKEN_LEGEND__": build_token_legend(),
        "__ANATOMY__": build_anatomy(data, context_tax, cache_pct, would_be),
        "__MODELROWS__": model_rows,
        "__MODEL_INSIGHT__": esc(insight),
        "__GROUPS__": build_groups(data, a, mcolor),
        "__HEATSCALE__": heat_scale,
        "__HEAT__": heat_rows,
        "__HOURTICKS__": hour_ticks,
        "__HEATNOTE__": esc(heat_note),
        "__DRIFT__": drift_rows,
        "__DRIFT_LEGEND__": drift_legend,
        "__RATES__": build_rates(order),
        "__METHOD__": method,
        "__PLAN__": build_plan_banner(plan, data),
        "__FINDINGS__": build_findings(issues, healthy),
        "__PRIMER__": build_primer(),
    }
    out = TEMPLATE
    for k, v in reps.items():
        out = out.replace(k, v)
    if plan["kind"] == "subscription":
        # On a subscription the dollars are not a bill; name them for what they are.
        out = out.replace("Estimated spend", "API-equivalent spend")
    return out


def main():
    ap = argparse.ArgumentParser(description="Generate a local Claude Code token & cost dashboard.")
    ap.add_argument("--days", type=int, default=30, help="trailing window in days (default 30)")
    ap.add_argument("--claude-dir", default=os.path.join(str(Path.home()), ".claude", "projects"),
                    help="path to Claude Code's projects log directory")
    ap.add_argument("--out", default="claude-usage-report.html", help="output HTML path")
    ap.add_argument("--no-open", action="store_true", help="don't open the report in a browser")
    args = ap.parse_args()

    claude_dir = os.path.expanduser(args.claude_dir)
    if not os.path.isdir(claude_dir):
        sys.exit("No Claude Code logs found at {}\n"
                 "If Claude Code stores data elsewhere, pass --claude-dir.".format(claude_dir))

    print("Scanning {} (last {} days)...".format(claude_dir, args.days))
    data = collect(claude_dir, args.days)
    if data is None or not data["projects"]:
        sys.exit("No usage found in the last {} days.".format(args.days))

    out_path = os.path.abspath(os.path.expanduser(args.out))
    html = build_html(data, args.days)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)

    print("  {:,} model responses · {} tokens · est. {}".format(
        data["responses"], fmt_tokens(data["grand_tokens"]), fmt_cost(data["grand_cost"])))
    print("Report written to {}".format(out_path))
    if not args.no_open:
        webbrowser.open("file://" + out_path)


if __name__ == "__main__":
    main()
