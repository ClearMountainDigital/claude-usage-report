#!/usr/bin/env python3
"""claude-usage-report — a local token & cost dashboard for Claude Code.

Reads the session transcripts Claude Code already keeps on your machine
(~/.claude/projects/**/*.jsonl), aggregates token usage over a trailing
window, applies published per-model list prices, and writes a single
self-contained static HTML dashboard. No dependencies, no network calls,
nothing leaves your machine.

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
from datetime import datetime, timedelta, timezone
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

# (light, dark) color pairs assigned to models in cost order.
# MountainLabs.ai brand hues: forest/sage, slate/sky, rust, amber, red, stone.
PALETTE = [
    ("#3f5147", "#96c8a5"),  # forest / sage
    ("#495b6c", "#96b4cd"),  # slate / sky
    ("#a4561f", "#e28a4a"),  # rust
    ("#8c6a25", "#d0aa68"),  # amber
    ("#9c423c", "#ee6c64"),  # red
    ("#716a56", "#a89e88"),  # stone
]

TOKEN_TYPES = [("output", 1.0), ("input", 0.75), ("cache_write", 0.5), ("cache_read", 0.28)]


_DATE_SUFFIX = re.compile(r"-\d{8}$")


def canonical_model(model):
    """Model id as the rate table spells it: drop a dated snapshot suffix."""
    return _DATE_SUFFIX.sub("", model)


def known_model(model):
    return canonical_model(model) in RATES


def rate_row(model):
    return RATES.get(canonical_model(model), RATES[DEFAULT_MODEL])


def request_cost(model, toks, speed=None, geo=None):
    """Dollar cost of one reply.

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
    cost = (toks["input"] * inp + toks["cache_write_5m"] * w5 + toks["cache_write_1h"] * w1
            + toks["cache_read"] * rd + toks["output"] * out) / 1e6
    if geo == "us":
        cost *= US_GEO_MULT
    return cost


def display_name(model):
    m = canonical_model(model)
    return DISPLAY_NAMES.get(m, m)


def strip_home(encoded, home_prefix):
    if encoded.startswith(home_prefix + "-"):
        return encoded[len(home_prefix) + 1:]
    if encoded.startswith(home_prefix):
        return encoded[len(home_prefix):] or "~"
    return encoded


def prettify_projects(names):
    """Strip the path prefix common to ALL projects, keeping >=1 segment each."""
    tokenized = {n: n.split("-") for n in names}
    fallback = None
    if len(names) > 1:
        shortest = min(len(t) for t in tokenized.values())
        common = 0
        while common < shortest:
            segs = {t[common] for t in tokenized.values()}
            if len(segs) != 1:
                break
            common += 1
        if common:
            fallback = tokenized[names[0]][common - 1]  # last shared segment
            tokenized = {n: t[common:] for n, t in tokenized.items()}
    return {n: ("-".join(t) or fallback or n).replace("--claude-worktrees-", " » ")
            for n, t in tokenized.items()}


def fmt_cost(v):
    return "${:,.2f}".format(v)


def fmt_tokens(v):
    v = float(v)
    if v >= 1e9:
        return "{:.2f}B".format(v / 1e9)
    if v >= 1e6:
        return "{:.1f}M".format(v / 1e6)
    if v >= 1e3:
        return "{:.0f}K".format(v / 1e3)
    return str(int(v))


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def collect(claude_dir, days):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    files = glob.glob(os.path.join(claude_dir, "**", "*.jsonl"), recursive=True)
    if not files:
        return None

    home_prefix = str(Path.home()).replace("/", "-").replace("\\", "-")

    proj_model = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    day_cost = defaultdict(float)
    seen = set()
    responses = 0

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
                cost = request_cost(model, priced, usage.get("speed"), usage.get("inference_geo"))
                bucket = proj_model[proj][model]
                bucket["input"] += priced["input"]
                bucket["output"] += priced["output"]
                bucket["cache_write"] += w5m + w1h
                bucket["cache_read"] += priced["cache_read"]
                bucket["cost"] += cost
                day = dt.astimezone().strftime("%Y-%m-%d")
                day_cost[day] += cost
                responses += 1

    if not proj_model:
        return None

    projects = []
    model_totals = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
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
        if p_cost <= 0:
            continue
        projects.append({
            "project": strip_home(proj, home_prefix),
            "total_tokens": p_tok,
            "cost": p_cost,
            "models": p_models,
        })
        grand_cost += p_cost
        grand_tok += p_tok

    if projects:
        pretty = prettify_projects([p["project"] for p in projects])
        for p in projects:
            p["project"] = pretty[p["project"]]
    projects.sort(key=lambda p: -p["cost"])
    return {
        "projects": projects,
        "model_totals": {m: v for m, v in model_totals.items() if v["cost"] > 0},
        "by_day": dict(day_cost),
        "grand_cost": grand_cost,
        "grand_tokens": grand_tok,
        "responses": responses,
    }


