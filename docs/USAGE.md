# Setup and usage

> Moved from the top-level README to keep it short.

## Quickstart

Needs Python 3.12+ and the `claude` CLI (Claude Code) logged in to your Claude account (no API key is used; `ANTHROPIC_API_KEY` is removed from the agents' environment).

```bash
make install                       # .venv + pip install -e ".[dev]"  (or: python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]")
cp config/watchlist.example.yaml config/watchlist.yaml     # then edit it, or: .venv/bin/recallwatch add

.venv/bin/recallwatch              # check the last 90 days (only new or updated recalls go to Claude)
.venv/bin/recallwatch --dry-run    # download and build the recall list only; no agents
.venv/bin/recallwatch list         # your watchlist and the items found in receipts
.venv/bin/recallwatch dismiss HC-83033 [item-1a2b3c4d]    # dealt with it: stop showing it under "Still open"
make check                         # lint (ruff), types (mypy), offline tests: the same checks CI runs
make eval                          # live matching eval with Sonnet (uses Claude); `make help` lists every target
```

The report goes to `output/<run time>.md` and `output/latest.md`, and the terminal prints a one-line summary (e.g. "🔴 Urgent recall: <item>"). A match stays under **📌 Still open** on later reports until you dismiss it, and comes back if the recall is updated.

## The watchlist

```yaml
household:
  province: "BC"            # flags food recalls sold only in other provinces
  kids_under_3: false       # lets the risk-analyst raise infant-product severity
watch_categories: [infant products, car seats, toys]   # free text: serious recalls here go under "Worth knowing"
items:
  - {category: car_seat, brand: Britax, product: B-Safe Gen2 infant car seat, bought: 2022}
  - {category: appliance, brand: Instant Pot, product: Duo 7-in-1 pressure cooker, model: IP-DUO60}
  - {category: vehicle, make: Honda, model: CR-V, year: 2021}
```

Adding a UPC, model or lot number lets a match be **confirmed** instead of "check your label".

## Receipts (e.g. Instacart screenshots)

Put each purchase's screenshots in a folder named with its date: `receipts/2026-11-20/`, `receipts/2026-11-27 costco/`. On the next run the **receipt-reader** agent reads each new folder once (all images together, so overlapping screenshots list an item once) and saves only product, size, category, store and date. Items expire by category (food ~6 months, health products ~2 years, others never). `recallwatch promote <id>` copies one into your watchlist; `--no-receipts` skips them for a run.

## Settings (`config/pipeline.toml`)

The 90-day window, page pacing, per-session budget and timeout, the tripwire switch, the worth-knowing limit, receipt expiry and lookback, and how long run folders are kept. Each agent's model is the `model:` line in `.claude/agents/<agent>.md`. `RECALLWATCH_HOME` moves `data/`, `runs/` and `output/` elsewhere.
