#!/usr/bin/env python3
"""Regenerate the README preview images from sample data.

Fabricates a throwaway tree of Claude Code transcripts, runs the real
collector over it, and screenshots the result with headless Chrome:

    python3 assets/make_preview.py
    # -> assets/demo.html (gitignored), assets/preview-light.png, assets/preview-dark.png

Going through `collect()` rather than hand-building the aggregate dict keeps
the preview honest: the review engine, heatmap and drift chart all fire off
the same code path a real run uses, so a broken check shows up here too.
Nothing reads your own logs or config — see the two patches in `main()`.
"""

import json
import os
import random
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import claude_usage as cu  # noqa: E402

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DAYS = 30
SEED = 11

# encoded project dir -> (workstream, sub-project). The real script derives
# these by resolving folder names back to paths on disk; here they're declared.
PROJECTS = {
    "acme-web": ("Acme", "storefront"),
    "acme-api": ("Acme", "billing-api"),
    "acme-infra": ("Acme", "terraform"),
    "pipeline": ("Data platform", "ingest-pipeline"),
    "pipeline-dbt": ("Data platform", "dbt-models"),
    "mobile": ("Mobile", "ios-app"),
    "tools": ("Internal tools", "deploy-cli"),
    "docs-site": ("Docs", "handbook"),
}

# project -> [(model, weight)]. Weights drive how often each model is picked.
MODEL_MIX = {
    "acme-web": [("claude-opus-5-5", 6), ("claude-sonnet-5-5", 3)],
    "acme-api": [("claude-opus-5-5", 5), ("claude-fable-5-2", 2), ("claude-sonnet-5-5", 2)],
    "acme-infra": [("claude-opus-5-5", 4), ("claude-sonnet-5-5", 3)],
    "pipeline": [("claude-opus-5-5", 4), ("claude-sonnet-5-5", 4)],
    "pipeline-dbt": [("claude-sonnet-5-5", 5), ("claude-haiku-5-5", 2)],
    "mobile": [("claude-sonnet-5-5", 5), ("claude-fable-5-2", 1)],
    "tools": [("claude-opus-5-5", 3), ("claude-haiku-5-5", 2)],
    "docs-site": [("claude-haiku-5-5", 4), ("claude-sonnet-5-5", 1)],
}

PROJECT_WEIGHT = {                      # how much of the fleet each project gets
    "acme-web": 22, "acme-api": 16, "acme-infra": 7,
    "pipeline": 15, "pipeline-dbt": 8,
    "mobile": 12, "tools": 6, "docs-site": 4,
}

SESSIONS = 140
WORK_HOURS = [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 21]
HOUR_WEIGHT = [6, 9, 10, 6, 4, 8, 10, 9, 7, 4, 3, 2]


def pick(rng, pairs):
    """Weighted choice over [(value, weight), ...]."""
    total = sum(w for _, w in pairs)
    n = rng.uniform(0, total)
    for value, w in pairs:
        n -= w
        if n <= 0:
            return value
    return pairs[-1][0]


def session_lines(rng, project, start, index):
    """One fabricated transcript: a run of turns with context growing as it goes."""
    # A few long sessions carry most of the cost, the way real usage does.
    turns = rng.choice([3, 5, 8, 12, 18, 26, 40, 65, 95])
    model = pick(rng, MODEL_MIX[project])
    # Later weeks drift toward the pricier tier, so the drift chart has a story.
    if rng.random() < 0.35 and start.date() > (datetime.now(timezone.utc) - timedelta(days=12)).date():
        model = pick(rng, [(m, w) for m, w in MODEL_MIX[project] if m.startswith(("claude-opus", "claude-fable"))]
                     or MODEL_MIX[project])
    effort = pick(rng, [("medium", 6), ("high", 3), ("low", 2)])
    ctx = rng.randint(18_000, 34_000)   # tokens already in the window at turn 1
    lines = []
    for t in range(turns):
        ts = start + timedelta(minutes=t * rng.uniform(1.5, 6.0))
        out = rng.randint(400, 3_400)
        new_input = rng.randint(300, 2_600)
        # Each turn writes the new material into cache and re-reads everything.
        # Claude Code writes both cache lifetimes; most of it is the 1-hour kind.
        written = new_input + out // 2
        w1h = int(written * rng.uniform(0.6, 0.9))
        usage = {
            "input_tokens": rng.randint(4, 60),
            "output_tokens": out,
            "cache_creation_input_tokens": written,
            "cache_creation": {"ephemeral_1h_input_tokens": w1h,
                               "ephemeral_5m_input_tokens": written - w1h},
            "cache_read_input_tokens": ctx,
            "speed": "standard",
        }
        if rng.random() < 0.03:
            usage["server_tool_use"] = {"web_search_requests": rng.randint(1, 4)}
        ctx += new_input + out
        lines.append({
            "timestamp": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "effort": effort,
            "isSidechain": rng.random() < 0.28,
            "message": {
                "id": "msg_{}_{}_{}".format(project, index, t),
                "model": model,
                "usage": usage,
            },
        })
    return lines


