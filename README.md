# Recall Watchdog 🇨🇦

A multi-agent tool that checks **Canadian recalls** (Health Canada, CFIA, Transport Canada) against a **watchlist of things your household owns**. It writes a Markdown report with plain-English action steps.

- Runs on **headless Claude Code (`claude -p`)** with your Claude subscription. No API key, no paid data.
- Your watchlist stays on your computer. Recalls are downloaded in bulk and matched locally.
- Code does the facts; agents do the judgment. Every phone number, code and link in the report is checked against the recall.

## Setup

Needs Python 3.12+ and the `claude` CLI logged in to your Claude account.

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e . pytest     # or: uv sync
cp config/watchlist.example.yaml config/watchlist.yaml            # then edit it, or:
.venv/bin/recallwatch add
```

Optional: `brew install terminal-notifier` for click-to-open notifications (otherwise a plain macOS notification is shown).

## Run

```bash
.venv/bin/recallwatch            # check recalls since the last run (first run: 90 days)
.venv/bin/recallwatch --dry-run  # download + prefilter only, no agents
.venv/bin/recallwatch list       # show your watchlist
.venv/bin/python -m pytest       # tests (offline; includes real Instacart screenshots and CFIA recalls)
RECALLWATCH_LIVE=1 .venv/bin/python -m pytest tests/test_live_receipts.py -s   # live receipt-reader test (~$0.09 of plan usage)
```

(With uv, use `uv run recallwatch …` instead.)

### Receipts (e.g. Instacart screenshots)

Put each purchase's screenshots in a folder named with the **purchase date**:

```
receipts/
  2026-11-20/              ← all screenshots from that order (they're read together)
    IMG_0412.PNG
    IMG_0413.PNG
  2026-11-27 costco/       ← anything after the date is just a label
    receipt.heic
```

On the next run, the **receipt-reader** agent reads each new purchase folder once, all images together, so items shown on two overlapping screenshots are listed once. It saves only the products, sizes, categories, store and purchase date (taken from the folder name). There are no fields for your name, address, payment details or order number. The images themselves are sent to Claude to be read. If you add a screenshot to a folder later, that folder is re-read and its items replaced. Loose images at the top of `receipts/` also work; their date is read from the receipt.

Receipt items are kept in a separate list (`data/receipt_items.json`), checked alongside your watchlist and dropped by category: food after ~6 months, medicines/health products after ~2 years, everything else never.

```bash
.venv/bin/recallwatch receipts             # receipt items grouped by purchase date, and how long each is checked
.venv/bin/recallwatch promote item-1a2b3c4d  # copy one into watchlist.yaml (checked forever)
.venv/bin/recallwatch --no-receipts        # skip receipts for a run
```

The report is written to `output/YYYY-MM-DD.md`. Each run's files (recalls, candidate pairs, every agent stage, the agent trace and metrics) are in `runs/YYYY-MM-DD_HHMMSS/`.

## How it works

```
code: download recalls → severity floors → loose prefilter (your item × recall pairs)
  └─ no pairs? → "no matches" report, no Claude usage
claude -p  recall-director (lead)
  ├─ match-judge × N groups, in parallel  → verdict + word-for-word evidence quote
  ├─ risk-analyst                         → severity (never below the code floor) + "worth knowing"
  └─ action-writer                        → what's wrong / is mine affected / what to do (fact-checked)
code: render Markdown → notify
```

Rules enforced in code (agents can't bypass them):
- If code finds your exact model, UPC or lot in a recall, the match is confirmed. An agent's "no match" becomes "check your label".
- Severity can't go below the floor from official fields (CFIA Class 1, health-product Type I, child car seats, and others).
- Phone numbers, links and codes in the report must appear in the recall.
- For medicine recalls, the first step is always to talk to a pharmacist or doctor.
- If a source fails, the report says so, and that window is checked again next run.

See `docs/PLAN.md` for the full design.

_This is a helper, not an official notice. Always check the official recall page._
