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
import posixpath
import re
import sys
import webbrowser
from collections import Counter, defaultdict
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
FAST_MULT = 2.0     # fast mode costs this many times the normal price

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
TOKEN_LABELS = {"output": "written by Claude", "input": "new input",
                "cache_write": "saved to the cache", "cache_read": "re-read from the cache"}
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
    if speed == "fast":
        # Every published fast price is twice the normal one. A model whose fast
        # price is no longer published (Opus 4.8 had fast mode until
        # 2026-11-30) is priced the same way.
        f_in, f_out = FAST_RATES.get(m, (inp * FAST_MULT, out * FAST_MULT))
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


def parse_reset(value):
    """A limit's reset time as an aware UTC datetime, from ISO text or epoch s/ms."""
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000.0 if value > 1e11 else value, timezone.utc)
        if isinstance(value, str) and value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def settings_for(claude_dir=None):
    """(settings file or None, whether the logs are this computer's own).

    Claude Code keeps its settings in $CLAUDE_CONFIG_DIR/.claude.json when that is
    set, and in ~/.claude.json otherwise. Logs from either of those folders use
    that file. Logs from anywhere else (a copy, another account) use only the
    file that came with them, never this computer's.
    """
    home = str(Path.home())
    own = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        e = os.path.expanduser(env)
        own.append((e, os.path.join(e, ".claude.json")))
    own.append((os.path.join(home, ".claude"), os.path.join(home, ".claude.json")))
    if not claude_dir:
        return own[0][1], True
    cd = os.path.realpath(claude_dir)
    for folder, settings in own:
        projects = os.path.realpath(os.path.join(folder, "projects"))
        # The config folder, its projects folder, or one project inside it.
        if cd in (os.path.realpath(folder), projects) or cd.startswith(projects + os.sep):
            return settings, True
    conf = os.path.dirname(cd) if os.path.basename(cd) == "projects" else cd
    # A copied home folder keeps its settings beside .claude, as ~/.claude.json
    # sits beside ~/.claude. A CLAUDE_CONFIG_DIR-style folder keeps them inside.
    # A copied CLAUDE_CONFIG_DIR keeps them inside, whatever it is called.
    inside = os.path.join(conf, ".claude.json")
    places = ([os.path.join(os.path.dirname(conf), ".claude.json"), inside]
              if os.path.basename(conf) == ".claude" else [inside])
    # ~/.claude.json belongs to this computer's account, never to a copy.
    places = [p for p in places if os.path.dirname(p) != os.path.realpath(home)]
    if not places:
        return None, False
    return next((p for p in places if os.path.isfile(p)), places[0]), False


