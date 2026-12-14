<div align="center">

# claude-usage-report

**A local token & cost dashboard for [Claude Code](https://claude.com/claude-code) — spend by day, model, and project, plus a plain-language review of what to change, from the logs already on your machine.**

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
  3,992 model responses · 511.4M tokens · est. $355.27
Report written to /Users/you/claude-usage-report/claude-usage-report.html
```

One script, no dependencies, no network calls. Nothing leaves your machine.

## What's new in v1.2.0

**A review of your usage, generated from your own numbers.** The report ends with ranked findings — each one fired because something in *your* data crossed a threshold, and each carries the evidence that set it off, why it matters, and what to do about it.

<div align="center">
  <img alt="The review section, showing generated findings with evidence and actions (sample data)" src="assets/preview-review.png">
</div>

Nothing is a fixed checklist. The engine runs ten checks against the shape of your own distribution — model tier vs. context size, how cost scales with session depth, cache hit ratio, fast-mode share, subagent share, reasoning effort mix, workstream concentration, day-to-day burstiness, context tax, and limit headroom. Most runs surface three to six. A check that can't support a claim from your data stays silent rather than guessing, so a quiet report is a real signal, not a broken one. Findings you're already doing well land in a separate **Already in good shape** list.

**It knows whether you're on a subscription, and leads with your limits.** If you're on a Claude plan, dollars aren't a bill — you already paid a flat fee, and the number really tells you how fast you're consuming your limits. So the report opens with them: your **actual** 5-hour and 7-day limit use when Claude Code has it stored locally, and always the same two windows measured from your logs — the last 5 hours, your heaviest 5 hours, the last 7 days and your heaviest 7 days, in API-equivalent dollars. On a subscription every "spend" label reads **API-equivalent spend**. On API billing the report says so instead, and the dollars mean what they say.

**Prices per reply, from the published list.** Each reply is priced at its own model's five published prices, with 5-minute and 1-hour cache writes priced separately, plus fast mode, US-only processing, long Haiku 5.5 prompts and web search fees ($10 per 1,000 searches).

**A plain-language primer.** Collapsible answers to the questions the numbers raise — why cache reads dominate the token count, what "context tax" means, why a long session costs more per turn than a short one. Useful whether this is your first report or your fiftieth.

**A new look.** The page follows the TypeUI Enterprise design system — an 8px grid, real tables, card accordions, severity badges and stat cards — in the MountainLabs colours. Every text colour is measured at WCAG AA contrast in both themes, and the layout holds from a phone to a wide screen.

**And a rebuilt report around it** — a written headline that reads your trend rather than restating the total, a cadence chart with a trailing mean, token anatomy weighted by volume *and* by dollars, per-model all-in cost per 1K tokens of output, projects folded into the folder tree they came from, an hour × weekday heatmap, and a model-mix drift chart.

## Features

- **Estimated spend** — headline total for the window, monthly pace from the trailing 7-day rate, cache savings, and context tax
- **Usage review** — ranked, evidence-carrying findings generated from your own distribution, not a static checklist
- **Plan awareness** — detects subscription vs. API billing; on a subscription it leads with your 5-hour and 7-day limit windows
- **Cost by model** — share of spend plus all-in dollars per 1K tokens of actual output, which list prices hide
- **Cost by workstream** — projects resolved back to their real folder paths and grouped by the tree they live in; expand for session paths and per-token-type splits
- **Rhythm & drift** — hour × weekday heatmap, and weekly model mix so tier creep is visible
- **Honest methodology** — the rate table and cache multipliers are printed in the footer, and the page is labeled an estimate, not a bill
- **Auto / Light / Dark** — a theme switch in the header that defaults to your OS, built in pure CSS (`:has()` + hidden radios) so it stays zero-JavaScript
- **Accessible** — landmarks, labelled sections, real table headers, visible focus rings, and WCAG AA contrast measured in both themes; colour is never the only cue
- **Renders anywhere, forever** — fully static HTML (zero JavaScript, native `<details>` expanders) with inline CSS and no external assets

> [!NOTE]
> Everything is computed from the JSONL transcripts Claude Code already writes — no daemon, no API calls, no telemetry. Responses are de-duplicated by message ID, so streamed and retried events aren't double-counted.

## Privacy

The report is a file people share, so it's built to be shareable.

Plan detection reads exactly two things from `~/.claude.json`: the **billing type** (`subscription` / `api`) and the **limit utilization percentages** Claude Code caches there. It never reads or writes your email address, account UUID, organization UUID or name, display name, user ID, or machine ID — and the generated HTML contains none of them. If the file is missing or unreadable, the report says billing is unknown and carries on.

Project names come from folder paths on your machine, so they *are* in the report. Skim before you post one publicly.

## Installation

**One-liner** — fetch the stable script and run it:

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
| **Plan banner** | Subscription or API billing; on a subscription, real limit use when stored, plus your 5-hour and 7-day windows measured from the logs |
| **01 · The headline** | A written read of the window's trend, a pace card projecting the trailing 7-day rate forward, and stat cards for spend, monthly pace, dollars avoided by caching and context tax |
| **02 · Cadence** | Every calendar day in the window including quiet ones, with a trailing 7-day mean line |
| **03 · Anatomy of the bill** | The four token types weighted by volume, then by dollars — the gap between the bars is the point |
| **04 · Model economics** | Share of spend, and all-in dollars per 1K tokens of real output with context overhead included |
| **05 · Projects** | Workstreams folded into the folder tree they came from; expand for session paths and token splits |
| **06 · Rhythm & drift** | Hour × weekday heatmap, and weekly model mix so tier creep shows up |
| **07 · Review** | Ranked findings with evidence, reasoning and actions — plus a plain-language primer |
| **Footer** | The exact $/1M rates applied, cache multipliers, de-duplication and privacy notes |

## Options

| Flag | Default | Purpose |
|---|---|---|
| `--days N` | `30` | Trailing window size |
| `--out PATH` | `./claude-usage-report.html` | Where to write the report |
| `--no-open` | off | Don't launch the browser after writing |
| `--claude-dir PATH` | `~/.claude/projects` | Non-standard Claude Code data location |

## Palette

**Palette — [MountainLabs.ai](https://mountainlabs.ai)**

Layout, type and components follow the TypeUI **Enterprise** design system; the colours are the MountainLabs brand system: forest, stone, and slate identity hues on a warm base, with **amber** as the spend accent. Model series colors are assigned in cost order, darkened on the light theme and brightened on the dark theme so both stay legible (the same swatches the [MountainLabs statusline](https://github.com/ClearMountainDigital/mountainlabs-statusline) uses).

| Role | Light | Dark |
|---|---|---|
| Background | `#F2EEE4` stone paper | `#26140A` base |
| Card | `#FBF9F4` | `#301D0E` |
| Heading text | `#26140A` | `#F4F1EA` |
| Body text | `#5D564A` | `#C9BCA4` |
| Brand · forest / sage | `#3F5147` | `#96C8A5` |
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

Web search is billed at $10 per 1,000 searches, from the count each reply records. Models missing from the table are priced as Opus 5.5 and marked `(default)` in the report footer — add a row when a new model ships. Dated snapshot ids (`claude-haiku-4-5-20251001`) match their base row.

> [!TIP]
> Cache reads usually dominate raw token volume (Claude Code re-feeds conversation context from the prompt cache every turn) but are the cheapest component by far. If your headline token count looks enormous next to the dollar figure, that's why.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No Claude Code logs found at ...` | Claude Code stores data elsewhere on your machine — pass `--claude-dir /path/to/.claude/projects` |
| `No usage found in the last N days` | Fresh install or long idle stretch — widen the window with `--days 90` |
| `python3: command not found` (Windows) | Use `py -3 claude_usage.py` |
| Numbers don't match my Anthropic invoice | Expected — this is list-price math over local logs. Plans, credits, and batch discounts aren't visible locally. Official numbers: [console.anthropic.com](https://console.anthropic.com) |
| Billing shows "Unknown" | `~/.claude.json` is missing or in a non-standard location. Everything except the plan banner still works |
| No limit percentages in the banner | Current Claude Code versions don't store them on disk. The banner measures the same 5-hour and 7-day windows from your logs instead; run `/usage` in Claude Code for the real percentages |
| The review section is nearly empty | Checks stay silent when your data can't support a claim — usually a short window or a single model. Try `--days 90` |
| A model shows `(default)` in the footer | It's missing from `RATES` — add its prices to the dict |
| A project is grouped somewhere odd | Folder names are recovered from Claude Code's flattened directory names, which is lossy. Please open an issue with the folder name |
| Report shows fewer active days than expected | Only days with logged usage count as active; quiet days still appear in the chart, as empty bars |

## How it works

Claude Code appends a JSON line per event to `~/.claude/projects/<project>/<session>.jsonl`. Each assistant message carries a `usage` object with `input_tokens`, `output_tokens`, `cache_creation_input_tokens` (split into 5-minute and 1-hour writes under `cache_creation`), `cache_read_input_tokens`, and a web search count under `server_tool_use`. The script walks every transcript, keeps events inside the window, de-duplicates by `(message id, output tokens)` so streamed chunks and retries count once, buckets by local calendar day, and multiplies by the rate table.

Alongside the money it tracks the signals the review engine needs: which model ran each turn, how deep into its session that turn was, how much context it carried, whether it was a subagent turn (`isSidechain`), its reasoning effort, and whether fast mode was on. Those feed the checks in section 07.

Project folder names are flattened by Claude Code — every non-alphanumeric character becomes `-`, which is lossy. The script recovers real paths by matching candidates against directories that actually exist on your machine, then groups projects by the folder tree they share.

The report is generated as plain HTML with inline CSS — no JavaScript, no external assets — so it renders identically in any browser, email, or archive, and can't break when a CDN or script policy changes. Even the Auto / Light / Dark theme switch is pure CSS (hidden radio inputs plus the `:has()` selector), so theming needs no script either.

The preview images above are generated from **sample data** by [`assets/make_preview.py`](assets/make_preview.py), which fabricates a throwaway transcript tree and runs the real collector over it. Your report will show your own projects.

## Tests

```bash
python3 -m unittest discover -s tests
```

Standard library only. The tests check each price rule against worked examples from the published price list, the 5-hour and 7-day window maths, web search fees, de-duplication, and that a full page builds from a made-up log with no JavaScript and nothing left unfilled. They never read your own logs or config.

## Uninstall

```bash
# it's just files — remove the folder and any reports you generated
rm -rf claude-usage-report/
```

<div align="center">

**[MountainLabs.ai](https://mountainlabs.ai)** · [MIT](LICENSE)

</div>