# ---------------------------------------------------------------------------
# HTML generation (fully static — no JavaScript, so it renders anywhere)
# ---------------------------------------------------------------------------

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
:root{
  --paper:#f2eee4;--panel:#fbf9f4;--ink:#26140a;--muted:#5d564a;--faint:#726b5a;
  --line:#e2dbc9;--line2:#ece6d7;--accent:#866320;--accent-soft:#f0e4c8;
  --shadow:0 1px 2px rgba(38,20,10,.06),0 1px 3px rgba(38,20,10,.05);
__CSSVARS_LIGHT__
}
@media (prefers-color-scheme:dark){:root{
  --paper:#26140a;--panel:#301d0e;--ink:#f2f2f2;--muted:#c2b49b;--faint:#9a8c72;
  --line:#43301c;--line2:#382817;--accent:#d0aa68;--accent-soft:#3a2a12;
  --shadow:0 1px 3px rgba(0,0,0,.45);
__CSSVARS_DARK__
}}
/* Manual theme override (zero-JS, CSS :has). Auto follows the OS; Light/Dark force it. */
html:has(#t-light:checked){
  --paper:#f2eee4;--panel:#fbf9f4;--ink:#26140a;--muted:#5d564a;--faint:#726b5a;
  --line:#e2dbc9;--line2:#ece6d7;--accent:#866320;--accent-soft:#f0e4c8;
  --shadow:0 1px 2px rgba(38,20,10,.06),0 1px 3px rgba(38,20,10,.05);
__CSSVARS_LIGHT__
}
html:has(#t-dark:checked){
  --paper:#26140a;--panel:#301d0e;--ink:#f2f2f2;--muted:#c2b49b;--faint:#9a8c72;
  --line:#43301c;--line2:#382817;--accent:#d0aa68;--accent-soft:#3a2a12;
  --shadow:0 1px 3px rgba(0,0,0,.45);
__CSSVARS_DARK__
}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  line-height:1.5;-webkit-font-smoothing:antialiased}
.wrap{max-width:1080px;margin:0 auto;padding:44px 24px 72px}
.eyebrow{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace;font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:var(--faint)}
header.top{display:flex;justify-content:space-between;align-items:flex-end;gap:28px;flex-wrap:wrap;
  border-bottom:1px solid var(--line);padding-bottom:26px;margin-bottom:26px}