def detect_plan(claude_dir=None):
    """Best-effort ('kind', 'label', utilization dict) for the account the logs came from."""
    plan = {"kind": "unknown", "label": "Billing unknown", "limits": [],
            "limits_age_h": None, "extra_usage": None}
    settings, local = settings_for(claude_dir)
    # This shell's API key says nothing about logs copied from somewhere else.
    api_key = os.environ.get("ANTHROPIC_API_KEY") if local else None
    try:
        if settings is None:
            raise OSError("no settings file")
        with open(settings, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        if api_key:
            plan.update(kind="api", label="API key")
        return plan

    # The file is Claude Code's, not ours: any field can be missing or another type.
    def as_dict(v):
        return v if isinstance(v, dict) else {}
    cfg = as_dict(cfg)
    billing = as_dict(cfg.get("oauthAccount")).get("billingType")
    billing = billing.lower() if isinstance(billing, str) else ""
    if billing in PLAN_LABELS:
        plan["kind"], plan["label"] = PLAN_LABELS[billing]
    elif "subscription" in billing:
        plan["kind"], plan["label"] = "subscription", "Claude subscription"
    elif billing:
        plan["kind"], plan["label"] = "other", billing.replace("_", " ").title()
    elif api_key:
        plan.update(kind="api", label="API key")
    # A key set beside a subscription means some work may be billed per token.
    plan["api_key_set"] = plan["kind"] != "api" and bool(api_key)

    cached = as_dict(cfg.get("cachedUsageUtilization"))
    util = as_dict(cached.get("utilization"))
    fetched = cached.get("fetchedAtMs")
    if isinstance(fetched, (int, float)):
        plan["limits_age_h"] = max(0.0, (datetime.now(timezone.utc).timestamp()
                                         - fetched / 1000.0) / 3600.0)
    # Only the windows Claude Code actually populates; the rest are nulls.
    now = datetime.now(timezone.utc)
    for key, label, hours in (("five_hour", "5-hour limit", 5), ("seven_day", "7-day limit", 168),
                              ("seven_day_opus", "7-day Opus limit", 168),
                              ("seven_day_sonnet", "7-day Sonnet limit", 168)):
        row = util.get(key)
        if not isinstance(row, dict):
            continue
        # A figure from before its window reset says nothing about today.
        if plan["limits_age_h"] is not None and plan["limits_age_h"] >= hours:
            continue
        reset = parse_reset(row.get("resets_at"))
        if reset is not None and reset <= now:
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


DRIVE_RE = re.compile(r"^([A-Za-z])--(.*)$")


def resolve_project_path(encoded):
    """Best-effort (real path, unresolved tail) for a project dir name."""
    drive = DRIVE_RE.match(encoded) if os.name == "nt" else None
    if drive:
        # C:\Users\me\app is stored as C--Users-me-app
        root, rest = drive.group(1).upper() + ":" + os.sep, drive.group(2)
    else:
        root, rest = os.sep, (encoded[1:] if encoded.startswith("-") else encoded)
    path, left = _walk(root, rest)
    if path == root:
        return None, encoded
    return path, UUID_RE.sub("", left)


TMP_ROOTS = ("/private/tmp", "/tmp", "/private/var/folders", "/var/folders")


def _under(path, base):
    """True when path is base itself or sits inside it (works for base "/")."""
    return path == base or path.startswith(os.path.join(base, ""))


def _is_scratch(path):
    return any(_under(path, r) for r in TMP_ROOTS)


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
    """Deepest folder that still leaves >=2 projects sorted beneath it.

    Works on shown paths ("/" separators, home as "~").
    """
    real = [p for p in paths if p]
    if not real:
        return None
    try:
        base = posixpath.commonpath(real)
    except ValueError:
        return None
    while True:
        if base in real:
            return base         # going deeper would push this project out of the tree
        nxt = set()
        deeper = 0
        for p in real:
            if p == base or not _p_under(p, base):
                continue
            deeper += 1
            nxt.add(posixpath.relpath(p, base).split("/")[0])
        if len(nxt) == 1 and deeper >= 2:
            base = posixpath.join(base, nxt.pop())
            continue
        return base


def _homes():
    """This computer's home folder, as written and as stored on disk (a link can differ)."""
    home = str(Path.home())
    real = os.path.realpath(home)
    return [home] if real == home else [home, real]


# Any user's home folder, on any system: /Users/<name>, /home/<name>,
# C:/Users/<name> and the like. The name is the user name, so it is never shown.
HOME_ROOT_RE = re.compile(
    r"^(?:(?:/mnt/[A-Za-z]|/Volumes/[^/]+)?/(?:Users|home|usr/home|var/home|export/home)/[^/]+"
    r"|/root"
    r"|[A-Za-z]:/(?:Users|Documents and Settings)/[^/]+)(?=/|$)", re.IGNORECASE)


def _p_under(path, base):
    """True when a shown path is base itself or sits inside it."""
    return path == base or path.startswith(base.rstrip("/") + "/")


def shown_path(path):
    """A real path as the page shows it: "/" separators, and any home folder as "~".

    This runs before anything else reads the path, so no later step can put a
    user name on the page.
    """
    p = path.replace("\\", "/")
    for h in _homes():
        h = h.replace("\\", "/").rstrip("/")
        if h and _p_under(p, h):
            return "~" + p[len(h):]
    m = HOME_ROOT_RE.match(p)
    return "~" + p[m.end():] if m else p


def project_path(encoded, cwds):
    """A project's real folder, or None.

    Each log line records the folder Claude Code ran in. Claude Code names the
    log folder by coding that path, and the coding only goes one way, so the
    logged folder whose coded name matches is the project's exact path. Very old
    logs without it fall back to finding a folder that still exists.
    """
    for cwd, _ in cwds.most_common():
        coded = _encode(cwd)
        # Over 200 characters, Claude Code keeps the first 200 and adds "-<hash>".
        if coded == encoded or (len(coded) > 200 and encoded.startswith(coded[:200] + "-")):
            return cwd
    path, left = resolve_project_path(encoded)
    return path if path and not left else None


def _name_under(shown, base):
    """(group, child) for a shown path inside base."""
    if shown == base:
        name = posixpath.basename(base) or base
        return ("{} (unscoped)".format(name), name)
    segs = _tidy_segments([x for x in posixpath.relpath(shown, base).split("/")
                           if x and x != "."])
    if not segs:
        name = posixpath.basename(base) or base
        return ("{} (unscoped)".format(name), name)
    head, tail = segs[0], segs[1:]
    return (head, " › ".join(tail) if tail else head)


def name_projects(real):
    """{project: (group, child)} from {project: real folder or None}.

    Projects in home folders are grouped from their own shared folder, and the
    rest from theirs, so one project elsewhere doesn't fold all of home into one
    group. A project whose folder can't be found gets a plain number: its log
    folder's coded name can't be split safely, so none of it is shown.
    """
    out, shown = {}, {}
    for i, proj in enumerate(sorted(p for p, path in real.items() if not path), 1):
        out[proj] = ("Folders not found", "Folder {}".format(i))
    for proj, path in real.items():
        if not path:
            continue
        s = shown_path(path)
        if _is_scratch(path):
            # The tail below a temp session dir is the only part worth naming.
            out[proj] = ("Sandbox worktrees", posixpath.basename(s.rstrip("/")) or s)
            continue
        shown[proj] = s
    in_home = [s for s in shown.values() if _p_under(s, "~")]
    others = [s for s in shown.values() if not _p_under(s, "~")]
    home_base = (choose_base(in_home) if len(in_home) > 1 else None) or "~"
    other_base = choose_base(others) if len(others) > 1 else None
    bases = {}
    for proj, s in shown.items():
        if _p_under(s, "~"):
            bases[proj] = home_base
        else:
            bases[proj] = other_base or ("/" if s.startswith("/") else s.split("/")[0])
        out[proj] = _name_under(s, bases[proj])
    # The same name in two places, or a folder named like a catch-all group, is
    # two groups: add where each one is. (Home shows as "~", so no user name.)
    where = defaultdict(set)
    for proj, (group, _) in out.items():
        where[group].add(bases.get(proj))
    for proj, base in bases.items():
        group, child = out[proj]
        if len(where[group]) > 1:
            out[proj] = ("{} ({})".format(group, base), child)
    return out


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


def reply_price(msg, usage):
    """(model, priced tokens, cost parts, cost, web searches, search fee, speed, geo)
    for one reply, or None when it isn't a real, priced reply."""
    model = msg.get("model") or "unknown"
    if model.startswith("<"):  # skip synthetic placeholder entries
        return None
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
        return None
    speed, geo = usage.get("speed"), usage.get("inference_geo")
    parts = request_cost_parts(model, priced, speed, geo)
    cost = sum(parts.values())
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    searches = searches if isinstance(searches, int) and searches > 0 else 0
    fee = searches * WEB_SEARCH_PER_1K / 1000
    return model, priced, parts, cost + fee, searches, fee, speed, geo


def reply_lane(f, obj, run=0):
    """The conversation a reply belongs to, within its log file: the main
    conversation, or one subagent in it. Depth is counted by position in the file,
    copies of earlier replies included, so a resumed session's log gives the same
    depths whichever file is read first.

    Older logs have no agentId: there, each unbroken run of subagent lines in the
    file is taken as one subagent.
    """
    if not obj.get("isSidechain"):
        return (f, None)
    agent = obj.get("agentId")
    return (f, agent if isinstance(agent, str) and agent else "run{}".format(run))


def local_midnight(day):
    """The start of `day` in local time, as a UTC time."""
    return datetime.combine(day, datetime.min.time()).astimezone().astimezone(timezone.utc)


def load(claude_dir, days):
    """The period's data, or today so far when only today has use."""
    data = collect(claude_dir, days)
    if data is None or not data["projects"]:
        data = collect(claude_dir, days, include_today=True)
    return data


def collect(claude_dir, days, include_today=False):
    # The period is whole finished days, ending with yesterday: today isn't over,
    # so its use would look like a drop in every daily figure. Today's replies
    # still count in the 5-hour and 7-day limit figures, which are about now.
    # include_today is for when only today has use (the first day, say).
    today = datetime.now().astimezone().date()
    last_day = today if include_today else today - timedelta(days=1)
    # Windows can't work with local times before 1970.
    since = max(last_day - timedelta(days=max(1, days) - 1), date(1970, 1, 2))
    cutoff = local_midnight(since)
    end = None if include_today else local_midnight(today)
    limit_from = min(cutoff, datetime.now(timezone.utc) - timedelta(days=7))
    if os.path.isdir(os.path.join(claude_dir, "projects")):
        # Pointed at ~/.claude (or a copy): only projects/ holds the session logs.
        claude_dir = os.path.join(claude_dir, "projects")
    files = glob.glob(os.path.join(claude_dir, "**", "*.jsonl"), recursive=True)
    # Pointed at one project's folder: its session logs sit right in it.
    one_project = (bool(glob.glob(os.path.join(claude_dir, "*.jsonl")))
                   and not glob.glob(os.path.join(claude_dir, "*", "*.jsonl")))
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
    cache_plain = 0.0   # what the cached tokens would have cost as plain input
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
    earlier_turns = defaultdict(int)                # reply_lane -> replies before the window
    lane_turns = defaultdict(int)                   # reply_lane -> replies in the window
    session_cost = defaultdict(float)
    events = []                                     # (utc datetime, cost) per reply
    proj_cwds = defaultdict(Counter)                # project -> folders its logs ran in
    limit_seen = set()                              # replies already in `events`

    for f in files:
        # <project>/<session>.jsonl, or <project>/<session>/subagents/<agent>.jsonl
        parts = os.path.relpath(f, claude_dir).split(os.sep)
        # --claude-dir may point above the projects folder (~/.claude, or a backup of it).
        if one_project:
            parts = [os.path.basename(os.path.normpath(claude_dir))] + parts
        elif "projects" in parts[:-2]:
            parts = parts[parts.index("projects") + 1:]
        proj = parts[0] if len(parts) > 1 else os.path.basename(claude_dir)
        # Subagent logs sit in <project>/<session>/subagents/: they belong to that session.
        top = parts[1] if len(parts) > 1 else parts[0]
        file_sid = top[:-len(".jsonl")] if top.endswith(".jsonl") else top
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        run = [0, False]    # subagent runs in this file, and whether the last line was one
        file_seen = set()   # replies already counted toward depth in this file
        with fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(obj, dict):
                    continue
                if isinstance(obj.get("cwd"), str):
                    proj_cwds[proj][obj["cwd"]] += 1
                side = bool(obj.get("isSidechain"))
                if side and not run[1]:
                    run[0] += 1     # a new subagent run starts here
                run[1] = side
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
                if dt < cutoff or (end and dt >= end):
                    # Not in the period. It still sets how deep later replies sit
                    # in their session, and it can be in the limit figures.
                    mid = msg.get("id")
                    key = (mid, usage.get("output_tokens"))
                    if str(msg.get("model") or "").startswith("<"):
                        continue
                    # One reply can span several lines (thinking, text, tools)
                    # with one id: it is one turn.
                    if not (mid and key in file_seen):
                        file_seen.add(key)
                        earlier_turns[reply_lane(f, obj, run[0])] += 1
                    # Only the limit periods use replies from before the period. Their
                    # own set keeps a reply whose later lines fall inside the period
                    # from being taken for a copy there.
                    if dt >= limit_from and not (mid and key in limit_seen):
                        # The 5-hour and 7-day periods reach back past a short --days.
                        r = reply_price(msg, usage)
                        if r is not None:
                            events.append((dt, r[3]))
                            if mid:
                                limit_seen.add(key)
                    continue
                mid = msg.get("id")
                key = (mid, usage.get("output_tokens"))
                if mid and key in seen:
                    # A copy (a resumed session's log): not counted again, but it
                    # still sets how deep later replies in this file sit.
                    if not str(msg.get("model") or "").startswith("<") and key not in file_seen:
                        file_seen.add(key)
                        lane_turns[reply_lane(f, obj, run[0])] += 1
                    continue
                if mid:
                    seen.add(key)
                    file_seen.add(key)
                r = reply_price(msg, usage)
                if r is None:
                    continue
                model, priced, parts, cost, searches, fee, speed, geo = r
                w5m, w1h = priced["cache_write_5m"], priced["cache_write_1h"]
                if searches:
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
                # Net effect of caching on this reply: reads cost less than fresh
                # input, writes cost more (1.25x or 2x). Without the cache, both
                # would have been plain input.
                p_in, p_w5, p_w1, p_rd, _ = request_prices(model, priced, speed, geo)
                cache_saved += (priced["cache_read"] * (p_in - p_rd)
                                - w5m * (p_w5 - p_in) - w1h * (p_w1 - p_in)) / 1e6
                cache_plain += (priced["cache_read"] + w5m + w1h) * p_in / 1e6

                local = dt.astimezone()
                d = local.date()
                day_cost[d] += cost
                proj_day[proj][d] += cost
                heat[((d.weekday() + 1) % 7, local.hour)] += cost
                week_model[week_start(d)][model] += cost
                sid = obj.get("sessionId")
                sid = sid if isinstance(sid, str) and sid else file_sid
                proj_sessions[proj].add(sid)
                responses += 1

                model_turns[model] += 1
                speeds[usage.get("speed") or "standard"] += 1
                if isinstance(obj.get("effort"), str) and obj["effort"]:
                    efforts[obj["effort"]] += 1
                lane_cost["subagent" if obj.get("isSidechain") else "main"] += cost
                session_turns[(proj, sid)] += 1
                session_cost[(proj, sid)] += cost
                if not (mid and key in limit_seen):
                    events.append((dt, cost))
                if mid:
                    limit_seen.add(key)
                # Context = everything re-read or written this turn, minus output.
                ctx = toks["cache_read"] + toks["cache_write"] + toks["input"]
                # Depth within its own conversation: older logs keep subagent
                # replies in the main session's file.
                lane = reply_lane(f, obj, run[0])
                lane_turns[lane] += 1
                n = earlier_turns[lane] + lane_turns[lane]
                for band in TURN_BANDS:
                    if band[0] <= n <= band[1]:
                        b = turn_bands[band]
                        b["ctx"] += ctx
                        b["n"] += 1
                        b["cost"] += cost
                        break

    if not proj_model:
        return None

    # ---- find each project's real folder, then fold them into a folder tree ----
    names = name_projects({p: project_path(p, proj_cwds[p]) for p in proj_model})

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
        grp, child = names[proj]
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
        "cache_plain": cache_plain,
        "web_searches": web_searches,
        "windows": limit_windows(events),
        "days": days,
        "since": since,
        "last_day": last_day,
        "include_today": include_today,
        "claude_dir": claude_dir,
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
    # End on the period's last day, not the last busy day: quiet days at the end
    # are part of the trailing rate, the pace and the idle count.
    first = active[0]
    last = max(active[-1], data.get("last_day") or active[-1])
    span = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    daily = [data["by_day"].get(d, 0.0) for d in span]

    n = len(daily)
    full = daily        # every day in the period is a finished day (see collect)
    nf = len(full)
    max_day = max(full)
    peak_i = full.index(max_day)
    mean = sum(full) / nf

    # trailing 7-day mean, one value per day in the span
    trail = []
    for i in range(n):
        window = daily[max(0, i - 6):i + 1]
        trail.append(sum(window) / len(window))

    half = nf // 2
    first_half, last_half = sum(full[:half]), sum(full[half:])
    # Compare cost per day: with an odd day count the back half is one day longer.
    ratio = safe_div(safe_div(last_half, nf - half), safe_div(first_half, half), 0.0)
    rate7 = sum(full[-7:]) / len(full[-7:])
    used = sum(1 for v in full if v > 0)

    return {
        "span": span,
        "daily": daily,
        "max_day": max_day,
        "chart_max": max(daily),
        "peak_date": span[peak_i],
        "peak_i": peak_i,
        "mean": mean,
        "trail": trail,
        "rate7": rate7,
        "pace": rate7 * 30,
        "idle": sum(1 for v in full if v == 0),
        "full_days": nf,
        # Cost per day in the second half of the period.
        "late_rate": safe_div(last_half, nf - half),
        "late_days": nf - half,
        "used_mean": safe_div(sum(full), used),
        "active_days": len(active),
        "first_half": first_half,
        "last_half": last_half,
        "half": half,
        "ratio": ratio,
    }


def verdict(a, data):
    n = a["full_days"]
    ratio, first_half, last_half = a["ratio"], a["first_half"], a["last_half"]
    early, late = a["half"], n - a["half"]

    if n < 2:
        return ("Only One Day Has Use in This Period",
                "That day was {} and cost {}. To see a trend, look further back with "
                "--days 90, or run the report again in a few days.".format(
                    fmt_day(a["peak_date"]), fmt_cost(a["max_day"])))
    if first_half <= 0:
        title = "All of This Period's Cost Came in the Second Half"
    elif ratio >= 2:
        title = "Your Daily Cost More Than Doubled in the Second Half"
    elif ratio >= 1.25:
        title = "Your Daily Cost Is Going Up: the Second Half Cost {} the First".format(
            fmt_mult(ratio))
    elif ratio <= 0.6:
        title = "Your Daily Cost Is Going Down: the Second Half Cost {} the First".format(
            fmt_mult(ratio))
    elif ratio <= 0.8:
        title = "Your Daily Cost Eased Off in the Second Half"
    else:
        title = "Your Daily Cost Stayed About the Same"

    third = max(2, n // 3)
    where = ("near the end" if a["peak_i"] >= n - third else
             "near the start" if a["peak_i"] < third else "in the middle")
    tail = ""
    if first_half > 0 and ratio >= 1.25 and a["peak_i"] >= a["half"]:
        # Is the rise every day, or one busy day? Take the busiest day out and look
        # again. (A busiest day in the first half only makes the rise bigger.)
        e_cost, e_n = first_half, early
        l_cost, l_n = last_half - a["max_day"], late - 1
        ratio_x = safe_div(safe_div(l_cost, l_n), safe_div(e_cost, e_n), 0.0)
        tail = (" Even without that day, the second half cost {} as much per day, so "
                "this is a real trend.".format(fmt_mult(ratio_x)) if ratio_x >= 1.25 else
                " Without that day, most of the rise goes away, so it was one busy day, "
                "not a trend.")
    body = ("The first {} days cost {}. The last {} cost {}{}. Your busiest day was {}, "
            "at {}, {}.{}").format(
        early, fmt_cost(first_half), late, fmt_cost(last_half),
        ", or {} as much per day".format(fmt_mult(ratio)) if first_half > 0 else "",
        fmt_day(a["peak_date"]), fmt_cost(a["max_day"]), where, tail)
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
    ctx_note = ("about as much to read" if b["avg_ctx"] < t["avg_ctx"] * 1.15
                else "even more to read")
    cheaper = min(peers, key=lambda m: ms[m]["per_turn"])
    tail = ""
    if cheaper != best:
        tail = (" {} costs even less, at {} a reply, if the work is simple."
                .format(display_name(cheaper), "${:,.3f}".format(ms[cheaper]["per_turn"])))
    return Finding(
        "model-tier", "high",
        "{} Is Your Most Expensive Habit".format(display_name(top)),
        "{} of your replies but {} of the cost: {} a reply, against {} a reply on {}, "
        "which had {} ({} vs {} tokens)".format(
            fmt_pct(t["turns"] / data["responses"] * 100),
            fmt_pct(t["cost"] / data["grand_cost"] * 100),
            "${:,.3f}".format(t["per_turn"]), "${:,.3f}".format(b["per_turn"]),
            display_name(best), ctx_note,
            fmt_tokens(t["avg_ctx"]), fmt_tokens(b["avg_ctx"])),
        "Both models were reading about the same amount, so most of the difference is "
        "the price, not harder work. A pricier model is only worth it when the task "
        "really needs it.",
        "Type /model to switch to {} for everyday work, and keep {} for hard or long "
        "tasks. Moving half of those replies would save about {}, around {} of the "
        "total.{}".format(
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
        "Long Sessions Cost More per Reply",
        "Claude reads about {} tokens for each reply early in a session and about {} "
        "deep into one, so later replies cost {} as much for the same kind of "
        "work".format(fmt_tokens(early), fmt_tokens(late), fmt_mult(late / early)),
        "Every time Claude replies, it re-reads the whole conversation so far. Each "
        "re-read is cheap, but it happens on every reply, so a long session quietly "
        "makes every new question cost more.",
        "Type /clear when you move on to an unrelated task, instead of carrying on in "
        "one long session, and /compact at natural break points. Handing search-heavy "
        "work to subagents (helpers Claude starts for a side task) helps too: they "
        "work separately and send back only a summary. Replies after the 25th in a "
        "session make up {} of your total.".format(
            fmt_pct(deep / data["grand_cost"] * 100)),
        impact=min(0.35, deep / data["grand_cost"] * 0.3))


CATCH_ALL_GROUPS = ("Folders not found", "Sandbox worktrees")


def check_concentration(data, a, plan, groups):
    """One workstream dominating is the highest-leverage place to change habits."""
    # "Folders not found", "Sandbox worktrees" and "<x> (unscoped)" gather
    # unrelated projects: they aren't one place to change habits.
    groups = [g for g in groups if g[0] not in CATCH_ALL_GROUPS
              and not g[0].endswith(" (unscoped)")]
    if not groups:
        return None
    name, cost = groups[0]
    share = cost / data["grand_cost"]
    if share < 0.25 or len(groups) < 3:
        return None
    runner = groups[1]
    return Finding(
        "concentration", "medium",
        "One Project Is Most of Your Use",
        "{} is {} of the total ({}), {} as much as {}, the next biggest, out of {} "
        "projects".format(
            name, fmt_pct(share * 100), fmt_cost(cost),
            fmt_mult(safe_div(cost, runner[1], 1.0)), runner[0], len(groups)),
        "It's easier to change habits in one place than everywhere at once. When one "
        "project is most of your use, changing how you work there moves the whole total.",
        "Try any change, like a different model or shorter sessions, in {} "
        "first.".format(name),
        impact=share * 0.15)


def cache_share(data):
    """Percent that caching took off the price of the cached tokens."""
    return safe_div(data["cache_saved"], data.get("cache_plain", 0.0)) * 100


def check_cache(data, a, plan):
    """Judge caching by the money it saved, not by a fixed read-to-write ratio."""
    cw = data["tt_tokens"].get("cache_write", 0)
    cr = data["tt_tokens"].get("cache_read", 0)
    plain = data.get("cache_plain", 0.0)
    if not cw or plain <= 0:
        return None
    ratio = cr / cw
    # Share of the price of the cached tokens that caching took off.
    pct = cache_share(data)
    if pct >= 50:
        return Finding(
            "cache", "good", "Caching Is Working Well",
            "Claude re-read {:.0f} tokens from the cache for every 1 it saved there, "
            "which took {} off the price of those tokens".format(ratio, fmt_pct(pct)),
            "Claude saves the parts of a conversation it will need again (that's the "
            "cache) and re-reads them later for a small part of the normal price: "
            "between a tenth and a fortieth, depending on the model. Lots of re-reading "
            "for each save means your sessions run long enough for that to pay off.",
            "Nothing to change here.")
    if pct >= 20:
        return None
    return Finding(
        "cache", "medium", "Caching Isn't Paying Off Yet",
        "Claude re-reads only {:.1f} tokens from the cache for every 1 it saves there, "
        "so caching took just {} off the price of those tokens".format(
            ratio, fmt_pct(max(0.0, pct))),
        "Saving to the cache costs a little more than normal input. You get that back "
        "when later replies re-read it cheaply. Lots of very short sessions pay the "
        "extra but don't last long enough to get it back.",
        "Ask follow-up questions in the same session instead of starting a new one, "
        "and pick up an earlier session for related work rather than opening a fresh one.",
        impact=0.1)


def check_fast_mode(data, a, plan):
    fast = data["speeds"].get("fast", 0)
    total = sum(data["speeds"].values())
    if not fast or not total:
        return None
    return Finding(
        "fast-mode", ("high" if fast / total >= 0.05 else
                      "medium" if fast / total >= 0.01 else "low"),
        "Fast Mode Is On for Some Replies",
        "{} of your replies used fast mode".format(fmt_pct(fast / total * 100)),
        "Fast mode answers quicker but costs about twice the normal price, so the "
        "same work uses up your budget about twice as fast.",
        "Type /fast to turn it on or off. It's worth it when you're waiting on an "
        "answer, and a waste for background or long-running work.",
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
        "subagents", "low", "Most of Your Use Is Subagents",
        "{} of the total came from subagents (helpers Claude starts for side tasks), "
        "not from your own conversation".format(fmt_pct(share * 100)),
        "Subagents work separately and send back only a summary, which keeps your main "
        "conversation small. That usually helps. But each one also reads what it's "
        "working on, so starting one for a tiny job costs more than doing it directly.",
        "Keep using them for work that can run side by side, or for heavy searching. "
        "Skip them when the job is just reading a couple of files.")


def check_effort(data, a, plan):
    eff = data["efforts"]
    total = sum(eff.values())
    if total < 50:
        return None
    heavy = eff.get("xhigh", 0) + eff.get("max", 0)
    if heavy / total < 0.2:
        return None
    return Finding(
        "effort", "medium", "You're Using High Effort Most of the Time",
        "{} of your replies used xhigh or max effort".format(fmt_pct(heavy / total * 100)),
        "Effort sets how much Claude thinks before it answers. More thinking really "
        "helps on hard problems, but on everyday work it uses extra tokens for an "
        "answer you'd have got anyway.",
        "Set a lower effort as your default and raise it for hard tasks. Most people "
        "find everyday work comes out just as well.",
        impact=0.08)


def check_burstiness(data, a, plan):
    if a["mean"] <= 0 or a["max_day"] / a["mean"] < 3:
        return None
    return Finding(
        "burst", "low", "Your Use Comes in Bursts",
        "Your busiest day cost {}, {} an average day, and you didn't use Claude Code "
        "on {} of {} days".format(
            fmt_cost(a["max_day"]), fmt_mult(a["max_day"] / a["mean"]),
            a["idle"], a["full_days"]),
        "Limits refill over a rolling period, so one heavy day can hit a limit even "
        "when your average is fine. Spreading the work out makes the same total fit "
        "more easily.",
        "If you hit a limit in the middle of a task, it's usually one busy day that "
        "caused it, not the month as a whole.")


def check_context_tax(data, a, plan):
    tt = data["tt_cost"]
    # The same whole total as the card, web search fees included.
    total = data.get("grand_cost") or sum(tt.values()) or 1.0
    tax = (tt.get("cache_read", 0) + tt.get("cache_write", 0)) / total
    if tax < 0.5:
        return None
    out_share = tt.get("output", 0) / total
    return Finding(
        "context-tax", "low", "You're Paying for Re-Reading, Not Answers",
        "{} of the total went on Claude re-reading and saving your files and chat; "
        "only {} was Claude writing".format(fmt_pct(tax * 100), fmt_pct(out_share * 100)),
        "That's normal for coding work, because Claude has to see your files to help. "
        "It's worth knowing because the way to save is to keep less in play, not to "
        "ask for shorter answers. Shorter answers save almost nothing. Smaller sessions "
        "save a lot.",
        "Point Claude at the files that matter instead of letting it look around "
        "widely, and type /clear between unrelated tasks.")


def check_limits(data, a, plan):
    """Real limit utilization beats any dollar proxy — surface it when we have it."""
    hot = [l for l in plan["limits"] if l["pct"] >= 75]
    if not hot:
        return None
    worst = max(hot, key=lambda l: l["pct"])
    return Finding(
        "limits", "high", "You're Close to a Usage Limit",
        "Your {} is {:.0f}% used".format(worst["label"], worst["pct"]),
        "This is your real limit, from the last time Claude Code checked. It isn't an "
        "estimate. Limits refill over a rolling period, not once a month.",
        "The quickest relief is switching to a cheaper model for everyday work. That "
        "changes your use straight away, while shorter sessions help more slowly.",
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
         "Estimated cost over {} days".format(len(a["daily"])), "var(--heading)"),
        (fmt_tokens(data["grand_tokens"]),
         "Tokens used across {} model{}".format(n_models, "" if n_models == 1 else "s"),
         "var(--heading)"),
        (fmt_cost(a["max_day"]),
         "Your busiest day ({}), {} an average day".format(
             fmt_day(a["peak_date"]), fmt_mult(safe_div(a["max_day"], a["mean"], 0))),
         "var(--accent)"),
    ]
    return "\n".join(
        '<div class="fact"><div class="fact-v" style="color:{c}">{v}</div>'
        '<div class="fact-l">{l}</div></div>'.format(c=c, v=esc(v), l=esc(l))
        for v, l, c in facts)


def build_pace_rows(a):
    late, rate = a["late_days"], a["late_rate"]
    rows = [
        ("An average day", fmt_cost(a["mean"]), "var(--heading)"),
        ("A day in the last 7", ("\u25b2 " if a["rate7"] > a["mean"] else "\u25bc ")
         + fmt_cost(a["rate7"]),
         "var(--neg)" if a["rate7"] > a["mean"] else "var(--pos)"),
        ("A month like the last {} days".format(late),
         ("\u25b2 " if rate > a["mean"] else "\u25bc ") + fmt_cost0(rate * 30),
         "var(--neg)" if rate > a["mean"] else "var(--pos)"),
        ("Days you didn't use it", "{} of {}".format(a["idle"], a["full_days"]),
         "var(--body)"),
    ]
    return "\n".join(
        '<div class="pace-row"><div class="pace-l">{l}</div>'
        '<div class="pace-v" style="color:{c}">{v}</div></div>'.format(l=esc(l), v=esc(v), c=c)
        for l, v, c in rows)


def build_kpis(a, data, context_tax, cache_pct):
    kpis = [
        ("Estimated cost", fmt_cost(data["grand_cost"]),
         "{} days, about {} a day".format(len(a["daily"]), fmt_cost(a["mean"])),
         "var(--accent)", True),
        ("A month at this rate", fmt_cost0(a["pace"]), "based on your last 7 days",
         "var(--heading)", False),
        ("Saved by caching", fmt_cost0(data["cache_saved"]),
         ("{} off the cached tokens, so caching is doing its job".format(fmt_pct(cache_pct))
          if cache_pct >= 50 else
          "{} off the cached tokens".format(fmt_pct(cache_pct)) if cache_pct >= 20 else
          "only {} off the cached tokens".format(fmt_pct(cache_pct)) if data["cache_saved"] > 0
          else "saving to the cache cost more than re-reading saved"),
         "var(--pos)" if cache_pct >= 20 else
         "var(--accent)" if data["cache_saved"] > 0 else "var(--neg)", False),
        ("Spent on re-reading", fmt_pct(context_tax),
         "of the total went on Claude re-reading your work", "var(--neg)", False),
    ]
    return "\n".join(
        '<div class="card kpi"><div class="kpi-l">{l}</div>'
        '<div class="kpi-v" style="color:{c}">{v}</div>'
        '<div class="kpi-s">{s}</div></div>'.format(
            l=esc(l), v=esc(v), s=esc(s), c=c)
        for l, v, s, c, acc in kpis)


def chart_gap(n):
    """Pixels between day bars: less room per day on longer periods."""
    return 4 if n <= 31 else 1 if n <= 90 else 0


def build_cadence(a):
    daily, span, max_day = a["daily"], a["span"], a["chart_max"]
    n = len(daily)
    # About 15 day labels at most, so they never run into each other.
    step = 1 if n <= 31 else -(-n // 15)
    plot = CHART_H - CHART_LABEL_PAD
    show_cost = n <= 20

    bars, labels = [], []
    for i, (d, c) in enumerate(zip(span, daily)):
        is_peak = i == a["peak_i"] and c > 0
        h = max(3, round(c / max_day * plot)) if c > 0 and max_day else 2
        fill = ("var(--accent)" if is_peak else "var(--mc1)") if c > 0 else "transparent"
        border = "0" if c > 0 else "1px dashed var(--border-strong)"
        cost_lbl = fmt_cost0(c) if (c > 0 and show_cost) else ""
        title = "{} · {}".format(d.isoformat(), fmt_cost(c) if c > 0 else "no use")
        bars.append(
            '<div class="bar" title="{t}"><div class="bar-lbl" style="color:{lc}">{cl}</div>'
            '<div class="bar-col" style="height:{h}px;background:{f};border:{b}"></div></div>'
            .format(t=esc(title), lc="var(--accent)" if is_peak else "var(--body)",
                    cl=esc(cost_lbl), h=h, f=fill, b=border))
        labels.append(
            '<div class="xlab"><div class="xd" style="color:{dc};font-weight:{fw}">{dom}</div>'
            '<div class="xw">{wd}</div></div>'.format(
                dc="var(--heading)" if c > 0 else "var(--subtle)",
                fw="700" if is_peak else "400",
                dom=d.day if i % step == 0 else "",
                wd=WEEKDAYS[(d.weekday() + 1) % 7][0].upper() if step == 1 else ""))

    scale = 100.0 * plot / CHART_H
    pts = " ".join("{:.2f},{:.2f}".format((i + 0.5) / n * 100,
                                          100 - safe_div(v, max_day) * scale)
                   for i, v in enumerate(a["trail"]))
    mean_y = "{:.2f}".format(100 - safe_div(a["mean"], max_day) * scale)
    ticks = "\n".join("<div>{}</div>".format(fmt_cost0(max_day * f))
                      for f in (1, 0.75, 0.5, 0.25, 0))

    before = daily[max(0, a["peak_i"] - 7):a["peak_i"]]
    prior = safe_div(sum(before), len(before))
    notes = [
        "You didn't use Claude Code on {} of the {} days. On the days you did, the "
        "average was {}.".format(
            a["idle"], a["full_days"], fmt_cost(a["used_mean"])),
        ("Your busiest day cost {}. That's {} an average day, and {} the average of "
         "the 7 days before it.".format(
             fmt_cost(a["max_day"]), fmt_mult(safe_div(a["max_day"], a["mean"], 0)),
             fmt_mult(safe_div(a["max_day"], prior, 0)))
         if prior > 0 else
         "Your busiest day cost {}. That's {} an average day, and you hadn't used it in "
         "the days before.".format(
             fmt_cost(a["max_day"]), fmt_mult(safe_div(a["max_day"], a["mean"], 0)))),
        "Your 7-day average went from {} to {} over this period.".format(
            fmt_cost0(a["trail"][min(a["half"], n - 1)]), fmt_cost0(a["rate7"])),
    ]
    notes_html = "\n".join(
        '<div class="note-item"><span class="mk" aria-hidden="true">&#9656;</span><span>{}</span></div>'.format(esc(t))
        for t in notes)
    return "\n".join(bars), "\n".join(labels), pts, mean_y, ticks, notes_html


def context_tax_pct(data):
    """Percent of the whole total (web searches included) spent saving and re-reading."""
    return safe_div(data["tt_cost"].get("cache_read", 0) + data["tt_cost"].get("cache_write", 0),
                    data["grand_cost"]) * 100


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

    fees = data.get("web_search_cost", 0.0)
    # The bar shows the four kinds of tokens. Web search fees aren't tokens, so the
    # total says how much of it they were.
    cost_total = (fmt_cost(tot_cost) if fees <= 0 else
                  "{} ({} on tokens, {} on web searches)".format(
                      fmt_cost(tot_cost + fees), fmt_cost(tot_cost), fmt_cost(fees)))
    rows = [("By number of tokens", fmt_tokens(tot_tok) + " tokens", segs(tt_tokens, tot_tok, fmt_tokens)),
            ("By cost", cost_total, segs(tt_cost, tot_cost, fmt_cost))]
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
    saved = data["cache_saved"]
    cards = [
        (fmt_cost0(saved), "Saved by caching", "var(--pos)" if saved > 0 else "var(--neg)",
         ("Without caching, this would have cost {}. Caching cut {} off.".format(
             fmt_cost0(would_be), fmt_pct(cache_pct)) if saved > 0 else
          "Saving to the cache cost more than re-reading from it saved. Longer "
          "sessions usually fix this.")),
        (fmt_pct(context_tax), "Spent on re-reading", "var(--accent)",
         "The share of the total that went on Claude re-reading and saving your files "
         "and chat, rather than writing anything new."),
        ("${:,.3f}".format(safe_div(data["grand_cost"], resp)), "Per reply", "var(--heading)",
         "Across {:,} replies, each one used about {} tokens, and Claude wrote about {} "
         "of them.".format(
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
               "var(--pos)" if e < eff_max * 0.33 else "var(--heading)")
        rows.append(
            '<tr><th scope="row"><span class="mname"><span class="chip" style="background:{c}">'
            '</span>{n}</span></th>'
            '<td><div class="mshare"><div class="mtrack"><div class="mfill" '
            'style="width:{w:.1f}%;background:{c}"></div></div><span class="mpct">{p}</span></div></td>'
            '<td class="num"><b>{cost}</b></td><td class="num">{out}</td>'
            '<td class="num" style="color:{ec}"><b>{eff}</b></td></tr>'.format(
                c=mcolor[m], n=esc(display_name(m)), w=safe_div(v["cost"], top_cost) * 100,
                p=fmt_pct(safe_div(v["cost"], data["grand_cost"]) * 100),
                cost=fmt_cost(v["cost"]), out=fmt_tokens(v["output"]),
                eff="${:,.2f}".format(e) if v["output"] else "—", ec=col))

    # Insight: most vs least expensive per 1K of finished output, ignoring
    # models too small to be a fair baseline.
    material = [m for m in order if totals[m]["output"] >= 1e6]
    insight = ("Every figure here is a published price applied to the tokens in your "
               "logs. Re-reading from the cache is what keeps them from being much higher.")
    if len(material) >= 2:
        worst = max(material, key=lambda m: effs[m])
        rest = [m for m in material if m != worst]
        best = min(rest, key=lambda m: effs[m])
        if effs[best] > 0:
            insight = (
                "{} cost {} as much as {} for every 1,000 tokens it wrote "
                "(${:,.2f} vs ${:,.2f}). A low price per token doesn't help much when "
                "a model re-reads a lot: the one that re-reads the most costs the most.".format(
                    display_name(worst), fmt_mult(effs[worst] / effs[best]),
                    display_name(best), effs[worst], effs[best]))
    return "\n".join(rows), insight


def spark_buckets(span):
    """The period cut into SPARK_SEGMENTS runs of days, as even as the count allows."""
    n = len(span)
    k = max(1, min(SPARK_SEGMENTS, n))
    return [span[i * n // k:(i + 1) * n // k] for i in range(k)]


def week_change(by_day, span, since):
    """Percent change of the last 7 days on the 7 before them.

    None when the period doesn't cover both weeks or both are empty; infinity
    when only the last week has use.
    """
    last = span[-1]
    if since > last - timedelta(days=13):
        return None
    now = sum(by_day.get(last - timedelta(days=i), 0.0) for i in range(7))
    prev = sum(by_day.get(last - timedelta(days=i), 0.0) for i in range(7, 14))
    if prev <= 0:
        return float("inf") if now > 0 else None
    return (now / prev - 1) * 100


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

    buckets = spark_buckets(span)
    since = data.get("since", span[0])

    out = []
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1]["cost"]):
        by_model = defaultdict(float)
        for p in g["children"]:
            for m, v in p["models"].items():
                by_model[m] += v["cost"]
        dominant = max(by_model, key=lambda m: by_model[m])
        gcolor = mcolor.get(dominant, "var(--accent)")

        # Average per day, so a part one day shorter doesn't look like a drop.
        vals = [sum(g["by_day"].get(d, 0.0) for d in b) / len(b) for b in buckets]
        vmax = max(vals) or 1.0
        spark = "".join(
            '<div class="sp" style="height:{h}px;background:{c};opacity:{o}"></div>'.format(
                h=max(2, round(v / vmax * 26)), c=gcolor if v > 0 else "var(--border-strong)",
                o="{:.2f}".format(0.35 + 0.65 * (v / vmax)) if v > 0 else "0.3")
            for v in vals)

        pct = week_change(g["by_day"], span, since)
        if pct is None or pct == float("inf"):
            delta, dcolor = ("new" if pct else "—"), "var(--subtle)"
        else:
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
                '<div class="kid-n">{chev}<span class="kid-t">{n}</span></div>'
                '<div class="kid-k">{tok} tokens</div><div class="kid-c">{cost}</div></summary>'
                '<div class="kid-body">{lines}{legend}</div></details>'.format(
                    chev=CHEVRON, n=esc(p["child"]), tok=fmt_tokens(p["total_tokens"]),
                    cost=fmt_cost(p["cost"]), lines="".join(lines),
                    legend=build_token_legend("legend sub")))

        meta = "{} folder{} · {} session{}".format(
            len(g["children"]), "" if len(g["children"]) == 1 else "s",
            g["sessions"], "" if g["sessions"] == 1 else "s")
        out.append(
            '<details class="grp"><summary class="grp-hd">'
            '<div class="grp-n">{chev}'
            '<span class="rail" style="background:{gc}"></span>'
            '<div class="grp-tt"><div class="grp-t">{name}</div><div class="grp-m">{meta}</div></div></div>'
            '<div class="spark" title="{sptitle}">{spark}</div>'
            '<div class="grp-d"><div class="grp-dv" style="color:{dc}">{delta}</div>'
            '<div class="grp-dl">vs last week</div></div>'
            '<div class="grp-k">{tok} tokens</div>'
            '<div class="grp-c"><div class="grp-cv">{cost}</div>'
            '<div class="grp-cp">{pct} of total</div></div></summary>'
            '<div class="grp-comp">{comp}</div><div class="grp-body">{kids}</div></details>'.format(
                chev=CHEVRON, gc=gcolor, name=esc(name), meta=esc(meta),
                sptitle=esc("Average cost per day, over the period in {} parts".format(len(buckets))),
                spark=spark, dc=dcolor, delta=esc(delta),
                tok=fmt_tokens(g["tokens"]), cost=fmt_cost(g["cost"]),
                pct=fmt_pct(safe_div(g["cost"], grand) * 100), comp=comp, kids="".join(kids)))
    return "\n".join(out)


def heat_color(level):
    if level <= 0:
        return "var(--surface-3)"
    return "color-mix(in srgb, var(--accent) {:.0f}%, var(--surface-2))".format(14 + level * 9.5)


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
                    WEEKDAYS[wd], hr, fmt_cost(c) if c > 0 else "no use"))))
        rows.append('<div class="heat-row"><div class="heat-wd">{}</div>'
                    '<div class="heat-cells">{}</div></div>'.format(
                        WEEKDAYS[wd].upper(), "".join(cells)))
    scale = "".join('<span class="hs" style="background:{}"></span>'.format(heat_color(l))
                    for l in (0, 3, 5, 7, 9))
    ticks = "".join('<div class="ht">{}</div>'.format(h if h % 3 == 0 else "")
                    for h in range(24))
    busiest = max(heat, key=lambda k: heat[k]) if heat else None
    note = ("Your busiest hour was {} {:02d}:00, at {}.".format(
        WEEKDAYS[busiest[0]], busiest[1], fmt_cost(heat[busiest])) if busiest else "")
    return "\n".join(rows), scale, ticks, note


