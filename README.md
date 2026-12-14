<div align="center">

# claude-usage-report

**A local token & cost dashboard for [Claude Code](https://claude.com/claude-code) — spend by day, model, and project, from the logs already on your machine.**

[![License: MIT](https://img.shields.io/badge/License-MIT-3f5147.svg)](LICENSE)
[![Python 3.7+](https://img.shields.io/badge/python-3.7%2B-8c4820.svg)](claude_usage.py)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-5e5240.svg)](claude_usage.py)
[![Platform: macOS · Linux · Windows](https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux%20%C2%B7%20Windows-716a56.svg)](#requirements)
[![Made for Claude Code](https://img.shields.io/badge/made%20for-Claude%20Code-495b6c.svg)](https://claude.com/claude-code)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/preview-dark.png">
  <img alt="claude-usage-report dashboard preview (sample data)" src="assets/preview-light.png">
</picture>

</div>

Claude Code keeps a transcript of every session under `~/.claude/projects/`, with token usage baked into each model response. This tool reads those transcripts, aggregates a trailing window, applies published per-model list prices, and writes one self-contained HTML dashboard — then opens it in your browser.

```
$ python3 claude_usage.py
Scanning /Users/you/.claude/projects (last 30 days)...
  3,421 model responses · 268.0M tokens · est. $279.20
Report written to /Users/you/claude-usage-report/claude-usage-report.html
```

One script, no dependencies, no network calls. Nothing leaves your machine.

## Features

- **Estimated spend** — headline total for the window, plus cost by day with peak-day callout
- **Cost by model** — every model that ran, with token volume, dollar share, and share bars
- **Cost by project** — ranked rows; click any row to expand a per-model breakdown with a stacked bar of where the tokens went (output / input / cache write / cache read)
- **Honest methodology** — the rate table and cache multipliers used are printed in the report footer, and the page is labeled as an estimate, not a bill
- **Auto / Light / Dark** — a theme switch in the header that defaults to your OS, built in pure CSS (`:has()` + hidden radios) so it stays zero-JavaScript
- **Accessible** — semantic landmarks and WCAG AA contrast in both themes; scores 100 on Lighthouse accessibility
- **Renders anywhere, forever** — the report is fully static HTML (zero JavaScript, native `<details>` expanders) with inline CSS and no external assets

> [!NOTE]
> Everything is computed from the JSONL transcripts Claude Code already writes — no daemon, no API calls, no telemetry. Responses are de-duplicated by message ID, so streamed and retried events aren't double-counted.

## Installation

**One-liner** — fetch the script and run it:

```bash
curl -fsSL https://raw.githubusercontent.com/ClearMountainDigital/claude-usage-report/main/claude_usage.py -o claude_usage.py && python3 claude_usage.py
```

**Clone and run:**

```bash
git clone https://github.com/ClearMountainDigital/claude-usage-report.git
cd claude-usage-report
python3 claude_usage.py
```

**Manual:** download [`claude_usage.py`](claude_usage.py), put it anywhere, run `python3 claude_usage.py`.

On Windows, use `py -3 claude_usage.py` if `python3` isn't on your PATH.

## Requirements

| Need | Why | Install |
|---|---|---|
| Python 3.7+ | Runs the script (stdlib only) | Preinstalled on macOS/Linux · [python.org](https://python.org) on Windows |
| Claude Code with local history | The data source (`~/.claude/projects/**/*.jsonl`) | Already there if you've used Claude Code |
| Any browser | Views the generated report | — |

No pip packages, no `jq`, no Node.

## Anatomy

| Section | What it shows |
|---|---|
| **KPI row** | Estimated spend, total tokens, active days (with peak day), top project by cost |
| **Estimated cost by day** | Bar chart across the window; labels thin out automatically on wide windows |
| **Cost by model** | Per-model cost, token volume, and percent of total spend |
| **Cost by project** | Ranked, expandable rows — each opens into per-model lines with a stacked token-type bar and legend |
| **Methodology & rates** | The exact $/1M rates applied, cache multipliers, and de-duplication notes |

## Options

| Flag | Default | Purpose |
|---|---|---|
| `--days N` | `30` | Trailing window size |
| `--out PATH` | `./claude-usage-report.html` | Where to write the report |
| `--no-open` | off | Don't launch the browser after writing |
| `--claude-dir PATH` | `~/.claude/projects` | Non-standard Claude Code data location |

## Palette

**Palette — [MountainLabs.ai](https://mountainlabs.ai)**

The report uses the MountainLabs brand system: forest, stone, and slate identity hues on a warm base, with **amber** as the spend accent. Model series colors are assigned in cost order, darkened on the light theme and brightened on the dark theme so both stay legible (the same swatches the [MountainLabs statusline](https://github.com/ClearMountainDigital/mountainlabs-statusline) uses).

| Role | Light | Dark |
|---|---|---|
| Background | `#F2EEE4` stone paper | `#26140A` base |
| Ink | `#26140A` | `#F2F2F2` |
| Spend accent · amber | `#866320` | `#D0AA68` |
| Series · forest / sage | `#3F5147` | `#96C8A5` |
| Series · slate / sky | `#495B6C` | `#96B4CD` |
| Series · rust | `#A4561F` | `#E28A4A` |
| Series · amber | `#8C6A25` | `#D0AA68` |
| Series · red | `#9C423C` | `#EE6C64` |
| Series · stone | `#716A56` | `#A89E88` |

## Updating prices

Rates change. They live in one dict at the top of [`claude_usage.py`](claude_usage.py), in dollars per 1M tokens, with the last-checked date in the comment:

```python
RATES = {
    # (input, 5-min cache write, 1-hour cache write, cache read, output)
    "claude-opus-5-5":   (4.0, 5.0,  8.0,  0.20, 20.0),
    "claude-fable-5-2":  (8.0, 10.0, 16.0, 0.20, 40.0),
    "claude-sonnet-5-5": (2.0, 2.50, 4.0,  0.10, 10.0),
    # ...
}
```

Each row copies all five prices from the [published price list](https://platform.claude.com/docs/en/about-claude/pricing), because cache reads are not one multiplier: 0.025× input on Fable 5.1–5.2, 0.05× on Opus 5.5 and Sonnet 5.5, 0.1× on the rest. Claude Code writes both 5-minute and 1-hour cache entries; the logs say which, and each is priced at its own rate (1.25× and 2× input).

Every reply is priced on its own, so these per-request prices also apply:

- **Fast mode** (`speed: "fast"` in the log) uses the fast-mode input and output prices, with the cache ratios on top.
- **US-only processing** (`inference_geo: "us"`) costs 1.1× on every token type.
- **Claude Haiku 5.5** charges its higher prices when a request's prompt is over 100,000 tokens.

Web search fees ($10 per 1,000 searches) are not included. Models missing from the table are priced as Opus 5.5 and marked `(default)` in the report footer — add a row when a new model ships. Dated snapshot ids (`claude-haiku-4-5-20251001`) match their base row.

> [!TIP]
> Cache reads usually dominate raw token volume (Claude Code re-feeds conversation context from the prompt cache every turn) but are the cheapest component by far. If your headline token count looks enormous next to the dollar figure, that's why.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No Claude Code logs found at ...` | Claude Code stores data elsewhere on your machine — pass `--claude-dir /path/to/.claude/projects` |
| `No usage found in the last N days` | Fresh install or long idle stretch — widen the window with `--days 90` |
| `python3: command not found` (Windows) | Use `py -3 claude_usage.py` |
| Numbers don't match my Anthropic invoice | Expected — this is list-price math over local logs. Plans, credits, and batch discounts aren't visible locally. Official numbers: [console.anthropic.com](https://console.anthropic.com) |
| A model shows `(default)` in the footer | It's missing from `RATES` — add its prices to the dict |
| Report shows fewer active days than expected | Only days with logged usage appear; the chart doesn't pad empty days |

## How it works

Claude Code appends a JSON line per event to `~/.claude/projects/<project>/<session>.jsonl`. Each assistant message carries a `usage` object with `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, and `cache_read_input_tokens`. The script walks every transcript, keeps events inside the window, de-duplicates by `(message id, output tokens)` so streamed chunks and retries count once, buckets by local calendar day, and multiplies by the rate table. Project folder names are made readable by stripping your home directory and whatever path prefix all your projects share.

The report is generated as plain HTML with inline CSS — no JavaScript, no external assets — so it renders identically in any browser, email, or archive, and can't break when a CDN or script policy changes. Even the Auto / Light / Dark theme switch is pure CSS (hidden radio inputs plus the `:has()` selector), so theming needs no script either.

The preview images above are generated from **sample data** by [`assets/make_preview.py`](assets/make_preview.py); your report will show your own projects.

## Uninstall

```bash
# it's just files — remove the folder and any reports you generated
rm -rf claude-usage-report/
```

<div align="center">

**[MountainLabs.ai](https://mountainlabs.ai)** · [MIT](LICENSE)

</div>
