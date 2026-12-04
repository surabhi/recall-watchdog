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
%%{init: {"themeVariables": {"fontSize": "13px"}, "flowchart": {"padding": 16, "nodeSpacing": 40, "rankSpacing": 45, "wrappingWidth": 220}}}%%
flowchart TD
    A([recallwatch]) --> R{"New receipt<br/>screenshots?"}
    R -- yes --> RR["receipt-reader agent<br/>reads product names only"]
    R -- no --> W
    RR --> W["Watchlist +<br/>receipt items"]
    W --> P["Prepare (code)<br/>download recalls<br/>set minimum severity<br/>keep only new ones"]
    P --> Q{"Anything<br/>new?"}
    Q -- no --> REP
    Q -- yes --> M["recall-matcher agent<br/>finds matches,<br/>quotes the recall"]
    M --> V["Checks (code)<br/>ids real, quotes exact,<br/>exact-code backup"]
    V --> D{"Any<br/>matches?"}
    D -- no --> REP
    D -- yes --> DIR["recall-director agent"]
    DIR --> RA["risk-analyst agent<br/>how urgent?"]
    RA --> AW["action-writer agent<br/>what to do<br/>(fact-checked)"]
    AW --> REP["Report (code)<br/>save state"]
```

Three `claude -p` sessions at most per run, each with its own least-privilege tool list. Agents never touch the network, shell or file system (the receipt-reader may only `Read` this run's staged images). They read a frozen run folder through MCP tools and save through `save_stage`, which validates the output and returns field-level errors for the agent to fix.

## Design decisions and trade-offs

- **One AI call does the matching.** The first version used a keyword filter to shortlist recalls, then four AI "judges" (one per government agency) to decide. But anything the keyword filter missed was lost for good, and it needed hand-made lists of brand names. Now a single AI call reads a short summary of every recall and decides which ones match your things. It must quote the recall text as proof, and the [eval](evals/README.md) tests how often it gets this right.
- **Check the AI's work, don't trust it.** Code checks every answer before you see it: the item and recall must exist, quotes must be copied word for word, and every phone number, link or amount in the advice must appear in the recall itself. The AI also can't rate a recall as less serious than the government did. If a check fails, the AI is told what's wrong and tries again.
- **Never silently say "no recalls".** If a download or an AI step fails, the report says so at the top. If a match was found but couldn't be written up, it's still shown, using the recall's own text. The next run redoes only what failed.
- **Cheap to run.** Recalls already checked aren't checked again, so most weeks cost very little and a week with nothing new costs nothing.
- **A simple backup for misses.** If a recall lists your item's exact barcode, model or lot number and the AI missed it, code adds the match anyway. This backup can only add matches, never remove them.
- **An AI "director" coordinates the write-up.** A few lines of ordinary code could do this job. The director is there on purpose, as practice in coordinating several AI agents.
- **Recalls and receipts are treated as untrusted.** A recall page or receipt could contain text meant to trick the AI. The agents have no access to the internet, files or commands, every answer is checked, and the eval includes a planted trick to test this.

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
make eval                          # live matching eval with Sonnet (uses Claude); `make help` lists every target
```

The report goes to `output/<run time>.md` and `output/latest.md`, and the terminal prints a one-line summary (e.g. "🔴 Urgent recall: <item>"). A match stays under **📌 Still open** on later reports until you dismiss it, and comes back if the recall is updated.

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
- English feeds only; Canada only.
- Smaller open review findings are still marked `REVIEW(<id>)` in the code (e.g. receipt items in most categories never expire; the catalog size cap assumes ~4 characters per token).

## License

MIT. _This is a helper, not an official notice. Always check the official recall page at recalls-rappels.canada.ca. Nothing here is medical advice._
