# Recall Watchdog: common use cases

The five flows you'll meet most often, simplified from the full step-by-step diagrams in [SEQUENCE_DIAGRAMS.md](SEQUENCE_DIAGRAMS.md). Each diagram's source is also in `docs/diagrams/*.mmd`.

> **Viewing in VS Code:** VS Code 1.121 and later draw Mermaid in the built-in Markdown preview (no extension needed). Open this file and press `Cmd+Shift+V`, or `Cmd+K V` for side by side. GitHub renders them too.

**Contents**
1. [Weekly check, nothing matches](#1-weekly-check-nothing-matches)
2. [Weekly check finds a match](#2-weekly-check-finds-a-match)
3. [Add receipts](#3-add-receipts)
4. [Add an item](#4-add-an-item)
5. [Deal with a match](#5-deal-with-a-match)

---

## 1. Weekly check, nothing matches

The most common run. The last 90 days of recalls are downloaded (mostly from the cache), and only recall versions not checked before go to the matcher; none of them affect you. If nothing is new and no item is new, the matcher is skipped and no Claude usage is spent.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant Report as output/latest.md
    participant RW as recallwatch (code)
    participant State as data/state.json

    Report-->>You: card: what is wrong, is mine affected, what to do now
    You->>You: check the label, return it, or book the dealer repair
    Report-->>You: Still open section: each match with its dismiss command
    You->>RW: recallwatch dismiss HC-83033 item-1a2b3c4d
    RW->>State: mark it dismissed (it stays recorded as reported)
    You->>RW: later runs
    RW-->>You: no longer under Still open
    opt the agency updates that recall
        RW-->>You: shown again as an updated recall
    end
```

Source: [`diagrams/5-deal-with-a-match.mmd`](diagrams/5-deal-with-a-match.mmd)