h1{font-size:31px;margin:9px 0 0;letter-spacing:-.02em;line-height:1.1;text-wrap:balance;font-weight:700}
.lede{margin:11px 0 0;max-width:560px;color:var(--muted);font-size:14.5px;line-height:1.55}
.rangebox{text-align:right;font-size:12.5px;color:var(--muted)}
.rangebox .r{font-family:ui-monospace,Menlo,monospace;color:var(--ink);font-size:13px;font-variant-numeric:tabular-nums}
.hright{display:flex;flex-direction:column;align-items:flex-end;gap:13px}
.themebar{position:relative;display:inline-flex;border:1px solid var(--line);border-radius:9px;overflow:hidden;background:var(--panel);box-shadow:var(--shadow)}
.themebar label{font-family:ui-monospace,Menlo,monospace;font-size:11px;letter-spacing:.03em;padding:5px 11px;cursor:pointer;color:var(--muted);user-select:none;border-left:1px solid var(--line2)}
.themebar label:first-of-type{border-left:0}
.themebar label:hover{color:var(--ink)}
.themebar .vh:checked + label{background:var(--accent-soft);color:var(--ink);font-weight:600}
.themebar .vh:focus-visible + label{outline:2px solid var(--accent);outline-offset:-2px}
.vh{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.note{font-size:12.5px;color:var(--muted);background:var(--accent-soft);border:1px solid var(--line);
  border-radius:10px;padding:12px 15px;margin:0 0 32px;display:flex;gap:10px;align-items:baseline}
.note b{color:var(--ink)}
.note code{font-family:ui-monospace,Menlo,monospace;font-size:11.5px}
.section-head{display:flex;justify-content:space-between;align-items:flex-end;gap:20px;flex-wrap:wrap;margin:46px 0 16px}
.section-head .st{max-width:640px}
.section-head h2{font-size:19px;margin:7px 0 0;letter-spacing:-.01em;font-weight:700;color:var(--ink)}
.section-head .desc{margin:6px 0 0;font-size:13.5px;color:var(--muted);line-height:1.5}
.section-head .meta{font-family:ui-monospace,Menlo,monospace;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--faint);white-space:nowrap}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:6px}
.kpi{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:14px;
  padding:18px 20px 20px;box-shadow:var(--shadow);transition:transform .18s,box-shadow .18s}
.kpi:hover{transform:translateY(-2px);box-shadow:0 8px 22px rgba(38,20,10,.10)}
.kpi .lbl{font-family:ui-monospace,Menlo,monospace;font-size:10.5px;letter-spacing:.12em;text-transform:uppercase;color:var(--faint)}
.kpi .val{font-family:ui-monospace,Menlo,monospace;font-size:29px;font-weight:600;letter-spacing:-.02em;margin-top:10px;font-variant-numeric:tabular-nums;line-height:1.05}
.kpi .val.sm{font-size:16px;line-height:1.3;margin-top:12px}
.kpi .sub{font-size:11.5px;color:var(--muted);margin-top:8px}
.kpi.accent{background:linear-gradient(160deg,var(--accent-soft),var(--panel) 60%);border-color:color-mix(in srgb,var(--accent) 32%,var(--line))}
.kpi.accent .val{color:var(--accent)}
.grid2{display:grid;grid-template-columns:1.15fr 1fr;gap:16px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px 22px;box-shadow:var(--shadow)}
.card h2{font-size:15px;letter-spacing:-.01em;color:var(--ink);margin:0;font-weight:700}
.card .card-sub{margin:4px 0 18px;font-size:12.5px;color:var(--muted)}
.chart{display:flex;align-items:flex-end;gap:6px;height:150px;padding-top:6px}
.bar{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;height:100%;justify-content:flex-end;min-width:0}
.bar .col{width:100%;max-width:34px;background:linear-gradient(var(--accent),color-mix(in srgb,var(--accent) 55%,transparent));
  border-radius:4px 4px 0 0;min-height:2px}