def week_label(week, since, last_day):
    """A week's dates, cut to the part inside the period."""
    start = max(week, since)
    end = min(week + timedelta(days=6), last_day)
    if start == end:
        return fmt_day(start)
    return ("{} – {}".format(fmt_day(start), end.day) if start.month == end.month
            else "{} – {}".format(fmt_day(start), fmt_day(end)))


def build_drift(data, order, mcolor, last_day):
    weeks = sorted(data["week_model"])[-6:]
    rows = []
    seen = set()
    for w in weeks:
        by_model = data["week_model"][w]
        total = sum(by_model.values())
        if total <= 0:
            continue
        label = week_label(w, data.get("since", w), last_day)
        segs = []
        for m in order:
            c = by_model.get(m, 0.0)
            if c <= 0:
                continue
            seen.add(m)
            share = c / total * 100
            segs.append('<div style="width:{w:.2f}%;background:{c}" title="{t}"></div>'.format(
                w=share, c=mcolor.get(m, "var(--accent)"),
                t=esc("{} · {} of the week · {}".format(
                    display_name(m), fmt_pct(share), fmt_cost(c)))))
        rows.append(
            '<div class="drift"><div class="drift-hd"><span>{l}</span><span>{t}</span></div>'
            '<div class="drift-bar">{s}</div></div>'.format(
                l=esc(label), t=fmt_cost0(total), s="".join(segs)))
    legend = "".join(
        '<span class="li"><span class="sw" style="background:{c}"></span>{n}</span>'.format(
            c=mcolor[m], n=esc(display_name(m))) for m in order if m in seen)
    return "\n".join(rows), legend