def fabricate(root, rng):
    """Write a tree of transcripts under `root` shaped like ~/.claude/projects."""
    now = datetime.now().astimezone()
    weights = [(p, w) for p, w in PROJECT_WEIGHT.items()]
    per_project = {}
    for i in range(SESSIONS):
        project = pick(rng, weights)
        day = rng.randint(0, DAYS - 2)
        # Weekends are quiet.
        when = now - timedelta(days=day)
        if when.weekday() >= 5 and rng.random() < 0.7:
            continue
        hour = pick(rng, list(zip(WORK_HOURS, HOUR_WEIGHT)))
        start = when.replace(hour=hour, minute=rng.randint(0, 55),
                             second=0, microsecond=0)
        per_project.setdefault(project, []).append(session_lines(rng, project, start, i))

    for project, sessions in per_project.items():
        d = os.path.join(root, project)
        os.makedirs(d, exist_ok=True)
        for n, lines in enumerate(sessions):
            with open(os.path.join(d, "session-{:03d}.jsonl".format(n)),
                      "w", encoding="utf-8") as fh:
                for obj in lines:
                    fh.write(json.dumps(obj) + "\n")


def fake_plan(*_):
    """A plausible subscription so the banner renders without touching your config."""
    return {
        "kind": "subscription",
        "label": "Claude subscription",
        "limits": [
            {"label": "5-hour window", "pct": 31.0, "resets_at": None},
            {"label": "7-day window", "pct": 58.0, "resets_at": None},
        ],
        "limits_age_h": 2.0,
        "extra_usage": None,
    }


def main():
    rng = random.Random(SEED)

    # Two patches, both about keeping real data out of the repo:
    #   1) project names come from PROJECTS, not from folders on this machine
    #   2) the plan banner is fabricated, not read from ~/.claude.json
    cu.group_for = lambda resolved, encoded, base, home_base=None: PROJECTS.get(encoded, ("Other", encoded))
    cu.resolve_project_path = lambda encoded: (None, encoded)
    cu.detect_plan = fake_plan

    tmp = tempfile.mkdtemp(prefix="cur-preview-")
    try:
        fabricate(tmp, rng)
        data = cu.collect(tmp, DAYS)
        if not data:
            sys.exit("sample data produced no usage — check fabricate()")
        html = cu.build_html(data, DAYS)
    finally:
        for dirpath, _, names in os.walk(tmp, topdown=False):
            for n in names:
                os.remove(os.path.join(dirpath, n))
            os.rmdir(dirpath)

    print("  {:,} responses · {} · {}".format(
        data["responses"], cu.fmt_tokens(data["grand_tokens"]),
        cu.fmt_cost(data["grand_cost"])))

    # A third shot framing section 07 on its own: masthead and KPI strip stay
    # (they anchor the numbers the findings cite), the narrative sections go.
    ONLY_REVIEW = ("<style>footer,.plan,.alert,section:not(:has(.finds)):not(:has(.kpis)),"
                   "section:has(.kpis)>.eyebrow,.headline{display:none}"
                   ".kpis{margin-top:0}section{padding-top:24px}</style>")

    # Headless Chrome inherits the OS appearance, so pin each variant by
    # pre-checking the theme radio the page already ships.
    variants = [
        ("demo.html", 'id="t-light"', "preview-light.png", 1500, ""),
        ("demo-dark.html", 'id="t-dark"', "preview-dark.png", 1500, ""),
        ("demo-review.html", 'id="t-light"', "preview-review.png", 1180, ONLY_REVIEW),
    ]
    for name, radio, shot, height, extra in variants:
        doc = html.replace(' id="t-auto" checked', ' id="t-auto"', 1)
        doc = doc.replace(radio, radio + " checked", 1)
        if extra:
            doc = doc.replace("</head>", extra + "</head>", 1)
        path = os.path.join(HERE, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(doc)
        print("wrote", path)
        if not os.path.exists(CHROME):
            continue
        out = os.path.join(HERE, shot)
        subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
             "--force-device-scale-factor=2",
             "--window-size=1120,{}".format(height), "--screenshot=" + out,
             "file://" + path],
            check=True, capture_output=True)
        print("wrote", out)

    if not os.path.exists(CHROME):
        sys.exit("Chrome not found — open assets/demo.html and screenshot manually.")


if __name__ == "__main__":
    main()