.bar .cost{font-family:ui-monospace,Menlo,monospace;font-size:10px;color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
.bar .day{font-family:ui-monospace,Menlo,monospace;font-size:9.5px;color:var(--faint);font-variant-numeric:tabular-nums;white-space:nowrap}
.mgroup{margin-bottom:14px}
.mgroup:last-child{margin-bottom:0}
.mrow{display:grid;grid-template-columns:14px 1fr auto;gap:10px;align-items:center}
.dot{width:11px;height:11px;border-radius:3px;flex:none}
.mname{font-size:13px}
.mname .t{font-family:ui-monospace,Menlo,monospace;font-size:11px;color:var(--faint)}
.mbar{height:6px;border-radius:3px;background:var(--line2);margin-top:6px;overflow:hidden}
.mbar span{display:block;height:100%;border-radius:3px}
.mcost{font-family:ui-monospace,Menlo,monospace;font-size:13px;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}
.mcost .p{font-size:10.5px;color:var(--faint);font-weight:400}
.ptable{display:flex;flex-direction:column;gap:10px}
.prow{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 18px;box-shadow:var(--shadow);transition:border-color .16s,transform .16s,box-shadow .16s}
.prow:hover{border-color:color-mix(in srgb,var(--accent) 32%,var(--line));transform:translateY(-1px);box-shadow:0 6px 18px rgba(38,20,10,.08)}
.pmain{display:grid;grid-template-columns:1fr auto auto;gap:16px;align-items:center;cursor:pointer;list-style:none}
.pmain::-webkit-details-marker{display:none}
.pname{font-size:14.5px;font-weight:600;letter-spacing:-.01em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pname .arw{color:var(--faint);font-size:10px;margin-right:9px;display:inline-block;transition:transform .18s}
.prow[open] .arw{transform:rotate(90deg)}
.ptok{font-family:ui-monospace,Menlo,monospace;font-size:12px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}
.pcost{font-family:ui-monospace,Menlo,monospace;font-size:16px;font-weight:600;text-align:right;min-width:82px;font-variant-numeric:tabular-nums}
.compbar{display:flex;height:7px;border-radius:4px;overflow:hidden;margin-top:12px;background:var(--line2)}
.compbar span{height:100%}
.detail-in{padding-top:14px;margin-top:13px;border-top:1px solid var(--line2)}
.mline{display:grid;grid-template-columns:16px 150px 1fr 74px;gap:11px;align-items:center;font-size:12px;margin-bottom:9px}
.mline .nm{font-family:ui-monospace,Menlo,monospace;font-size:11px}
.mline .tk{font-family:ui-monospace,Menlo,monospace;font-size:10.5px;color:var(--faint)}
.mline .c{font-family:ui-monospace,Menlo,monospace;font-weight:600;text-align:right;font-variant-numeric:tabular-nums}
.stack{display:flex;height:9px;border-radius:3px;overflow:hidden;background:var(--line2)}
.stack span{height:100%}
.legend{display:flex;gap:16px;flex-wrap:wrap;margin-top:8px;font-size:11px;color:var(--muted)}
.legend .li{display:flex;align-items:center;gap:6px}
.legend .sw{width:10px;height:10px;border-radius:2px;background:var(--faint)}
footer{margin-top:50px;padding-top:24px;border-top:1px solid var(--line);font-size:12.5px;color:var(--muted)}
footer h3{font-size:11px;font-family:ui-monospace,Menlo,monospace;letter-spacing:.12em;text-transform:uppercase;color:var(--faint);margin:0 0 12px}
.rates{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px 20px;margin:10px 0}
.rates div{font-family:ui-monospace,Menlo,monospace;font-size:11.5px}
.rates .rn{color:var(--ink)}
.disc{margin-top:16px;line-height:1.6}
@media(max-width:720px){.kpis{grid-template-columns:repeat(2,1fr)}.grid2{grid-template-columns:1fr}
  .mline{grid-template-columns:16px 1fr 60px}.mline .stack{display:none}.chart{gap:3px}
  h1{font-size:26px}.section-head{margin:34px 0 14px}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <div class="eyebrow">MountainLabs.ai · Claude Code Telemetry</div>
      <h1>Token &amp; Cost Report</h1>
      <p class="lede">Estimated spend from the Claude Code session logs on your machine — broken down by day, model, and project.</p>
    </div>
    <div class="hright">
      <div class="themebar" role="group" aria-label="Color theme">
        <input class="vh" type="radio" name="theme" id="t-auto" checked>
        <label for="t-auto">Auto</label>
        <input class="vh" type="radio" name="theme" id="t-light">
        <label for="t-light">Light</label>
        <input class="vh" type="radio" name="theme" id="t-dark">
        <label for="t-dark">Dark</label>
      </div>
      <div class="rangebox">
        <div class="r">__RANGE__</div>
        <div>trailing __DAYSN__ days · __NRESP__ model responses</div>
      </div>
    </div>
  </header>

  <main>
  <div class="note"><span>&#9888;&#65038;</span><span><b>Estimate from local session logs</b>, not official Anthropic billing. Costs apply published per-model rates to the token counts in <code>~/.claude/projects</code>. Each reply is priced at its model&rsquo;s published rates, with 5-minute and 1-hour cache writes priced separately. Official figures: console.anthropic.com.</span></div>

  <div class="kpis">
    <div class="kpi accent"><div class="lbl">Est. Spend</div><div class="val">__KCOST__</div><div class="sub">__DAYSN__-day total</div></div>
    <div class="kpi"><div class="lbl">Total Tokens</div><div class="val">__KTOK__</div><div class="sub">__KTOKSUB__</div></div>
    <div class="kpi"><div class="lbl">Active Days</div><div class="val">__KDAYS__</div><div class="sub">__KDAYSSUB__</div></div>
    <div class="kpi"><div class="lbl">Top Project</div><div class="val sm">__KTOP__</div><div class="sub">__KTOPSUB__</div></div>
  </div>

  <div class="grid2">
    <div class="card"><h2>Estimated cost by day</h2><p class="card-sub">Daily spend across the window — the tallest bar is your peak day.</p><div class="chart">__CHART__</div></div>
    <div class="card"><h2>Cost by model</h2><p class="card-sub">Share of total spend, per model.</p><div>__MODELS__</div></div>
  </div>

  <div class="section-head">
    <div class="st">
      <div class="eyebrow">Breakdown</div>
      <h2>Cost by project</h2>
      <p class="desc">Ranked by estimated cost. Expand any row for its per-model token split.</p>
    </div>
    <div class="meta">click a row to expand</div>
  </div>
  <div class="ptable">__PROJECTS__</div>
  </main>

  <footer>
    <h3>Methodology &amp; rates ($ / 1M tokens)</h3>
    <div class="rates">__RATES__</div>
    <div class="disc">Token counts are de-duplicated by message ID across all local session transcripts. Cache-read tokens (context re-fed cheaply each turn) usually dominate raw token volume but are the least expensive component. Models not in the rate table are priced as Opus 5.5 and marked (default). Fast mode, US-only processing and Haiku 5.5 long prompts use their own published prices. Web search fees ($10 per 1,000 searches) are not included. Generated by claude-usage-report · <a href="https://mountainlabs.ai" style="color:var(--accent);text-decoration:underline">MountainLabs.ai</a>.</div>
  </footer>
</div>
</body>
</html>"""


def build_html(data, days):
    day_keys = sorted(data["by_day"])
    grand_cost, grand_tok = data["grand_cost"], data["grand_tokens"]
    peak = max(day_keys, key=lambda x: data["by_day"][x])
    top = data["projects"][0]

    # model -> css var, in cost order
    models_sorted = sorted(data["model_totals"], key=lambda m: -data["model_totals"][m]["cost"])
    css_light, css_dark, mvar = [], [], {}
    for i, m in enumerate(models_sorted):
        light, dark = PALETTE[i % len(PALETTE)]
        var = "--mc{}".format(i)
        mvar[m] = var
        css_light.append("  {}:{};".format(var, light))
        css_dark.append("  {}:{};".format(var, dark))

    # daily chart — thin out labels when the window is wide
    maxd = max(data["by_day"][x] for x in day_keys)
    show_cost = len(day_keys) <= 14
    label_step = max(1, (len(day_keys) + 13) // 14)
    bars = []
    for i, x in enumerate(day_keys):
        c = data["by_day"][x]
        h = max(2, round(c / maxd * 118))
        cost_html = '<div class="cost">${:,.0f}</div>'.format(c) if show_cost else ""
        day_html = '<div class="day">{}</div>'.format(x[5:]) if i % label_step == 0 else '<div class="day">&nbsp;</div>'
        bars.append('<div class="bar" title="{}: {}">{}<div class="col" style="height:{}px"></div>{}</div>'
                    .format(x, fmt_cost(c), cost_html, h, day_html))

    # model breakdown
    maxm = data["model_totals"][models_sorted[0]]["cost"]
    mrows = []
    for m in models_sorted:
        v = data["model_totals"][m]
        pct = round(v["cost"] / grand_cost * 100)
        mrows.append(
            '<div class="mgroup"><div class="mrow"><div class="dot" style="background:var({c})"></div>'
            '<div class="mname">{name} <span class="t">{tok} tok</span></div>'
            '<div class="mcost">{cost} <span class="p">{pct}%</span></div></div>'
            '<div class="mbar"><span style="width:{w:.1f}%;background:var({c})"></span></div></div>'
            .format(c=mvar[m], name=H.escape(display_name(m)), tok=fmt_tokens(v["tokens"]),
                    cost=fmt_cost(v["cost"]), pct=pct, w=v["cost"] / maxm * 100))

    # project rows
    prows = []
    for p in data["projects"]:
        ms = sorted(p["models"].items(), key=lambda kv: -kv[1]["cost"])
        comp = "".join('<span style="width:{:.2f}%;background:var({})" title="{} {}"></span>'
                       .format(v["cost"] / p["cost"] * 100 if p["cost"] else 0, mvar.get(m, "--accent"),
                               H.escape(display_name(m)), fmt_cost(v["cost"])) for m, v in ms)
        det = []
        for m, v in ms:
            tot = v["total_tokens"] or 1
            stack = ""
            for t, op in TOKEN_TYPES:
                w = v["tokens"].get(t, 0) / tot * 100
                if w > 0:
                    stack += ('<span style="width:{:.2f}%;background:var({});opacity:{}" title="{}: {:,}"></span>'
                              .format(w, mvar.get(m, "--accent"), op, t.replace("_", " "), v["tokens"].get(t, 0)))
            det.append(
                '<div class="mline"><div class="dot" style="background:var({c})"></div>'
                '<div class="nm">{name}<div class="tk">{tok} tok</div></div>'
                '<div class="stack">{stack}</div><div class="c">{cost}</div></div>'
                .format(c=mvar.get(m, "--accent"), name=H.escape(display_name(m)),
                        tok=fmt_tokens(tot), stack=stack, cost=fmt_cost(v["cost"])))
        legend = ('<div class="legend">'
                  '<span class="li"><span class="sw" style="opacity:1"></span>output</span>'
                  '<span class="li"><span class="sw" style="opacity:.75"></span>input</span>'
                  '<span class="li"><span class="sw" style="opacity:.5"></span>cache write</span>'
                  '<span class="li"><span class="sw" style="opacity:.28"></span>cache read</span></div>')
        prows.append(
            '<details class="prow">'
            '<summary class="pmain"><div class="pname"><span class="arw">&#9654;</span>{name}</div>'
            '<div class="ptok">{tok} tok</div><div class="pcost">{cost}</div></summary>'
            '<div class="compbar">{comp}</div>'
            '<div class="detail-in">{det}{legend}</div></details>'
            .format(name=H.escape(p["project"]), tok=fmt_tokens(p["total_tokens"]),
                    cost=fmt_cost(p["cost"]), comp=comp, det="".join(det), legend=legend))

    # rates footer, only for models that appeared
    rate_rows = []
    for m in models_sorted:
        inp, w5, w1, rd, out = rate_row(m)
        star = "" if known_model(m) else ' <span style="color:var(--faint)">(default)</span>'
        rate_rows.append('<div><span class="rn">{}</span> · in ${:g} · cache write ${:g} (5 min) / ${:g} (1 h)'
                         ' · cache read ${:g} · out ${:g}{}</div>'
                         .format(H.escape(display_name(m)), inp, w5, w1, rd, out, star))

    top_name = top["project"] if len(top["project"]) <= 22 else top["project"][:21] + "…"

    return (TEMPLATE
            .replace("__CSSVARS_LIGHT__", "\n".join(css_light))
            .replace("__CSSVARS_DARK__", "\n".join(css_dark))
            .replace("__RANGE__", day_keys[0] + " &rarr; " + day_keys[-1])
            .replace("__DAYSN__", str(days))
            .replace("__NRESP__", "{:,}".format(data["responses"]))
            .replace("__KCOST__", fmt_cost(grand_cost))
            .replace("__KTOK__", fmt_tokens(grand_tok))
            .replace("__KTOKSUB__", "{:,} total".format(grand_tok))
            .replace("__KDAYS__", str(len(day_keys)))
            .replace("__KDAYSSUB__", "peak {} · {}".format(peak[5:], fmt_cost(data["by_day"][peak])))
            .replace("__KTOP__", H.escape(top_name))
            .replace("__KTOPSUB__", "{} · {}% of spend".format(fmt_cost(top["cost"]),
                                                              round(top["cost"] / grand_cost * 100)))
            .replace("__CHART__", "\n".join(bars))
            .replace("__MODELS__", "\n".join(mrows))
            .replace("__PROJECTS__", "\n".join(prows))
            .replace("__RATES__", "\n".join(rate_rows)))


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
