# Recall Watchdog 🇨🇦

A multi-agent tool that checks **Canadian recalls** (Health Canada, CFIA, Transport Canada) against a **watchlist of things your household owns**. It writes a Markdown report with plain-English action steps.

- Runs on **headless Claude Code (`claude -p`)** with your Claude subscription. No API key, no paid data.
- Recalls are downloaded in bulk, so the government never sees what you own. Matching is done by Claude (Sonnet) in **one `claude -p` call** that compares your items with every recall that's new since the last check (and new items with older recalls too).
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
.venv/bin/recallwatch            # check the last 90 days of recalls (only new or updated ones go to Claude)
.venv/bin/recallwatch --dry-run  # download + build the recall list only, no agents
.venv/bin/recallwatch list       # show your watchlist and the items found in receipts
.venv/bin/recallwatch dismiss HC-83033 [item-1a2b3c4d]   # dealt with it: stop showing it under "Still open"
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

A product you buy for the first time is checked against recalls from 30 days before its purchase date (`[receipts] lookback_days`); items in your watchlist are checked against the full 90 days.

```bash
.venv/bin/recallwatch list                   # receipt items grouped by purchase date, and how long each is checked
.venv/bin/recallwatch promote item-1a2b3c4d  # copy one into watchlist.yaml (checked forever)
.venv/bin/recallwatch --no-receipts          # skip receipts for a run
```

Each run writes its own report, `output/YYYY-MM-DD_HHMMSS.md`, and a copy at `output/latest.md`, so a second run on the same day never replaces an earlier report. A match is reported as new once. After that it stays in the report's **📌 Still open** section until you run `recallwatch dismiss` (it comes back as new if the recall is updated). If a step fails, you still get a report and a notification: a failed matching step says so at the top, and a match the assistant couldn't write up is shown with text taken straight from the recall, and only the write-up is redone on the next run (matching isn't repeated). Each run's files (recalls, the matcher's recall list, every agent stage, the agent log and costs in `meta.json`) are in `runs/YYYY-MM-DD_HHMMSS/`; run folders and cached pages older than 90 days are deleted automatically (`[runs] keep_days`). Long-lived state (what was checked, reported, dismissed) is one file, `data/state.json`. Set `RECALLWATCH_HOME` to keep `data/`, `runs/` and `output/` somewhere else (handy for experiments).

## How it works

```
code: download recalls (one index + pages for Health Canada, CFIA and Transport Canada) → severity floors
      → compact recall list (≈500 characters per recall)
  └─ no new or updated recall versions and no new items? → skip the matcher (no Claude usage)
claude -p  recall-matcher (Sonnet), ONE call       → known items × new recalls, new items × their lookback;
                                                    matches + word-for-word quote
                                                    + tags serious recalls in your watched categories
code: check quotes, drop matches already reported, add matches still waiting for a write-up, province flags
  └─ nothing to write up and nothing "worth knowing"? → "no new recalls" report
claude -p  recall-director
  ├─ risk-analyst    → severity (never below the code floor) + "worth knowing"
  └─ action-writer   → what's wrong / is mine affected / what to do (fact-checked)
code: render Markdown → save state (data/state.json) → notify → prune old run folders
```

The matcher reads all your items and a compact line per recall (title, brands, affected products with UPCs, models and lot codes, provinces, vehicle makes/models/years) in its prompt: a few thousand tokens on a weekly run and about 61k when all 90 days are checked (the first run). For recalls it's unsure about, it can fetch the full details. It also lists its **near misses** (e.g. "Honda recall lists only the Pilot, not the CR-V"), shown in a collapsed "Looked at and ruled out" section, so a wrong "not mine" can be spotted. Each agent's model is the `model:` line in `.claude/agents/<agent>.md`. Recall versions already checked aren't sent again. When you add an item, older recalls in its lookback are sent too, marked so that your other items aren't compared with them a second time.

Rules enforced in code (agents can't bypass them):
- Every match must point at a real item and recall and quote the recall word for word.
- Severity can't go below the floor from official fields (CFIA Class 1, health-product Type I, child car seats, and others). Consumer products have no official class: infant products and choking, strangulation, suffocation, lead or magnet/battery hazards are urgent; fire, burns, shock and cuts are high; anything else is medium.
- Phone numbers, links and codes in the report must appear in the recall.
- For medicine recalls, the first step is always to talk to a pharmacist or doctor.
- If the download fails (or more than 20% of recall pages can't be read), the report says so; what *was* checked is kept, and the rest is downloaded and checked again next run. A recall whose page never loads is checked from its summary for 3 runs, then counted as checked (and checked again if the page loads later).
- Every match is shown, even if an agent step fails, and stays visible until you dismiss it.

**Worth knowing.** `watch_categories` in your watchlist is free text (e.g. `[car seats, toys, e-bikes]`). The recall-matcher decides which urgent or high recalls belong to each category, so you don't need exact keywords. Code then drops your own matches and anything already shown, and the risk-analyst picks up to 5.

See `docs/USE_CASES.md` for diagrams of the five most common use cases, `docs/SEQUENCE_DIAGRAMS.md` for sequence diagrams of every flow and step, and `docs/PLAN.md` for the design. `docs/ADVERSARIAL_REVIEW.md` lists the latest simplifications; the two `docs/CODE_REVIEW*.md` files are earlier reviews.

_This is a helper, not an official notice. Always check the official recall page._
