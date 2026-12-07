# Architecture and design decisions

> Moved from the top-level README to keep it short. The flow diagram is in the [README](../README.md#how-it-works); every step in detail is in [SEQUENCE_DIAGRAMS.md](SEQUENCE_DIAGRAMS.md), and the full plan in [PLAN.md](PLAN.md).

## Agents and tools

Three `claude -p` sessions at most per run, each with its own least-privilege tool list. Agents never touch the network, shell or file system (the receipt-reader may only `Read` this run's staged images). They read a frozen run folder through MCP tools and save through `save_stage`, which validates the output and returns field-level errors for the agent to fix.

**Privacy:** recalls are downloaded in bulk, so the government never learns what you own. Receipt screenshots are reduced to product names by a schema that has no field for personal data.

**Medicine advice** always starts with "talk to your pharmacist or doctor".

## Design decisions and trade-offs

- **One AI call does the matching.** The first version used a keyword filter to shortlist recalls, then four AI "judges" (one per government agency) to decide. But anything the keyword filter missed was lost for good, and it needed hand-made lists of brand names. Now a single AI call reads a short summary of every recall and decides which ones match your things. It must quote the recall text as proof, and the [eval](../evals/README.md) tests how often it gets this right.
- **Check the AI's work, don't trust it.** Code checks every answer before you see it: the item and recall must exist, quotes must be copied word for word, and every phone number, link or amount in the advice must appear in the recall itself. The AI also can't rate a recall as less serious than the government did. If a check fails, the AI is told what's wrong and tries again.
- **Never silently say "no recalls".** If a download or an AI step fails, the report says so at the top. If a match was found but couldn't be written up, it's still shown, using the recall's own text. The next run redoes only what failed.
- **Cheap to run.** Recalls already checked aren't checked again, so most weeks cost very little and a week with nothing new costs nothing.
- **A simple backup for misses.** If a recall lists your item's exact barcode, model or lot number and the AI missed it, code adds the match anyway. This backup can only add matches, never remove them.
- **An AI "director" coordinates the write-up.** A few lines of ordinary code could do this job. The director is there on purpose, as practice in coordinating several AI agents.
- **Recalls and receipts are treated as untrusted.** A recall page or receipt could contain text meant to trick the AI. The agents have no access to the internet, files or commands, every answer is checked, and the eval includes a planted trick to test this.

The project went through three recorded design reviews on the day it was built. They're kept with status notes, [here](README.md#design-reviews).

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