SEV = {"high": ("b-neg", "Act on this"), "medium": ("b-warn", "Worth changing"),
       "low": ("b-neutral", "Good to know"), "good": ("b-pos", "Going well")}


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
            '<div class="lim-v">{c}</div><div class="lim-s">up to now</div></div>'
            .format(l=label, c=fmt_cost(v["current"])))
        if v["peak_start"] is not None:
            cells.append(
                '<div class="lim"><div class="lim-l">Busiest {l}</div>'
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
        lede = ("You're on a <b>Claude subscription</b>, so you don't pay per token. "
                "What matters is your plan's usage limits, so we show those first. The "
                "dollar figures on this page <b>aren't a bill</b>. They show what the "
                "same work would cost at API prices, which is a good guide to how fast "
                "you're using your limits.")
    elif plan["kind"] == "api":
        lede = ("You pay through the <b>API</b>, so these figures are close to your real "
                "charges: published prices applied to the tokens in your logs. Your "
                "invoice is the final word, and it may include discounts or special "
                "rates we can't see.")
    else:
        lede = ("We couldn't tell how you pay for Claude, so use the dollar figures to "
                "<b>compare</b> projects and models with each other, not to predict a "
                "bill.")

    if plan.get("api_key_set"):
        lede += (" An API key is also set on this computer (<code class=\"mono\">"
                 "ANTHROPIC_API_KEY</code>). Any work Claude Code did with that key is "
                 "billed per token, so for that work these figures are real charges.")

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
        stamp = ("checked {:.0f} hours ago".format(age) if age and age >= 1
                 else "checked just now" if age is not None else "saved by Claude Code")
        limits = ('<div class="limits"><div class="limits-hd">How Much of Your Limits '
                  'You\'ve Used <span>({})</span></div><div class="limits-row">{}</div></div>'
                  .format(esc(stamp), "".join(cells)))
    if plan["kind"] == "subscription":
        note = ("" if plan["limits"] else
                '<p class="lim-note">Claude Code doesn&rsquo;t save your limit percentages '
                'on this computer, so we worked out the same periods from your logs. '
                'Type <code class="mono">/usage</code> in Claude Code to see your real '
                'percentages.</p>')
        limits += ('<div class="limits"><div class="limits-hd">Your Use in Each Limit Period '
                   '<span>(at API prices)</span></div><div class="limits-row">{}</div>{}</div>'
                   .format(build_window_cells(data), note))
    return ('<div class="card plan"><span class="badge b-brand">{}</span>'
            '<div class="plan-body"><p>{}</p>{}</div></div>'
            .format(esc(plan["label"]), lede, limits))


def build_findings(issues, healthy):
    if not issues and not healthy:
        return ('<p class="desc">There isn&rsquo;t enough use in this period to review. '
                'Try a longer period with <code class="mono">--days 30</code>.</p>')
    out = []
    for i, f in enumerate(issues, 1):
        col, lbl = SEV[f.severity]
        out.append(
            '<details class="find"{open}>'
            '<summary class="find-hd">'
            '<span class="find-n">{n:02d}</span>'
            '<span class="find-t">{title}</span>'
            '<span class="badge {col}">{lbl}</span>{chev}'
            '</summary>'
            '<div class="find-body">'
            '<div class="find-stat">{stat}</div>'
            '<div class="find-why"><span class="k">Why it matters</span>{why}</div>'
            '<div class="find-act"><span class="k">What to do</span>{act}</div>'
            '</div></details>'.format(
                open=" open" if i <= 2 else "", n=i, chev=CHEVRON, title=esc(f.title), col=col,
                lbl=esc(lbl), stat=esc(f.stat), why=esc(f.why), act=esc(f.action)))
    if healthy:
        rows = "".join(
            '<div class="ok"><span class="mk" aria-hidden="true">&#10003;</span>'
            '<span><b>{}</b> &mdash; {}</span></div>'.format(esc(f.title), esc(f.stat))
            for f in healthy)
        out.append('<div class="oks"><div class="oks-hd">Already Going Well</div>'
                   + rows + '</div>')
    return "\n".join(out)


PRIMER = [
    ("What&rsquo;s a token?",
     "A token is a small piece of text, about three quarters of a word. Everything you "
     "send and everything Claude writes is counted in tokens. That count is what you pay "
     "for, or, on a subscription, what counts toward your limits."),
    ("What does &ldquo;re-read from the cache&rdquo; mean?",
     "Claude doesn&rsquo;t remember anything between replies, so your whole conversation "
     "is sent again every time it answers. The parts it has already seen are kept in a "
     "cache (a saved copy) and re-read for a small part of the normal price: between a "
     "tenth and a fortieth, depending on the model. That&rsquo;s cheap for each token, "
     "but it happens on every reply, so it ends up being most of the total."),
    ("Why is Claude&rsquo;s writing such a small share?",
     "You&rsquo;re mostly paying for Claude to <em>read</em>: your files, your chat so "
     "far and the results of its tools. You&rsquo;re paying much less for it to write. "
     "So asking for shorter answers saves almost nothing, while keeping less in play "
     "saves a lot."),
    ("What&rsquo;s a subagent?",
     "A helper Claude starts to do a side task, like searching through your code. It "
     "works separately and sends back only a summary, so your main conversation stays "
     "small."),
    ("What does &ldquo;at API prices&rdquo; mean on a subscription?",
     "It&rsquo;s what the same work would cost if you paid per token through the API. "
     "You don&rsquo;t pay that on a subscription, but it&rsquo;s a good guide to how fast "
     "you&rsquo;re using your limits."),
    ("What actually lowers my use?",
     "Three things, starting with the one that helps most: use a cheaper model when the "
     "task doesn&rsquo;t need a stronger one, keep sessions short and focused, and point "
     "Claude at specific files instead of letting it look around. The review above shows "
     "which of these matters most for you."),
]


def build_primer():
    return "".join(
        '<details class="faq"><summary><span>{q}</span>{chev}</summary>'
        '<p>{a}</p></details>'.format(q=q, a=aa, chev=CHEVRON) for q, aa in PRIMER)


def build_rates(order):
    out = []
    for m in order:
        inp, w5, w1, rd, o = rate_row(m)
        note = "" if known_model(m) else ' <span class="dflt">(default)</span>'
        out.append('<tr><th scope="row">{n}{x}</th><td class="num">${i:g}</td>'
                   '<td class="num">${w5:g}</td><td class="num">${w1:g}</td>'
                   '<td class="num">${rd:g}</td><td class="num">${o:g}</td></tr>'
                   .format(n=esc(display_name(m)), i=inp, w5=w5, w1=w1, rd=rd, o=o, x=note))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Page template — fully static: no JavaScript, so it renders anywhere.
# Theme switching uses CSS :has() on hidden radios.
#
# Layout, type, spacing, radius, shadows and components follow the TypeUI
# "Enterprise" design system (8px grid, 1152px container, 8px radius,
# shadow-xs cards, accordion/table/badge specs). Colours are the MountainLabs
# palette mapped onto the Enterprise token names. Every text pair below was
# measured: normal text >= 4.5:1, control boundaries and chart marks >= 3:1,
# in both themes.
# ---------------------------------------------------------------------------

LIGHT_VARS = """
  --bg:#f2eee4;--surface:#fbf9f4;--surface-2:#f6f2e7;--surface-3:#ece6d7;
  --border:#e2dbc9;--border-strong:#8a8170;
  --heading:#26140a;--body:#5d564a;--subtle:#675f50;
  --brand:#3f5147;--brand-soft:#e4ebe5;--brand-border:#b9c7bd;
  --accent:#866320;--accent-soft:#f3e9cf;--accent-border:#dcc58f;
  --pos:#3f5147;--pos-soft:#e4ebe5;--pos-border:#b9c7bd;
  --neg:#9c423c;--neg-soft:#f7e6e3;--neg-border:#e3b4ae;
  --seg-ink:#ffffff;
  --mc0:#3f5147;--mc1:#495b6c;--mc2:#a4561f;--mc3:#8c6a25;--mc4:#9c423c;--mc5:#716a56;
  --shadow-xs:0 1px 2px 0 rgb(0 0 0 / .05);
  --glint-hi:rgba(255,255,255,.25);--glint-lo:rgba(0,0,0,.12);"""

DARK_VARS = """
  --bg:#26140a;--surface:#301d0e;--surface-2:#3a2513;--surface-3:#47301b;
  --border:#4a3520;--border-strong:#8f7f63;
  --heading:#f4f1ea;--body:#c9bca4;--subtle:#ad9f85;
  --brand:#96c8a5;--brand-soft:#24372b;--brand-border:#3d5a46;
  --accent:#d0aa68;--accent-soft:#3f2e12;--accent-border:#6b5022;
  --pos:#96c8a5;--pos-soft:#24372b;--pos-border:#3d5a46;
  --neg:#ee6c64;--neg-soft:#4a1f1a;--neg-border:#7a3129;
  --seg-ink:#26140a;
  --mc0:#96c8a5;--mc1:#96b4cd;--mc2:#e28a4a;--mc3:#d0aa68;--mc4:#ee6c64;--mc5:#a89e88;
  --shadow-xs:0 1px 2px 0 rgb(0 0 0 / .05);
  --glint-hi:rgba(255,255,255,.12);--glint-lo:rgba(0,0,0,.25);"""

# Disclosure chevron for every <details> trigger (accordion spec: 16px, rotates 180deg open).
CHEVRON = ('<svg class="chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" '
           'focusable="false"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" '
           'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>')

TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="description" content="Your Claude Code use and its cost, by day, model and project, worked out on your own computer from your Claude Code logs. Made by MountainLabs.ai.">
<title>Claude Code Usage Report</title>
<style>
:root{__LIGHT__
  --font:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  --r:8px;--r-full:9999px;
}
@media (prefers-color-scheme:dark){:root{__DARK__
}}
/* Manual override (zero-JS, CSS :has). Auto follows the OS; Light/Dark force it. */
html:has(#t-light:checked){__LIGHT__
}
html:has(#t-dark:checked){__DARK__
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--body);font-family:var(--font);font-size:16px;
  line-height:1.625;-webkit-font-smoothing:antialiased;font-variant-numeric:tabular-nums}
