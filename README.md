<div align="center">

# claude-usage-report

**See how you use [Claude Code](https://claude.com/claude-code) and what it costs, by day, by model and by project, plus plain advice on what to change. It all comes from the logs already on your computer.**

[![License: MIT](https://img.shields.io/badge/License-MIT-3f5147.svg)](LICENSE)
[![Python 3.7+](https://img.shields.io/badge/python-3.7%2B-8c4820.svg)](claude_usage.py)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-5e5240.svg)](claude_usage.py)
[![Platform: macOS · Linux · Windows](https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux%20%C2%B7%20Windows-716a56.svg)](#what-you-need)
[![Made for Claude Code](https://img.shields.io/badge/made%20for-Claude%20Code-495b6c.svg)](https://claude.com/claude-code)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/preview-dark.png">
  <img alt="A preview of the usage report, made from sample data" src="assets/preview-light.png">
</picture>

</div>

Claude Code keeps a log of every session in `~/.claude/projects/`, and each reply from Claude in that log says how many tokens it used. This tool reads those logs, adds up the last 30 finished days (or however many you choose), prices each reply at Anthropic's published prices, and saves one web page you can open in any browser. It opens the page for you when it's done.

```
$ python3 claude_usage.py
Reading Claude Code logs in /Users/you/.claude/projects (last 30 days)...
  3,992 replies · 511.4M tokens · about $355.27
Report saved to /Users/you/claude-usage-report/claude-usage-report.html
```

It's one script with nothing to install, and it never goes online. Nothing leaves your computer.

## What's New in v1.2.0

**Advice made from your own numbers.** The report ends with a short list of things to change. Each one is there because something in *your* use set it off, and each shows the numbers behind it, why it matters and what to do. The ones that would make the biggest difference come first.

<div align="center">
  <img alt="The What to Change section, showing advice with the numbers behind it (sample data)" src="assets/preview-review.png">
</div>

It isn't a fixed checklist. The report runs ten checks against your own use: whether a cheaper model could do the same work, how much more replies cost late in a long session, how well caching is working, fast mode, subagents (helpers Claude starts for side tasks), effort settings, whether one project is most of your use, busy days, how much goes on re-reading, and how close you are to your limits. Most people see three to six. If your numbers can't back up a piece of advice, the report leaves it out instead of guessing, so a short list is good news, not a fault. Things you're already doing well go in their own **Already Going Well** list.

**It knows if you're on a subscription, and shows your limits first.** On a Claude plan you've already paid a flat fee, so the dollar figures aren't a bill. They show how fast you're using your limits. So the report starts with those: your real 5-hour and 7-day limit use when Claude Code has saved it on your computer, and always the same two periods worked out from your logs (the last 5 hours, your busiest 5 hours, the last 7 days and your busiest 7 days) at API prices. On a subscription, cost labels read **Cost at API prices**. If you pay through the API, the report says so, and the dollars mean what they say.

**Prices for every reply, from the published list.** Each reply is priced at its own model's five published prices. Saving to the cache for 5 minutes and for 1 hour are priced separately, and so are fast mode, US-only processing, long Haiku 5.5 prompts and web search ($10 per 1,000 searches).

**A new look.** The page uses the TypeUI Enterprise design system (an 8px grid, proper tables, cards you can open and close, colour-coded labels and number cards) in the MountainLabs colours. We measured every text colour against its background, and all of them meet the WCAG AA contrast level in both light and dark mode. The page works on anything from a phone to a wide screen.

**Quick answers.** Short answers to the questions the numbers raise: what a token is, why re-reading from the cache is most of the total, what a subagent is, and what actually lowers your use.

**And the rest of the report, rebuilt.** A headline that tells you which way your costs are going, a day-by-day chart with a 7-day average, the four kinds of tokens shown by count and by cost, what each model really costs for every 1,000 tokens it writes, projects grouped by the folder they live in, an hour-by-day grid, and which model you used each week.

## What It Shows

- **Total cost** for the period, what a month would cost at your current rate, how much caching saved, and how much went on re-reading
- **What to change**: advice made from your own use, with the numbers behind it
- **Your plan**: whether you're on a subscription or paying through the API, and on a subscription, your 5-hour and 7-day limit periods
- **Cost by model**: each model's share, plus what you really pay for every 1,000 tokens it writes (price lists don't show this)
- **Cost by project**: projects matched back to their real folders and grouped by the folder they share. Open one to see its folders and how its tokens split.
- **When and which model**: an hour-by-day grid, and each week's mix of models, so you can see if pricier models are creeping in
- **How we worked it out**: the prices we used are printed at the bottom, and the page says clearly that it's an estimate, not a bill
- **Auto, Light and Dark**: a switch at the top that follows your computer's setting by default. It's done in plain CSS, so the page still has no JavaScript.
- **Easy to read for everyone**: clear headings, real table headings, a visible outline on whatever you're using the keyboard on, and WCAG AA contrast measured in both themes. Colour is never the only clue.
- **Works anywhere, for good**: one plain web page with no JavaScript and nothing loaded from the internet

> [!NOTE]
> Everything comes from the log files Claude Code already writes. Nothing runs in the background, nothing calls an API and nothing is sent anywhere. Each reply is counted once, even if it shows up more than once in a log.

## Privacy

People share this report, so it's made to be safe to share.

To find out how you pay, the report reads just two things from Claude Code's settings file (`~/.claude.json`, or the one in `CLAUDE_CONFIG_DIR` if you've set it): your **billing type** (subscription or API) and the **limit percentages** Claude Code saves there. It never reads or writes your email address, account or organisation IDs, organisation name, display name, user ID or computer ID, and none of them end up in the page. Your user name doesn't either: your home folder, and any home folder in the usual places in logs copied from another computer (`/Users/<name>`, `/home/<name>`, `C:\Users\<name>` and `/root`), shows as `~`, and a project whose folder can't be found shows as "Folder 1", "Folder 2" and so on. If the settings file is missing or can't be read, the report says it doesn't know how you pay and carries on. If you point the report at logs copied from somewhere else, it only reads the settings file that came with them, never this computer's.

Project names come from the folder names on your computer, so they *are* in the report. Have a quick look before you post one publicly.

## Install

**In one line**: download the script and run it:

```bash
curl -fsSL https://raw.githubusercontent.com/ClearMountainDigital/claude-usage-report/main/claude_usage.py -o claude_usage.py && python3 claude_usage.py
```

**Or copy the whole project:**

```bash
git clone https://github.com/ClearMountainDigital/claude-usage-report.git
cd claude-usage-report
python3 claude_usage.py
```

**Or by hand:** download [`claude_usage.py`](claude_usage.py), put it anywhere, and run `python3 claude_usage.py`.

On Windows, use `py -3 claude_usage.py` if `python3` isn't found.

## What You Need

| You need | Why | Where to get it |
|---|---|---|
| Python 3.7 or newer | It runs the script (nothing else to install) | Already on macOS and Linux · [python.org](https://python.org) on Windows |
| Claude Code, used on this computer | Its logs are where the numbers come from (`~/.claude/projects/**/*.jsonl`) | Already there if you've used Claude Code |
| Any web browser | To open the report | — |

No pip packages, no `jq`, no Node.

## What's on the Page

| Section | What it shows |
|---|---|
| **Your plan** | Whether you're on a subscription or the API. On a subscription: your real limit use if it's saved, plus your 5-hour and 7-day periods worked out from your logs |
| **01 · The Big Picture** | Which way your costs are going, where you're heading if every day looks like your last 7, and number cards for the total, a month at this rate, the caching saving and re-reading |
| **02 · Day by Day** | Every day in the period up to yesterday, quiet days included, with a 7-day average line |
| **03 · What You're Paying For** | The four kinds of tokens by count, then by cost. The difference between the two is the point. |
| **04 · Cost by Model** | Each model's share, and what you really pay for every 1,000 tokens it writes, re-reading included |
| **05 · Projects** | Projects grouped by the folder they live in. Open one to see its folders and how its tokens split. |
| **06 · When and Which Model** | An hour-by-day grid, and each week's mix of models |
| **07 · What to Change** | Advice with the numbers behind it, why it matters and what to do, plus Quick Answers |
| **Bottom of the page** | The exact prices we used, and how we counted |

## Options

| Option | Normally | What it does |
|---|---|---|
| `--days N` | `30` | How many finished days to look back. The period ends with yesterday: today isn't over, so it counts only in the 5-hour and 7-day limit figures. When only today has use (your first day, say), the report shows today so far |
| `--out PATH` | `./claude-usage-report.html` | Where to save the report |
| `--no-open` | off | Don't open the report in a browser |
| `--claude-dir PATH` | `~/.claude/projects` (or `projects` in `CLAUDE_CONFIG_DIR`) | Use this if Claude Code keeps its logs somewhere else. `~/.claude` works too |

## Look and Colours

**Colours by [MountainLabs.ai](https://mountainlabs.ai)**

The layout, type and parts of the page follow the TypeUI **Enterprise** design system. The colours are the MountainLabs brand: forest, stone and slate on a warm background, with **amber** for costs. Each model gets its colour in order of cost. Colours are a little darker in light mode and a little brighter in dark mode, so both are easy to read. They're the same colours the [MountainLabs statusline](https://github.com/ClearMountainDigital/mountainlabs-statusline) uses.

| Used for | Light | Dark |
|---|---|---|
| Background | `#F2EEE4` stone paper | `#26140A` base |
| Card | `#FBF9F4` | `#301D0E` |
| Heading text | `#26140A` | `#F4F1EA` |
| Body text | `#5D564A` | `#C9BCA4` |
| Brand · forest / sage | `#3F5147` | `#96C8A5` |
| Costs · amber | `#866320` | `#D0AA68` |
| Model colour · forest / sage | `#3F5147` | `#96C8A5` |
| Model colour · slate / sky | `#495B6C` | `#96B4CD` |
| Model colour · rust | `#A4561F` | `#E28A4A` |
| Model colour · amber | `#8C6A25` | `#D0AA68` |
| Model colour · red | `#9C423C` | `#EE6C64` |
| Model colour · stone | `#716A56` | `#A89E88` |

## Updating Prices

Prices change. They're all in one list near the top of [`claude_usage.py`](claude_usage.py), in dollars per million tokens, with the date they were last checked:

```python
RATES = {
    # (input, 5-min cache write, 1-hour cache write, cache read, output)
    "claude-opus-5-5":   (4.0, 5.0,  8.0,  0.20, 20.0),
    "claude-fable-5-2":  (8.0, 10.0, 16.0, 0.20, 40.0),
    "claude-sonnet-5-5": (2.0, 2.50, 4.0,  0.10, 10.0),
    # ...
}
```

Each row copies all five prices from the [published price list](https://platform.claude.com/docs/en/about-claude/pricing). That's because re-reading from the cache isn't priced the same way for every model: it's 0.025× the input price on Fable 5.1 and 5.2, 0.05× on Opus 5.5 and Sonnet 5.5, and 0.1× on the rest. Claude Code saves to the cache for both 5 minutes and 1 hour. The logs say which, and each is priced on its own (1.25× and 2× the input price).

Every reply is priced on its own, so these prices apply only to the replies they cover:

- **Fast mode** (`speed: "fast"` in the log) uses the fast-mode input and output prices, with the cache prices worked out from those.
- **US-only processing** (`inference_geo: "us"`) costs 1.1× on every kind of token.
- **Claude Haiku 5.5** has higher prices when one request's prompt is over 100,000 tokens.

Web search costs $10 per 1,000 searches, using the count each reply records. A model that isn't in the list is priced as Opus 5.5 and marked `(default)` at the bottom of the report, so add a row when a new model comes out. Model names with a date on the end (`claude-haiku-4-5-20251001`) use the row for the name without the date.

> [!TIP]
> Re-reading from the cache is usually most of your tokens, because Claude Code sends the whole conversation again on every reply. It's also by far the cheapest kind. So if your token count looks huge next to the dollar figure, that's why.

## If Something Looks Wrong

| What you see | What to do |
|---|---|
| `We couldn't find any Claude Code logs at ...` | Claude Code keeps its logs somewhere else on your computer. Add `--claude-dir /path/to/.claude/projects` |
| `We didn't find any use in the last N days` | A new install or a long break. Look further back with `--days 90` |
| `python3: command not found` (Windows) | Use `py -3 claude_usage.py` |
| The numbers don't match my Anthropic bill | That's expected. This is published prices applied to your local logs. Plans, credits and batch discounts can't be seen from here. Your real figures are at [console.anthropic.com](https://console.anthropic.com) |
| It says it doesn't know how I pay | `~/.claude.json` is missing or somewhere unusual. Everything apart from the plan box still works |
| There are no limit percentages in the plan box | Recent versions of Claude Code don't save them on your computer. The report works out the same 5-hour and 7-day periods from your logs instead. Type `/usage` in Claude Code to see your real percentages |
| The What to Change list is nearly empty | The report leaves out advice your numbers can't back up. That usually means a short period or a single model. Try `--days 90` |
| A model shows `(default)` at the bottom | It isn't in `RATES` yet. Add its prices to the list |
| A project shows as "Folder 1" under Folders not found | Its logs are very old, and its folder is no longer on this computer, so the report can't tell its real name. It never guesses, because a guess could show a user name |
| Fewer days with use than I expected | Only days with use in the logs count. Quiet days still show in the chart, as empty bars |

## How It Works

Claude Code adds one line to `~/.claude/projects/<project>/<session>.jsonl` for each event. Each reply from Claude includes a `usage` record with `input_tokens`, `output_tokens`, `cache_creation_input_tokens` (split into 5-minute and 1-hour saves under `cache_creation`), `cache_read_input_tokens`, and a web search count under `server_tool_use`. The script reads every log, keeps the replies inside the period, counts each reply once even if it appears more than once, groups them by day in your local time, and prices them.

Alongside the cost, it keeps track of what the advice needs: which model wrote each reply, how far into its session (or its subagent) the reply was, how much Claude had to read, whether it came from a subagent (`isSidechain`), its effort setting, and whether fast mode was on.

Each log line also records the folder Claude Code was working in (`cwd`). Claude Code names each log folder by changing every character in that path that isn't a letter or a number into `-`. The script does the same to each recorded folder, and the one that matches the log folder's name is the project's exact path. It then shows any home folder as `~` and groups projects by the folder they share. Very old logs don't record the folder, so for those it looks for a matching folder that still exists. Subagent logs (in `<session>/subagents/`) count as part of the session that started them.

The report is one plain web page with its styles built in. There's no JavaScript and nothing is loaded from the internet, so it looks the same in any browser or email, and it keeps working years from now. Even the Auto, Light and Dark switch is plain CSS (hidden radio buttons and the `:has()` selector).

The pictures above are made from **sample data** by [`assets/make_preview.py`](assets/make_preview.py), which writes a set of made-up logs and runs the real report on them. Your report will show your own projects.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use only Python's standard library. They check:

- every price rule against worked examples from the published price list
- the 5-hour and 7-day period maths and web search fees
- that each reply is counted once
- that a whole page builds from made-up logs, with no JavaScript and nothing left unfilled

They never read your own logs or settings.

## Uninstall

```bash
# it's just files: delete the folder and any reports you made
rm -rf claude-usage-report/
```

<div align="center">

**[MountainLabs.ai](https://mountainlabs.ai)** · [MIT](LICENSE)

</div>
