# Recall Watchdog 🇨🇦

A multi-agent tool that checks **Canadian recalls** (Health Canada, CFIA, Transport Canada) against a **watchlist of things your household owns**. It writes a Markdown report with plain-English action steps.

- Runs on **headless Claude Code (`claude -p`)** with your Claude subscription. No API key, no paid data.
- Recalls are downloaded in bulk, so the government never sees what you own. Matching is done by Claude (Sonnet) in **one `claude -p` call** that compares every item with every recall.
- Code does the facts; agents do the judgment. Every match must quote the recall word for word, and every phone number, code and link in the report is checked against the recall.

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
.venv/bin/recallwatch --dry-run  # download + build the recall list only, no agents
.venv/bin/recallwatch list       # show your watchlist
.venv/bin/recallwatch open       # matches reported earlier that you haven't dismissed
.venv/bin/recallwatch dismiss HC-83033 [item-1a2b3c4d]   # dealt with it: stop showing it under "Still open"
.venv/bin/recallwatch clean --days 180                   # delete old run folders and cached pages (reports are kept)
.venv/bin/python -m pytest       # tests (offline, no Claude usage; includes real Instacart screenshots and CFIA recalls)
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

Each run writes its own report, `output/YYYY-MM-DD_HHMMSS.md`, and a copy at `output/latest.md`, so a second run on the same day never replaces an earlier report. A match is reported as new once. After that it stays in the report's **📌 Still open** section until you run `recallwatch dismiss` (it comes back as new if the recall is updated). If a step fails, you still get a report and a notification: a failed matching step says so at the top, and a match the assistant couldn't write up is shown with text taken straight from the recall. Each run's files (recalls, the matcher's recall list, every agent stage, the agent trace and metrics) are in `runs/YYYY-MM-DD_HHMMSS/`.

## How it works

```
code: download recalls → severity floors → compact recall list (≈500 characters per recall)
  └─ nothing new or updated since the last run? → short report, no Claude usage
claude -p  recall-matcher (Sonnet), ONE call       → every item × every recall; matches + word-for-word quote
                                                    + tags serious recalls in your watched categories
code: check quotes, drop matches already reported, province flags
  └─ no new matches and nothing "worth knowing"? → "no new recalls" report
claude -p  recall-director
  ├─ risk-analyst    → severity (never below the code floor) + "worth knowing"
  └─ action-writer   → what's wrong / is mine affected / what to do (fact-checked)
code: render Markdown → notify
```

The matcher reads all your items and a compact line per recall (title, brands, affected products with UPCs, models and lot codes, provinces, vehicle makes/models/years) in its prompt: about 2–5k tokens on a weekly run and about 56k on a 90-day run. For recalls it's unsure about, it can fetch the full details. It also lists its **near misses** (e.g. "Honda recall lists only the Pilot, not the CR-V"), shown in a collapsed "Looked at and ruled out" section, so a wrong "not mine" can be spotted. Each agent's model is the `model:` line in `.claude/agents/<agent>.md`. Recall versions already checked on a successful run aren't sent again, unless you add new items.

Rules enforced in code (agents can't bypass them):
- Every match must point at a real item and recall and quote the recall word for word.
- Severity can't go below the floor from official fields (CFIA Class 1, health-product Type I, child car seats, and others).
- Phone numbers, links and codes in the report must appear in the recall.
- For medicine recalls, the first step is always to talk to a pharmacist or doctor.
- If a source fails (or more than 20% of recall pages can't be read), the report says so, and that window is checked again next run.
- Every match is shown, even if an agent step fails, and stays visible until you dismiss it.

**Worth knowing.** `watch_categories` in your watchlist is free text (e.g. `[car seats, toys, e-bikes]`). The recall-matcher decides which urgent or high recalls belong to each category, so you don't need exact keywords. Code then drops your own matches and anything already shown, and the risk-analyst picks up to 5.

See `docs/USE_CASES.md` for diagrams of the five most common use cases, `docs/SEQUENCE_DIAGRAMS.md` for sequence diagrams of every flow and step, and `docs/PLAN.md` for the full design.

_This is a helper, not an official notice. Always check the official recall page._