h1,h2,h3{color:var(--heading);font-weight:600;margin:0}
p{margin:0}
a{color:var(--brand);text-decoration:underline;text-underline-offset:2px}
a:hover{text-decoration:none}
a:focus-visible,summary:focus-visible{outline:2px solid var(--brand);outline-offset:2px;border-radius:var(--r)}
b,strong{color:var(--heading);font-weight:600}
code,.mono{font-family:var(--mono);font-size:.875em}
summary{cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}
.chev{flex:none;color:var(--body);transition:transform .15s}
details[open]>summary .chev{transform:rotate(180deg)}
.vh{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);
  white-space:nowrap;border:0}

/* layout: 1152px container, 24px gutters, mobile-first section rhythm */
.wrap{max-width:1152px;margin:0 auto;padding:32px 24px 64px}
section{padding-top:32px}
.sec-head{margin-bottom:48px}
.sec-head h2{max-width:24ch}
.sec-head.wide{max-width:none;display:flex;align-items:flex-end;justify-content:space-between;
  gap:24px;flex-wrap:wrap}
.sec-head.wide>div:first-child{max-width:65ch}
.eyebrow{font-size:12px;font-weight:500;letter-spacing:.4px;text-transform:uppercase;color:var(--subtle)}
h1{font-size:32px;line-height:1.1;margin-top:8px}
h2{font-size:28px;line-height:1.15;margin-top:8px;text-wrap:balance}
h3{font-size:16px;font-weight:500;line-height:1.4}
.lede{margin-top:16px;font-size:16px;line-height:1.7;max-width:65ch}
.desc{margin-top:16px;font-size:16px;line-height:1.7;max-width:65ch;text-wrap:pretty}
.small{font-size:14px;line-height:1.6}

