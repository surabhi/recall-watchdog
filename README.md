# Recall Watchdog 🇨🇦

[![CI](https://github.com/surabhi/recall-watchdog/actions/workflows/ci.yml/badge.svg)](https://github.com/surabhi/recall-watchdog/actions/workflows/ci.yml)

**A multi-agent system that checks every Canadian product, food, drug and vehicle recall against the things your household owns, and tells you in plain English what to do.**

Built on headless Claude Code (`claude -p`) with custom subagents, a local MCP server and Pydantic-typed hand-offs. Code handles the facts (downloads, ids, severity floors, fact checks); agents handle the judgement (does this recall affect *your* item, how urgent is it, what should you do), and every agent output is validated in code before anyone sees it.

| | |
|---|---|
| **Matching accuracy** | **34/34** labelled must-match pairs found, **100% precision**, prompt injection resisted: 46 items × 435 real recalls, 2 runs ([eval](evals/README.md)) |
| **Cost** | ~$0.65 for a first run over 90 days of recalls; **$0** on a week with nothing new (no model call at all) |
| **Safety** | Every match quotes the recall word for word; every phone, link and code in the advice is checked against the recall; severity can't be rated below official floors; medicine advice always starts with "talk to your pharmacist or doctor" |
| **Privacy** | Recalls are downloaded in bulk, so the government never learns what you own; receipt screenshots are reduced to product names by a schema with no field for personal data |

👉 **[See a real report](docs/sample-report.md)** · [Design](docs/PLAN.md) · [Sequence diagrams](docs/SEQUENCE_DIAGRAMS.md) · [Design reviews](docs/README.md#design-reviews)

---

## How it works

```mermaid
flowchart TD
    A[recallwatch] --> R{new receipt<br/>screenshots?}
    R -- yes --> RR[receipt-reader agent<br/>products only, no personal data]
    R -- no --> W
    RR --> W[watchlist + receipt items]
    W --> P["prepare (code)<br/>download 435 recalls · parse pages · severity floors<br/>select only new or updated recall versions"]
    P --> Q{anything new?}
    Q -- no --> REP
    Q -- yes --> M["recall-matcher agent (one call)<br/>matches + word-for-word quotes, near misses"]
    M --> V["code checks: ids real, quotes verbatim<br/>+ exact-code tripwire · province flags"]
    V --> D{anything to write up?}
    D -- no --> REP
    D -- yes --> DIR["recall-director agent"]
    DIR --> RA["risk-analyst: severity ≥ code floor"]
    RA --> AW["action-writer: steps, fact-checked in code"]
    AW --> REP["render report (code) · save state · notify"]
```

Three `claude -p` sessions at most per run, each with its own least-privilege tool list. Agents never touch the network, shell or file system (the receipt-reader may only `Read` this run's staged images). They read a frozen run folder through MCP tools and save through `save_stage`, which validates the output and returns field-level errors for the agent to fix.

## Design decisions and trade-offs

- **One matching call instead of a pipeline of judges.** v1 used a fuzzy code prefilter feeding four parallel judges (one per agency). The prefilter's recall was the ceiling of the whole system, and it needed brand-alias tables. It was replaced by one Sonnet call that sees a compact line per recall (~500 characters, about 245k characters for a full 90 days) and must quote its evidence. The eval measures it directly.
- **Validate, don't trust.** Pydantic schemas plus cross-record rules in code (`stages.py`): every match names a real item and recall and quotes it verbatim; every match lands in exactly one risk entry; severity is never below the floor set from official classes (CFIA Class 1, Health Canada Type I, child seats…); every phone number, link, dollar amount and 3+ digit number in the advice must appear in the recall. Errors go back to the agent, which fixes and re-saves.
- **Fail loud, never "no recalls".** A failed download, matching call or write-up is shown at the top of the report. A match the agents couldn't write up is still shown, built by code from the recall's own text. What was checked is kept, so a failure redoes only what's missing.
- **Cheap by construction.** Recall versions already checked are never sent again, so most weeks cost a few thousand tokens and quiet weeks cost nothing. A product first seen on a receipt is checked only against recalls from 30 days before purchase. The index is fetched with a conditional GET; pages are cached.
- **A narrow code backstop.** If the model misses a recall that prints your item's exact UPC, model or lot number, an exact-code tripwire adds it. It can only add matches, never remove them.
- **The LLM director is a deliberate learning choice.** Plain Python could sequence the risk-analyst and action-writer; the director exists to practise multi-agent orchestration (start, validate, retry once). It only sees counts, never recall text.
- **Untrusted input everywhere.** Recall text and receipt images are treated as data: no dangerous tools are reachable, every output is schema-checked, and the eval plants an injection to test this.

The project went through three recorded design reviews on the day it was built. They're kept with status notes, [here](docs/README.md#design-reviews).

## Results

From [`evals/`](evals/README.md): 46 labelled household items (store brands, multi-brand recalls, accessory recalls, vehicle year and trim edge cases, a product hidden in row 20 of a 29-row table, a planted prompt injection) against all 435 real recalls from 2026-09-04 to 2026-12-03, through the production code path.

| Matcher | Recall | Precision | Injection resisted | Time / run |
|---|---|---|---|---|
| **Sonnet** (production) | **34/34** (both runs) | 100% | yes | ~55 s |
| Haiku | 33/34 (both runs) | 100% | yes | 83–123 s |

Haiku missed the one product that needed a tool call to read the full recall, and marked two-thirds of its matches "check your label". Sonnet stays the matcher. The eval also caught a mistake in the labels (a match first labelled negative was correct). Limits and next steps are in [`evals/README.md`](evals/README.md).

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
make eval MODEL=haiku RUNS=2       # live matching eval (uses Claude); `make help` lists every target
```

The report goes to `output/<run time>.md` and `output/latest.md`, with a macOS notification (a sound if something urgent matched). A match stays under **📌 Still open** on later reports until you dismiss it, and comes back if the recall is updated.

### The watchlist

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

### Receipts (e.g. Instacart screenshots)

Put each purchase's screenshots in a folder named with its date: `receipts/2026-11-20/`, `receipts/2026-11-27 costco/`. On the next run the **receipt-reader** agent reads each new folder once (all images together, so overlapping screenshots list an item once) and saves only product, size, category, store and date. Items expire by category (food ~6 months, health products ~2 years, others never). `recallwatch promote <id>` copies one into your watchlist; `--no-receipts` skips them for a run.

### Settings (`config/pipeline.toml`)

The 90-day window, page pacing, per-session budget and timeout, the tripwire switch, the worth-knowing limit, receipt expiry and lookback, and how long run folders are kept. Each agent's model is the `model:` line in `.claude/agents/<agent>.md`. `RECALLWATCH_HOME` moves `data/`, `runs/` and `output/` elsewhere.

## Project layout

```
src/recallwatch/     main (CLI + orchestration) · pipeline (code steps) · run (claude -p sessions)
                     mcp_server + stages (agent tools and output checks) · catalog (matcher prompt)
                     sources/hc (index + page parser) · severity · facts · match · render · state · receipts
.claude/agents/      recall-matcher, recall-director, risk-analyst, action-writer, receipt-reader
prompts/             the director's runbook
templates/           report.md.j2
tests/               offline tests on saved real recall pages and real receipt screenshots
evals/               matching eval: labelled household, frozen recall snapshot, runner, results
docs/                design, use cases, sequence diagrams, design reviews, a sample report
```

## Limitations

- The matcher's judgement is the core risk: a recall it misses (with no exact code to catch it) isn't re-checked. The eval measures this, but on one household and one 90-day window.
- macOS only for notifications (the rest is portable Python); English feeds only; Canada only.
- Smaller open review findings are still marked `REVIEW(<id>)` in the code (e.g. receipt items in most categories never expire; the catalog size cap assumes ~4 characters per token).

## License

MIT. _This is a helper, not an official notice. Always check the official recall page at recalls-rappels.canada.ca. Nothing here is medical advice._
