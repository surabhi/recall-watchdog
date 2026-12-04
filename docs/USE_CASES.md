# Recall Watchdog: common use cases

> **Out of date in places (2026-12-03).** The adversarial-review changes (`docs/ADVERSARIAL_REVIEW.md`, "Status") changed some of what's described here: vehicles now come from the recalls-rappels index and pages (no Transport Canada CSVs); there is one state file, `data/state.json` (no `seen.json` / `open_matches.json`); matches are one list `matches.json` with ids `m1…` (no `pairs.json`, no `food-1` ids); the window is always 90 days (no 7-day overlap); and `recallwatch open`, `receipts` and `clean` were removed. Where this document and the code disagree, the code and README are right.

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

The most common run. New recalls are downloaded and checked against your items, and none of them affect you. If nothing is new since the last check, the matcher is skipped and no Claude usage is spent.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant RW as recallwatch (code)
    participant Gov as Health Canada, CFIA,<br/>Transport Canada
    participant Matcher as recall-matcher agent<br/>(one claude -p call)
    participant Files as runs/ and data/
    participant Mac as Report + notification

    You->>RW: recallwatch (weekly)
    RW->>Files: last successful run, recalls already checked
    RW->>Gov: download recalls since last run minus 7 days
    Gov-->>RW: recall index, new detail pages, vehicle CSVs
    RW->>RW: severity floors, keep only new or updated recalls
    alt nothing new since the last check
        RW->>RW: skip the matcher (no Claude usage)
    else new or updated recalls
        RW->>Matcher: your items + compact list of new recalls
        Matcher->>RW: save_stage matches = none, near misses, watched-category tags
        RW->>RW: check the save, drop minor or already shown tags
    end
    opt a serious recall in a watched category
        RW->>RW: director writes a Worth knowing note (see use case 2)
    end
    RW->>Files: record checked recall versions and last success<br/>(only if every source downloaded)
    RW->>Mac: No new recalls matched your N items + anything still open
    Mac-->>You: quiet notification
```

Source: [`diagrams/1-weekly-check-no-match.mmd`](diagrams/1-weekly-check-no-match.mmd)

---

## 2. Weekly check finds a match

The matcher pairs an item with a recall. The director then starts the risk-analyst (severity) and the action-writer (what to do), and code checks every save before the report and notification.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant RW as recallwatch (code)
    participant Matcher as recall-matcher
    participant Dir as recall-director
    participant Risk as risk-analyst
    participant Writer as action-writer
    participant Mac as Report + notification

    You->>RW: recallwatch
    RW->>RW: download, severity floors, compact recall list
    RW->>Matcher: every item x every new recall
    Matcher->>RW: save match: your PC cookies = recall HC-83033,<br/>verdict likely, word-for-word quote
    RW->>RW: quote really in the recall? item and recall real?
    RW->>RW: number the pair, flag sold outside your province
    RW->>Dir: 1 match, N worth-knowing candidates
    Dir->>Risk: start risk-analyst
    Risk->>RW: get_matches, then save severity (never below the code floor)
    RW-->>Risk: ok, or errors to fix
    Dir->>Writer: start action-writer
    Writer->>RW: get_risk, then save what is wrong, how to check, what to do
    RW->>RW: fact check: every phone, link, code from the recall,<br/>medicines start with talk to your pharmacist
    RW-->>Writer: ok, or errors to fix
    Dir-->>RW: both stages saved
    RW->>RW: record the match as reported and still open
    RW->>Mac: card per match, sorted by severity, official link
    Mac-->>You: notification (sound if urgent)
```

Source: [`diagrams/2-weekly-check-finds-a-match.mmd`](diagrams/2-weekly-check-finds-a-match.mmd)

---

## 3. Add receipts

Drop screenshots into a dated folder. The receipt-reader extracts the products only (no name, address, payment or prices), and they join your watchlist for the run.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant Folder as receipts/2026-11-20/
    participant RW as recallwatch (code)
    participant Reader as receipt-reader agent
    participant Items as data/receipt_items.json

    You->>Folder: drop Instacart screenshots (folder name = purchase date)
    You->>RW: recallwatch (next run)
    RW->>Folder: find new or changed purchase folders
    RW->>RW: copy images to a private staging folder (HEIC to JPEG)
    RW->>Reader: read only these staged images
    Reader->>Reader: list each product once across overlapping screenshots
    Reader->>RW: save_receipt: brand, product, size, category, store
    RW->>RW: schema has no fields for name, address, payment, prices
    RW->>Items: replace this folder's items, mark the purchase as read
    RW->>RW: delete the staged copies
    RW->>RW: add unexpired receipt items to your watchlist for this run
    Note over RW,Items: food is checked 6 months, medicines 2 years, other items longer
    RW->>RW: continue with the weekly check (use cases 1 and 2)
```

Source: [`diagrams/3-add-receipts.mmd`](diagrams/3-add-receipts.mmd)

---

## 4. Add an item

`recallwatch add` appends an item. On the next run that item is checked against the full 90 days of recalls, not only the new ones.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant RW as recallwatch (code)
    participant WL as config/watchlist.yaml
    participant Gov as Government sources
    participant Matcher as recall-matcher agent

    You->>RW: recallwatch add
    RW-->>You: category? brand? product? model, UPC, lot, year?
    You->>RW: answers (re-asked if invalid)
    RW->>WL: append the item, keep your comments, skip duplicates
    You->>RW: recallwatch (next run)
    RW->>RW: new item id never checked before
    RW->>Gov: download the full 90-day window
    RW->>Matcher: ALL recalls in the window (not only new ones)
    Matcher->>RW: matches for the new item (and any others)
    RW->>RW: matches already reported for old items are skipped
    RW-->>You: report covers the new item against 90 days of recalls
```

Source: [`diagrams/4-add-an-item.mmd`](diagrams/4-add-an-item.mmd)

---

## 5. Deal with a match

Check, return or repair, then dismiss the match. It comes back only if the agency updates the recall.

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant Report as output/latest.md
    participant RW as recallwatch (code)
    participant Open as data/open_matches.json

    Report-->>You: card: what is wrong, is mine affected, what to do now
    You->>You: check the label, return it, or book the dealer repair
    You->>RW: recallwatch open
    RW->>Open: read undismissed matches
    RW-->>You: each match with its dismiss command
    You->>RW: recallwatch dismiss HC-83033 item-1a2b3c4d
    RW->>Open: remove it
    Note over RW,Open: seen.json still knows it was reported
    You->>RW: later runs
    RW-->>You: no longer under Still open
    opt the agency updates that recall
        RW-->>You: shown again as an updated recall
    end
```

Source: [`diagrams/5-deal-with-a-match.mmd`](diagrams/5-deal-with-a-match.mmd)