/* cards, per cards.md */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);
  box-shadow:var(--shadow-xs);padding:24px}
.card-hd{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px 16px}
.card-p{margin:8px 0 24px;font-size:14px;line-height:1.6}

/* header */
header.top{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;flex-wrap:wrap;
  padding-bottom:24px;border-bottom:1px solid var(--border)}
.hright{display:flex;flex-direction:column;align-items:flex-start;gap:16px}
.rangebox .r{font-size:16px;font-weight:500;color:var(--heading)}
.rangebox .s{font-size:14px;line-height:1.6;margin-top:4px}

/* theme switch: button group (button-group.md), small size, tertiary variant */
.themebar{display:inline-flex;border-radius:var(--r);box-shadow:var(--shadow-xs)}
.themebar label{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;
  font-size:14px;font-weight:500;line-height:20px;padding:8px 12px;min-height:36px;cursor:pointer;
  color:var(--body);background:var(--surface);border:1px solid var(--border-strong);user-select:none;
  transition:color .15s,background-color .15s}
.themebar label+input+label,.themebar input+label~input+label{margin-left:-1px}
.themebar label:first-of-type{border-radius:var(--r) 0 0 var(--r)}
.themebar label:last-of-type{border-radius:0 var(--r) var(--r) 0}
.themebar label:hover{background:var(--surface-2);color:var(--heading)}
.themebar .vh:checked+label{background:var(--brand-soft);color:var(--heading);font-weight:600;
  position:relative;z-index:1}
.themebar .vh:checked+label::before{content:"\2713";font-weight:600}
.themebar .vh:focus-visible+label{outline:2px solid var(--brand);outline-offset:2px;position:relative;z-index:2}

/* alerts, per alerts.md */
.alert{display:flex;gap:12px;align-items:flex-start;border:1px solid;border-radius:var(--r);
  padding:16px;margin-top:24px;font-size:14px;line-height:1.6}
.alert-warn{background:var(--accent-soft);border-color:var(--accent-border);color:var(--heading)}
.alert .tag{font-size:12px;font-weight:600;letter-spacing:.4px;text-transform:uppercase;
  white-space:nowrap;padding-top:1px;color:var(--heading)}

/* badges, per badges.md (pill) */
.badge{display:inline-flex;align-items:center;gap:4px;white-space:nowrap;flex:none;
  font-size:12px;font-weight:500;line-height:16px;padding:2px 8px;border:1px solid;border-radius:var(--r-full)}
.b-neg{background:var(--neg-soft);border-color:var(--neg-border);color:var(--neg)}
.b-warn{background:var(--accent-soft);border-color:var(--accent-border);color:var(--accent)}
.b-pos{background:var(--pos-soft);border-color:var(--pos-border);color:var(--pos)}
.b-neutral{background:var(--surface);border-color:var(--border);color:var(--heading)}
.b-brand{background:var(--brand-soft);border-color:var(--brand-border);color:var(--heading)}

/* plan banner */
.plan{display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap;margin-top:24px}
.plan-body{min-width:0;flex:1 1 320px}
.plan-body>p{font-size:16px;line-height:1.7;max-width:72ch}
.limits{margin-top:24px;padding-top:16px;border-top:1px solid var(--border)}
.limits-hd{font-size:14px;font-weight:500;color:var(--heading);margin-bottom:16px}
.limits-hd span{font-weight:400;color:var(--body)}
.limits-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:16px}
.lim{min-width:0}
.lim-l{font-size:14px;line-height:1.6}
.lim-v{font-size:24px;font-weight:600;line-height:1.25;color:var(--heading);margin-top:4px}
.lim-s{font-size:14px;line-height:1.6;font-weight:400;color:var(--body)}
.lim-note{margin-top:16px;font-size:14px;line-height:1.6;max-width:72ch}
.lim-track{height:8px;border-radius:var(--r-full);background:var(--surface-3);overflow:hidden;margin-top:8px}
.lim-track div{height:100%;border-radius:var(--r-full)}

/* 01 headline */
.headline{display:grid;grid-template-columns:1fr;gap:32px;align-items:start}
.verdict p{margin-top:16px;font-size:16px;line-height:1.7;max-width:65ch;text-wrap:pretty}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:16px;margin-top:32px;
  padding-top:24px;border-top:1px solid var(--border)}
.fact-v{font-size:24px;font-weight:600;line-height:1.25}
.fact-l{font-size:14px;line-height:1.6;margin-top:4px}
.pace-lbl{font-size:14px;font-weight:500;color:var(--heading)}
.pace-big{display:flex;align-items:baseline;gap:8px;margin-top:8px;flex-wrap:wrap}
.pace-big .v{font-size:32px;font-weight:600;line-height:1.1;color:var(--accent)}
.pace-big .u{font-size:14px}
.pace-sub{font-size:14px;line-height:1.6;margin-top:8px}
.pace-rule{height:1px;background:var(--border);margin:16px 0}
.pace-row{display:flex;justify-content:space-between;align-items:baseline;gap:16px;padding:8px 0}
.pace-l{font-size:14px;line-height:1.6}
.pace-v{font-size:14px;font-weight:600;white-space:nowrap}

/* KPI stat cards */
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:24px;margin-top:48px}
.kpi-l{font-size:14px;font-weight:500;color:var(--heading)}
.kpi-v{font-size:32px;font-weight:600;line-height:1.1;margin-top:8px}
.kpi-s{font-size:14px;line-height:1.6;margin-top:8px}

/* 02 cadence */
.chart-legend{display:flex;gap:8px 16px;font-size:14px;align-items:center;flex-wrap:wrap}
.chart-legend span.k{display:inline-flex;align-items:center;gap:8px;white-space:nowrap}
.chart-legend .sw{width:12px;height:12px;border-radius:2px;flex:none}
.plot{display:flex;gap:16px}
.yaxis{display:flex;flex-direction:column;justify-content:space-between;height:__CHARTH__px;text-align:right;
  box-sizing:border-box;padding-top:__LABELPAD__px;
  font-size:12px;line-height:1;color:var(--body);flex:none}
.plotarea{flex:1;min-width:0}
.chart{position:relative;height:__CHARTH__px;display:flex;align-items:flex-end;gap:__BARGAP__px;
  border-bottom:1px solid var(--border-strong)}
.bar{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:stretch}
.bar-lbl{font-size:12px;font-weight:600;text-align:center;margin-bottom:4px;white-space:nowrap}
.bar-col{border-radius:4px 4px 0 0}
.overlay{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;overflow:visible}
.xaxis{display:flex;gap:__BARGAP__px;margin-top:8px}
.xd{white-space:nowrap}
.xlab{flex:1;min-width:0;text-align:center;line-height:1.3}
.xd{font-size:12px}
.xw{font-size:12px;color:var(--body)}
.notes{display:grid;gap:8px;margin-top:24px;padding-top:16px;border-top:1px solid var(--border);
  font-size:14px;line-height:1.6}
.note-item{display:flex;gap:8px;align-items:baseline}
.mk{color:var(--accent);flex:none}

