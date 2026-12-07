# Recall Watchdog 🇨🇦

[![CI](https://github.com/surabhi/recall-watchdog/actions/workflows/ci.yml/badge.svg)](https://github.com/surabhi/recall-watchdog/actions/workflows/ci.yml)

**A multi-agent system that checks every Canadian product, food, drug and vehicle recall against the things your household owns, and tells you in plain English what to do.**

Built on headless Claude Code (`claude -p`) with custom subagents, a local MCP server and Pydantic-typed hand-offs. Code handles the facts (downloads, ids, severity floors, fact checks). Agents handle the judgement: does this recall affect *your* item, how urgent is it, and what should you do. Code validates every agent output before anyone sees it.

```
## 🟡 MEDIUM — PC Honey Crunchy Cubs graham cookies: rancidity recall
Your item: President's Choice graham cookies lunch box packs · 🟠 Likely

Is mine affected? Check the package for the UPC and Best Before code. Affected: 210 g, UPC 0 60383 02484 0, ...
What to do now
- [ ] Compare the UPC and Best Before code on your pack with the codes above.
- [ ] If they match, do not use, sell, serve or distribute the product.
```
👉 **[See the full, unedited report from a real run](docs/sample-report.md)** (38 items against 435 recalls, about $0.65)

## Key results

| | |
|---|---|
| **Matching accuracy** | **34/34** labelled must-match pairs found with **100% precision**, and a planted prompt injection was resisted: 46 items × 435 real recalls, 2 runs ([eval](evals/README.md)) |
| **Cost** | ~$0.65 for a first run over 90 days of recalls; **$0** on a week with nothing new (no model call at all) |
| **Safety** | Every match quotes the recall word for word. Every phone number, link and code in the advice is checked against the recall. Severity can't be rated below the official minimum. |

## How it works

```mermaid
flowchart TD
    A([recallwatch]) --> RR["receipt-reader agent<br/>(new screenshots only)"]
    RR --> P["Prepare (code)<br/>download recalls · severity floors<br/>keep only new ones"]
    P --> M["recall-matcher agent<br/>finds matches, quotes the recall"]
    M --> V["Checks (code)<br/>ids real · quotes exact<br/>exact-code backup"]
    V --> DIR["recall-director agent"]
    DIR --> RA["risk-analyst<br/>how urgent?"]
    RA --> AW["action-writer<br/>what to do (fact-checked)"]
    AW --> REP["Report (code)"]
```

There are at most three `claude -p` sessions per run. Each has its own least-privilege tool list, with no network, shell or file access. Steps with nothing to do are skipped, so a quiet week makes no model call. The director exists on purpose, as practice in coordinating several agents; ordinary code could do its job.

## Limitations

- **The matcher is the core risk:** if it misses a recall and the recall doesn't print your exact code, nothing checks it again. The eval measures this, but on only one household and one 90-day window.
- **Small, self-labelled eval:** 46 items and 2 runs per model, labelled by the person who wrote the prompts.
- **Canada only, English feeds only.** Smaller open findings are marked `REVIEW(<id>)` in the code.

## Quickstart

```bash
make install && cp config/watchlist.example.yaml config/watchlist.yaml   # Python 3.12+ and a logged-in `claude` CLI
.venv/bin/recallwatch                                                   # report goes to output/latest.md
```

**More:** [Setup, watchlist, receipts and settings](docs/USAGE.md) · [Architecture and design decisions](docs/ARCHITECTURE.md) · [Matching eval](evals/README.md) · [Design reviews](docs/README.md#design-reviews) · [Sequence diagrams](docs/SEQUENCE_DIAGRAMS.md) · [All docs](docs/README.md)

MIT license. _This is a helper, not an official notice. Always check the official recall page at recalls-rappels.canada.ca. Nothing here is medical advice._