/* 03 anatomy */
.comp{margin-bottom:24px}
.comp-hd{display:flex;justify-content:space-between;align-items:baseline;gap:16px;margin-bottom:8px}
.comp-t{font-size:14px;font-weight:500;color:var(--heading)}
.comp-n{font-size:14px}
.comp-bar{display:flex;height:32px;border-radius:var(--r);overflow:hidden;background:var(--surface-3)}
.seg{display:flex;align-items:center;justify-content:center;overflow:hidden}
.seg span{font-size:12px;font-weight:600;color:var(--seg-ink);white-space:nowrap}
.legend{display:flex;gap:8px 24px;flex-wrap:wrap;font-size:14px}
.legend .li{display:inline-flex;align-items:center;gap:8px}
.legend .sw{width:12px;height:12px;border-radius:2px;flex:none}
.legend.sub{margin-top:8px;font-size:12px;gap:4px 16px}
.legend.sub .sw{width:10px;height:10px}
.anats{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;margin-top:32px}
.anat{background:var(--surface-2);border:1px solid var(--border);border-radius:var(--r);padding:16px}
.anat-v{font-size:24px;font-weight:600;line-height:1.25}
.anat-l{font-size:14px;font-weight:500;color:var(--heading);margin-top:8px}
.anat-d{font-size:14px;line-height:1.6;margin-top:4px;text-wrap:pretty}

/* tables, per tables.md */
.tbl-wrap{overflow-x:auto;background:var(--surface);border:1px solid var(--border);border-radius:var(--r);
  box-shadow:var(--shadow-xs)}
table{width:100%;border-collapse:collapse;font-size:14px;color:var(--body);text-align:left}
thead th{font-weight:500;color:var(--body);background:var(--surface-2);padding:12px 24px;
  border-bottom:1px solid var(--border);white-space:nowrap}
tbody td,tbody th{padding:16px 24px;border-bottom:1px solid var(--border);background:var(--surface);
  vertical-align:middle}
tbody tr:last-child td,tbody tr:last-child th{border-bottom:0}
tbody th{font-weight:500;color:var(--heading);white-space:nowrap}
.num{text-align:right;white-space:nowrap}
td.num b{font-weight:600}
.mname{display:inline-flex;align-items:center;gap:8px}
.chip{width:12px;height:12px;border-radius:2px;flex:none;display:inline-block}
.chip.sm{width:10px;height:10px}
.mshare{display:flex;align-items:center;gap:12px;min-width:160px}
.mtrack{flex:1;height:8px;border-radius:var(--r-full);background:var(--surface-3);overflow:hidden}
.mfill{height:100%;border-radius:var(--r-full)}
.mpct{width:40px;text-align:right;font-size:14px}
.insight{display:flex;gap:8px;align-items:baseline;margin-top:16px;font-size:14px;line-height:1.6;max-width:72ch}

/* accordions: projects (separated cards), findings (separated cards), primer (default) */
.groups,.finds{display:flex;flex-direction:column;gap:8px}
.grp,.find{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);
  box-shadow:var(--shadow-xs);overflow:hidden}
.grp-hd,.find-hd{display:flex;align-items:center;gap:16px;padding:16px 20px;background:var(--surface-2);
  transition:background-color .15s}
.grp-hd:hover,.find-hd:hover,details[open]>.grp-hd,details[open]>.find-hd{background:var(--surface-3)}
.grp-n{display:flex;align-items:center;gap:12px;min-width:0;flex:1}
.rail{width:8px;height:28px;border-radius:2px;flex:none}
.grp-tt{min-width:0}
.grp-t{font-size:16px;font-weight:500;color:var(--heading);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.grp-m{font-size:14px;line-height:1.5}
.spark{display:flex;align-items:flex-end;gap:2px;height:28px;width:96px;flex:none}
.sp{flex:1;border-radius:1px}
.grp-d{text-align:right;width:72px;flex:none}
.grp-dv{font-size:14px;font-weight:600}
.grp-dl{font-size:12px}
.grp-k{font-size:14px;text-align:right;width:88px;flex:none}
.grp-c{text-align:right;width:112px;flex:none}
.grp-cv{font-size:16px;font-weight:600;color:var(--heading)}
.grp-cp{font-size:12px}
.grp-comp{height:8px;display:flex;margin:16px 20px 0;border-radius:var(--r-full);overflow:hidden;background:var(--surface-3)}
.grp-body{padding:8px 20px 16px;border-top:0}
.kid{border-top:1px solid var(--border)}
.kid:first-child{border-top:0}
.kid-hd{display:flex;align-items:center;gap:16px;padding:12px 0}
.kid-n{display:flex;align-items:center;gap:8px;min-width:0;flex:1}
.kid-t{font-family:var(--mono);font-size:14px;color:var(--heading);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kid-k{font-size:14px;text-align:right;width:96px;flex:none}
.kid-c{font-size:14px;font-weight:600;color:var(--heading);text-align:right;width:96px;flex:none}
.kid-body{padding:0 0 16px 24px}
.mm{display:grid;grid-template-columns:140px 1fr 88px;gap:12px;align-items:center;padding:6px 0}
.mm-n{display:flex;align-items:center;gap:8px;min-width:0;font-size:14px}
.mm-n span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mm-stack{display:flex;height:10px;border-radius:2px;overflow:hidden;background:var(--surface-3)}
.mm-c{font-size:14px;font-weight:600;text-align:right;color:var(--heading)}

/* 06 rhythm */
.rhythm{display:grid;grid-template-columns:1fr;gap:24px;align-items:start}
.hscale{display:flex;align-items:center;gap:6px;font-size:12px}
.hs{width:16px;height:12px;border-radius:2px;border:1px solid var(--border)}
.heat{margin-top:16px}
.heat-row{display:flex;align-items:center;gap:8px;margin-bottom:3px}
.heat-wd{font-size:12px;width:32px;flex:none}
.heat-cells{display:flex;gap:2px;flex:1}
.cell{flex:1;height:16px;border-radius:2px}
.hticks{display:flex;gap:2px;margin:8px 0 0 40px}
.ht{flex:1;text-align:center;font-size:12px}
.heat-note{margin-top:16px;font-size:14px;line-height:1.6}
.drift{margin-bottom:16px}
.drift-hd{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px;font-size:14px}
.drift-hd span:first-child{color:var(--heading);font-weight:500}
.drift-bar{display:flex;height:24px;border-radius:var(--r);overflow:hidden;background:var(--surface-3)}
.dlegend{display:flex;gap:8px 16px;flex-wrap:wrap;margin-top:8px;font-size:14px}
.dlegend .li{display:inline-flex;align-items:center;gap:8px}
.dlegend .sw{width:12px;height:12px;border-radius:2px}

/* 07 review */
.find-hd .find-n{font-size:14px;color:var(--body);flex:none;width:24px}
.find-t{font-size:16px;font-weight:500;color:var(--heading);flex:1;min-width:0;text-wrap:pretty}
.find-body{padding:16px 20px 20px;border-top:1px solid var(--border)}
.find-stat{font-size:14px;line-height:1.6;color:var(--heading);background:var(--surface-2);
  border:1px solid var(--border);border-radius:var(--r);padding:12px 16px;text-wrap:pretty}
.find-why,.find-act{margin-top:16px;font-size:14px;line-height:1.6;max-width:72ch;text-wrap:pretty}
.find-why .k,.find-act .k{display:block;font-size:12px;font-weight:600;letter-spacing:.4px;
  text-transform:uppercase;color:var(--heading);margin-bottom:4px}
.oks{margin-top:8px;background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:16px 20px}
.oks-hd{font-size:14px;font-weight:500;color:var(--heading);margin-bottom:8px}
.ok{display:flex;gap:8px;align-items:baseline;font-size:14px;line-height:1.6;margin-top:8px;text-wrap:pretty}
.ok .mk{color:var(--pos)}
.primer{margin-top:48px}
.faqs{margin-top:16px;border:1px solid var(--border);border-radius:var(--r);overflow:hidden}
.faq+.faq{border-top:1px solid var(--border)}
.faq summary{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:16px 20px;
  font-size:14px;font-weight:500;color:var(--heading);background:var(--surface-2);transition:background-color .15s}
.faq summary:hover,.faq[open] summary{background:var(--surface-3)}
.faq p{padding:16px 20px;font-size:14px;line-height:1.625;background:var(--surface);
  border-top:1px solid var(--border);max-width:none;text-wrap:pretty}

/* footer */
footer{margin-top:64px;padding-top:32px;border-top:1px solid var(--border)}
.fcols{display:grid;grid-template-columns:1fr;gap:32px}
.fcols>*,.headline>*,.rhythm>*,.kpis>*,.anats>*,.facts>*{min-width:0}
.fhd{font-size:16px;font-weight:500;color:var(--heading);margin-bottom:16px}
.rate-tbl thead th,.rate-tbl tbody td,.rate-tbl tbody th{padding:12px 16px}
.rate-tbl thead th{white-space:normal;vertical-align:bottom;line-height:1.3}
.rate-tbl tbody th{white-space:nowrap}
.dflt{color:var(--body);font-weight:400}
.fnote{margin-top:16px;font-size:14px;line-height:1.6;max-width:72ch;text-wrap:pretty}
.fmeth{display:grid;gap:8px}
.fmeth div{display:flex;gap:8px;align-items:baseline;font-size:14px;line-height:1.6}

/* tablet */
@media(min-width:768px){
  .wrap{padding:48px 24px 96px}
  section{padding-top:48px}
  h1{font-size:40px}
  h2{font-size:36px;line-height:1.2}
  h3{font-size:20px}
  .hright{align-items:flex-end}
  .rangebox{text-align:right}
}
/* desktop */
@media(min-width:1024px){
  section{padding-top:64px}
  h1{font-size:60px;line-height:1;letter-spacing:-.8px}
  h2{font-size:44px;line-height:1.15}
  .headline{grid-template-columns:minmax(0,1.6fr) minmax(300px,1fr);gap:48px}
  .rhythm{grid-template-columns:minmax(0,1.5fr) minmax(0,1fr)}
  .fcols{grid-template-columns:1.4fr 1fr;gap:48px}
}
/* narrow: drop secondary columns, thin the day labels */
@media(max-width:899px){
  .spark,.grp-k{display:none}
}
@media(max-width:639px){
  .grp-d{display:none}
  .grp-c{width:auto}
  .kid-k{display:none}
  .mm{grid-template-columns:96px 1fr 72px}
  .kid-body{padding-left:8px}
  .chart{gap:__BARGAPSM__px}.xaxis{gap:__BARGAPSM__px}
  .xlab:nth-child(even) .xd,.xw{visibility:hidden}
  .xw{display:none}
  .bar-lbl{display:none}
  .plot{gap:8px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
@media (forced-colors:active){.chip,.sw,.rail,.seg,.bar-col,.cell,.hs{forced-color-adjust:none}}
</style>
</head>
<body>
<div class="wrap">

  <header class="top">
    <div>
      <div class="eyebrow">MountainLabs.ai &middot; Claude Code</div>
      <h1>Your Claude Code Usage</h1>
      <p class="lede">We worked this out from the Claude Code logs saved on this computer. Nothing left your computer to make this page.</p>
    </div>
    <div class="hright">
      <div class="themebar" role="radiogroup" aria-label="Colour theme">
        <input class="vh" type="radio" name="theme" id="t-auto" checked>
        <label for="t-auto">Auto</label>
        <input class="vh" type="radio" name="theme" id="t-light">
        <label for="t-light">Light</label>
        <input class="vh" type="radio" name="theme" id="t-dark">
        <label for="t-dark">Dark</label>
      </div>
      <div class="rangebox">
        <div class="r">__RANGE__</div>
        <div class="s">__SPANDAYS__ days &middot; __ACTIVEDAYS__ with use &middot; __RESPONSES__ replies from Claude</div>
      </div>
    </div>
  </header>

  <main>
  <div class="alert alert-warn" role="note">
    <span class="tag">Estimate</span>
    <span>These figures are estimates, <b>not your Anthropic bill</b>. We priced each reply from Claude at the published prices for its model, and counted each reply once. Your real bill is at console.anthropic.com.</span>
  </div>

  __PLAN__

  <section aria-labelledby="s1">
    <div class="eyebrow">01 &middot; The Big Picture</div>
    <div class="headline" style="margin-top:16px">
      <div class="verdict">
        <h2 id="s1">__VERDICT_TITLE__</h2>
        <p>__VERDICT_BODY__</p>
        <div class="facts">__FACTS__</div>
      </div>
      <div class="card">
        <h3 class="pace-lbl">Where You&rsquo;re Heading</h3>
        <div class="pace-big"><div class="v">__PACE__</div><div class="u">for 30 days</div></div>
        <p class="pace-sub">If every day costs what your last 7 days did: <b>__RATE7__</b> a day.</p>
        <div class="pace-rule"></div>
        __PACEROWS__
      </div>
    </div>
    <div class="kpis">__KPIS__</div>
  </section>

  <section aria-labelledby="s2">
    <div class="sec-head wide">
      <div>
        <div class="eyebrow">02 &middot; Day by Day</div>
        <h2 id="s2">How Your Use Changed Day by Day</h2>
        <p class="desc">Every day in this period, quiet days included. The line shows the average of the 7 days up to each day.</p>
      </div>
      <div class="chart-legend" aria-hidden="true">
        <span class="k"><span class="sw" style="background:var(--mc1)"></span>Each day</span>
        <span class="k"><span class="sw" style="background:var(--accent)"></span>Busiest day</span>
        <span class="k"><span class="sw" style="height:3px;border-radius:0;background:var(--accent)"></span>7-day average</span>
        <span class="k"><span class="sw" style="height:0;border-radius:0;border-top:2px dashed var(--body)"></span>Average for the period</span>
      </div>
    </div>
    <div class="card">
      <div class="plot" role="img" aria-label="Bar chart of the cost of each day. The notes below the chart sum it up.">
        <div class="yaxis" aria-hidden="true">__YTICKS__</div>
        <div class="plotarea" aria-hidden="true">
          <div class="chart">
            __BARS__
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" class="overlay" aria-hidden="true">
              <line x1="0" y1="__MEANY__" x2="100" y2="__MEANY__" stroke="var(--body)" stroke-width="1.5" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"></line>
              <polyline points="__TRENDPTS__" fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"></polyline>
            </svg>
          </div>
          <div class="xaxis">__DAYLABELS__</div>
        </div>
      </div>
      <div class="notes">__CADENCE_NOTES__</div>
    </div>
  </section>

  <section aria-labelledby="s3">
    <div class="sec-head">
      <div class="eyebrow">03 &middot; What You&rsquo;re Paying For</div>
      <h2 id="s3">You&rsquo;re Mostly Paying for Claude to Re-Read, Not to Write</h2>
      <p class="desc">The same four kinds of tokens, shown two ways: by how many there were, then by what they cost. The difference between the two bars is the point.</p>
    </div>
    <div class="card">
      __COMPBARS__
      __TOKEN_LEGEND__
      <div class="anats">__ANATOMY__</div>
    </div>
  </section>

  <section aria-labelledby="s4">
    <div class="sec-head">
      <div class="eyebrow">04 &middot; Cost by Model</div>
      <h2 id="s4">What Each Model Really Costs You</h2>
      <p class="desc">Each model&rsquo;s share of the total, then what you paid for every 1,000 tokens it wrote, with all the re-reading included. Price lists don&rsquo;t show you this number.</p>
    </div>
    <div class="tbl-wrap">
      <table>
        <caption class="vh">Cost by model</caption>
        <thead><tr><th scope="col">Model</th><th scope="col">Share of the total</th>
          <th scope="col" class="num">Cost</th><th scope="col" class="num">Tokens written</th>
          <th scope="col" class="num">Cost per 1,000 written</th></tr></thead>
        <tbody>__MODELROWS__</tbody>
      </table>
    </div>
    <p class="insight"><span class="mk" aria-hidden="true">&#9656;</span><span>__MODEL_INSIGHT__</span></p>
  </section>

  <section aria-labelledby="s5">
    <div class="sec-head">
      <div class="eyebrow">05 &middot; Projects</div>
      <h2 id="s5">Cost by Project</h2>
      <p class="desc">Projects are grouped by the folder they live in, so each top folder shows its full total. Open a row to see its folders, and open a folder to see how its tokens split.</p>
    </div>
    <div class="groups">__GROUPS__</div>
  </section>

  <section aria-labelledby="s6">
    <div class="sec-head">
      <div class="eyebrow">06 &middot; When and Which Model</div>
      <h2 id="s6">When You Use Claude, and Which Model You Use</h2>
      <p class="desc">The same costs grouped two more ways: by the hour of the week, in your local time, and by which model you used each week.</p>
    </div>
    <div class="rhythm">
      <div class="card">
        <div class="card-hd">
          <h3>By Hour and Day</h3>
          <div class="hscale" aria-hidden="true"><span>Low</span>__HEATSCALE__<span>High</span></div>
        </div>
        <div class="heat" role="img" aria-label="Grid of cost by day of the week and hour. __HEATNOTE__">
          __HEAT__
          <div class="hticks" aria-hidden="true">__HOURTICKS__</div>
        </div>
        <p class="heat-note">__HEATNOTE__</p>
      </div>
      <div class="card">
        <h3>Which Model, Week by Week</h3>
        <p class="card-p">Each model&rsquo;s share of the week&rsquo;s cost. Watch for the pricier models taking a bigger share.</p>
        __DRIFT__
        <div class="dlegend">__DRIFT_LEGEND__</div>
      </div>
    </div>
  </section>

  <section aria-labelledby="s7">
    <div class="sec-head">
      <div class="eyebrow">07 &middot; What to Change</div>
      <h2 id="s7">What to Change, and Why</h2>
      <p class="desc">We made these from your own numbers. Each one is here because something in <em>your</em> use set it off, and each shows the numbers behind it. The ones that would make the biggest difference come first.</p>
    </div>
    <div class="finds">__FINDINGS__</div>

    <div class="primer">
      <h3>Quick Answers</h3>
      <div class="faqs">__PRIMER__</div>
    </div>
  </section>
  </main>

  <footer>
    <div class="fcols">
      <div>
        <h2 class="fhd">Prices We Used ($ per Million Tokens)</h2>
        <div class="tbl-wrap">
          <table class="rate-tbl">
            <thead><tr><th scope="col">Model</th><th scope="col" class="num">New input</th>
              <th scope="col" class="num">Saved for 5&nbsp;min</th><th scope="col" class="num">Saved for 1&nbsp;hour</th>
              <th scope="col" class="num">Re-read</th><th scope="col" class="num">Written</th></tr></thead>
            <tbody>__RATES__</tbody>
          </table>
        </div>
        <p class="fnote">Saving to the cache costs 1.25&times; the input price for 5 minutes, or 2&times; for 1 hour. Re-reading from the cache costs between 0.025&times; and 0.1&times; the input price, depending on the model. Fast mode, US-only processing and long Haiku&nbsp;5.5 prompts have their own published prices. Web search costs $10 per 1,000 searches. A model we don&rsquo;t have prices for is priced as Opus&nbsp;5.5 and marked &ldquo;default&rdquo;.</p>
      </div>
      <div>
        <h2 class="fhd">How We Counted</h2>
        <div class="fmeth">__METHOD__</div>
        <p class="fnote">Everything on this page comes from the token counts already in <code>~/.claude/projects</code>. Made by claude-usage-report &middot; <a href="https://mountainlabs.ai">MountainLabs.ai</a></p>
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

    context_tax = context_tax_pct(data)
    would_be = data["grand_cost"] + data["cache_saved"]
    cache_pct = safe_div(data["cache_saved"], would_be) * 100

    v_title, v_body = verdict(a, data)
    bars, daylabels, pts, mean_y, yticks, notes = build_cadence(a)
    model_rows, insight = build_model_rows(data, order, mcolor)
    heat_rows, heat_scale, hour_ticks, heat_note = build_heat(data)
    drift_rows, drift_legend = build_drift(data, order, mcolor, a["span"][-1])

    plan = detect_plan(data.get("claude_dir"))
    group_costs = defaultdict(float)
    for p in data["projects"]:
        group_costs[p["group"]] += p["cost"]
    groups_ranked = sorted(group_costs.items(), key=lambda kv: -kv[1])
    issues, healthy = review(data, a, plan, groups_ranked)

    method = "\n".join(
        '<div><span class="mk" aria-hidden="true">&#9656;</span><span>{}</span></div>'.format(esc(t)) for t in [
            "{:,} replies from Claude across {:,} sessions (subagents count as part of the session that started them). Each reply is counted once, "
            "even if it shows up more than once in a log.".format(
                data["responses"], data["sessions"]),
            "Days and hours are in your local time.",
            "Projects are matched back to their real folders and grouped by the folder they share.",
            ("We looked back {} days. The chart starts on the first day you used Claude Code "
             "and ends yesterday. Today isn't over, so it counts only in the 5-hour and "
             "7-day limit figures.".format(days) if not data.get("include_today") else
             "There was no use in the last {} finished days, so this report shows "
             "today so far. Run it again tomorrow for whole days.".format(days)),
            "{:,} web searches at $10 per 1,000: {}.".format(
                data["web_searches"], fmt_cost(data["web_search_cost"])),
            "We read your billing type and limit percentages from Claude Code's settings file. "
            "We don't read or include your email, account ID or computer ID.",
        ])

    reps = {
        "__LIGHT__": LIGHT_VARS,
        "__DARK__": DARK_VARS,
        "__CHARTH__": str(CHART_H),
        "__BARGAP__": str(chart_gap(len(a["daily"]))),
        "__BARGAPSM__": str(min(2, chart_gap(len(a["daily"])))),
        "__LABELPAD__": str(CHART_LABEL_PAD),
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
        "__KPIS__": build_kpis(a, data, context_tax, cache_share(data)),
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
        out = out.replace("Estimated cost", "Cost at API prices")
    return out


def main():
    ap = argparse.ArgumentParser(description="Make a usage and cost report from your Claude Code logs.")
    ap.add_argument("--days", type=int, default=30, help="how many days back to look (default 30)")
    ap.add_argument("--claude-dir", default=os.path.join(
        os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join("~", ".claude")),
        "projects"),
                    help="the folder where Claude Code keeps its logs")
    ap.add_argument("--out", default="claude-usage-report.html", help="where to save the report")
    ap.add_argument("--no-open", action="store_true", help="don't open the report in a browser")
    args = ap.parse_args()

    claude_dir = os.path.expanduser(args.claude_dir)
    if not os.path.isdir(claude_dir):
        sys.exit("We couldn't find any Claude Code logs at {}\n"
                 "If Claude Code keeps them somewhere else, add --claude-dir.".format(claude_dir))

    print("Reading Claude Code logs in {} (last {} days)...".format(claude_dir, args.days))
    data = load(claude_dir, args.days)
    if data is None or not data["projects"]:
        sys.exit("We didn't find any use in the last {} days.".format(args.days))

    out_path = os.path.abspath(os.path.expanduser(args.out))
    html = build_html(data, args.days)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)

    print("  {:,} replies · {} tokens · about {}".format(
        data["responses"], fmt_tokens(data["grand_tokens"]), fmt_cost(data["grand_cost"])))
    print("Report saved to {}".format(out_path))
    if not args.no_open:
        webbrowser.open("file://" + out_path)


if __name__ == "__main__":
    main()
