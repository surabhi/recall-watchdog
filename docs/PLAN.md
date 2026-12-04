# Recall Watchdog — Multi-Agent Pipeline · Design

_Created 2026-12-03 · v4 (2026-12-03): describes the code as built, after the matching redesign and the adversarial-review simplifications · Same `claude -p` approach as `../news-digest`_

## 0. Status and history

Built and running end to end. History, all on 2026-12-03:

| Version | What changed |
|---|---|
| v1 | Code prefilter + 4 parallel match-judges (one per source group) under the recall-director; Transport Canada vehicle CSVs; `seen.json` state |
| Receipts | Receipt-reader agent: purchase screenshots → a separate, expiring item list (§5.4) |
| Matching redesign | The prefilter, brand aliases and match-judges were replaced by **one recall-matcher call** that compares the items with the recalls and must quote each recall word for word. See [the first code review](reviews/1-first-code-review.md) §2a |
| Adversarial review | Bugs, inefficiencies and overkill fixed ([the adversarial review](reviews/3-adversarial-review.md), "Status"): one state file, one match list, vehicles from the recall pages instead of the CSVs, 90-day window, 30-day receipt lookback, pending write-ups, automatic pruning, fewer CLI commands |

Since then: a **matching eval** on frozen real recalls (§11, `evals/`) and an **exact-code tripwire** (§3.1). Still to do: the open findings marked `REVIEW(<id>)` in the code (engineering polish).

## 1. Goal

You keep a **watchlist of things your household owns**: car seats, cribs, strollers, toys, appliances, cars, foods you buy often, over-the-counter medicines and medical devices. Receipt screenshots add the things you buy. When you run it:

1. **Code downloads every Canadian recall** in the window from the government's open data.
2. **One agent matches recalls against your items**, quoting the recall for every match; code checks every quote.
3. **Agents rate how urgent each match is** ("stop using now", "do not eat", "fix when convenient") and **write plain-English action steps**: what's wrong, how to check your label, the remedy, who to contact.
4. Code produces a **Markdown report** and a **notification**. Urgent matches get a sound; "no new recalls matched your 38 items" gets a quiet one.

| Scope | Value |
|---|---|
| Audience | Adults (parents and households) |
| Country | **Canada only** (English feeds) |
| Output | `output/YYYY-MM-DD_HHMMSS.md` and a copy at `output/latest.md` |
| Trigger | On demand: `recallwatch` (suggested once a week), which starts **`claude -p`** only when there is something to check |
| Billing | **Your Claude Code subscription.** No Claude API key (`ANTHROPIC_API_KEY` is removed from the environment). All data is free open government data with no key |
| Your data | `config/watchlist.yaml` and `receipts/`, both **gitignored**. Recalls are downloaded in bulk, so the government never sees what you own |
| Notification | `terminal-notifier` if installed (click opens the report), otherwise a plain macOS notification |

### Decisions log

| # | Decision | Choice |
|---|---|---|
| 1 | Framework | **`claude -p`** + agents in `.claude/agents/*.md` + a local Python **MCP server** + one **hook** (trace). No Claude API, no Agent SDK |
| 2 | Country | **Canada only**: Health Canada, CFIA and Transport Canada recalls, all from recalls-rappels.canada.ca |
| 3 | Sensitive data | No accounts, email, VINs or allergy info. Receipts: the receipt-reader reads the whole image, but only products, sizes, categories, store and date are stored |
| 4 | Matching | **AI, one call** (recall-matcher, Sonnet). Code checks that every match names a real item and recall and quotes the recall word for word. The only code backstop is an **exact-code tripwire** (your UPC, model or lot printed in the recall), which can add a match but never remove one (`[matching] code_tripwire`) |
| 5 | Missing vs. false alarms | **Missing a real recall is worse than a false alarm.** Uncertain cases are `check_label`; near misses are listed in the report |
| 6 | Severity | **Code sets a minimum** from official fields; agents can raise severity, never lower it |
| 7 | Medicine | The report **never tells you to stop a medicine** on your own: the first step is always to talk to a pharmacist or doctor |
| 8 | Orchestration | The **recall-director** (an LLM lead agent) runs the risk-analyst and action-writer. Python could do this; it's kept as a **multi-agent learning goal** |
| 9 | Report | **Markdown only** |
| 10 | Window | **90 days**; only new or updated recall versions go to the matcher |
| 11 | Receipts | Weekly screenshots are expected. A first-time product is checked against recalls from **30 days before its purchase**; food expires after ~6 months, health products after ~2 years |
| 12 | Models | **Sonnet** for every agent (the `model:` line in each agent file) |
| 13 | Repo | Local git for now, public GitHub repo later; `watchlist.yaml`, `receipts/`, `data/`, `runs/`, `output/` gitignored |

---

## 2. Architecture

```
recallwatch  ──►  Python (main.cmd_run), inside a run lock:
  1. receipts: new purchase folders → claude -p receipt-reader (own session) → data/receipt_items.json
  2. watchlist.yaml + unexpired receipt items
  3. prepare (code): download the index + pages → severity floors → pick recalls to match
                     → runs/<run>/ (recalls.json, catalog.jsonl, watchlist.json, meta.json)
       └─ nothing new and no new items? skip step 4a (no Claude usage)
  4a. claude -p --agent recall-matcher   (one call; catalog via stdin)
        known items × new recalls, new items × their lookback
        → save_stage("matches"): matches + quotes, near misses, watched-category tags
  4b. finish_matching (code): drop matches already written up, add pending write-ups,
        province flags, worth-knowing candidates → matches.json
       └─ nothing to write up? skip step 4c
  4c. claude -p --agent recall-director
        ├─ risk-analyst  → save_stage("risk")    severity ≥ code floor, worth-knowing picks
        │      validate_stage ✔ (retry once)
        └─ action-writer → save_stage("report")  fact-checked action steps
               validate_stage ✔ (retry once)
  5. render (code): report.md.j2 → output/ → data/state.json → notify → prune old runs
```

### Design principles
- **Code does facts, agents do judgment.** Downloading, parsing, severity floors, quote and fact checks, ids, province flags, rendering and state are plain Python. Agents only match, rate and write.
- **Typed handoffs, not chat.** Agents save with `save_stage`, which checks a Pydantic schema and the cross-record rules (`stages.py`); errors go back to the agent to fix.
- **Least privilege.** No agent has `Bash`, `Write`, `Edit`, `WebFetch` or `WebSearch`. Only the receipt-reader has `Read`, scoped to this run's staged images. Recall text is **untrusted input**.
- **Frozen run folder.** Agents never fetch anything; they read the run folder through MCP tools, so a slow site can't stall an agent and every run can be replayed.
- **Never a false "no recalls".** A failed download or matching step says so at the top of the report. A match the agents couldn't write up is still shown, with text taken from the recall.
- **Cheap quiet weeks.** Recall versions already checked are never sent again, so a week with nothing new uses no Claude usage at all.

---

## 3. Agents

| Agent | Session | Tools | Input → Output |
|---|---|---|---|
| **receipt-reader** | its own `claude -p` | `Read` (staged images only), `save_receipt`, `receipts_status` | Purchase screenshots → products per purchase |
| **recall-matcher** | its own `claude -p` | `recall_details`, `save_stage` | Items + compact catalog (stdin) → `matches_agent.json` |
| **recall-director** (lead) | `claude -p` | `Agent`, `validate_stage` | Runbook → runs the next two, retries a failed stage once |
| **risk-analyst** | director's subagent | `get_matches`, `save_stage` | Matches + floors + candidates → `risk.json` |
| **action-writer** | director's subagent | `get_risk`, `save_stage` | Risk entries + full recall details → `report.json` |

### 3.1 recall-matcher
- Reads the household, the items and one compact JSON line per recall (title, agency category, code floor, brands, up to 15 product rows with UPCs/models/codes, vehicle make/model → years, provinces). When some items are new, items come in two lists: **known items** are compared only with recalls marked `"new": true`; **new items** with every recall.
- Calls `recall_details` for recalls the compact line doesn't settle (an engine size, a best-before range, summary-only recalls).
- Verdicts: ✅ `confirmed` (model/UPC/lot found, or the whole line is recalled), 🟠 `likely` (same product, details fit, no code to confirm; vehicles with matching make/model/year), 🔍 `check_label` (limited to codes, sizes or dates on your label; sold only elsewhere; or unsure). A non-match isn't listed.
- **Evidence:** every match quotes the recall word for word (checked in code against the recall's fields).
- **Near misses** (`ruled_out`, up to 60) are shown collapsed in the report so a wrong "not mine" can be spotted.
- **Exact-code tripwire (code):** after the matcher saves, `match.code_hit` checks every pair it was asked to compare for your item's exact UPC, model or lot in the recall's affected products. A hit the matcher didn't list is added as `confirmed`, quoting the code as the recall prints it. It only adds matches (review H2) and can be turned off.
- **Watched categories:** tags urgent/high recalls that belong to one of your free-text `watch_categories` (up to 60); code turns them into "worth knowing" candidates.

### 3.2 risk-analyst
1. **Groups matches** into entries: one per item per problem (an original recall and its update can share one).
2. **Severity**, never below the code floor (`severity.py`):

   | Level | Meaning | Code floor triggers |
   |---|---|---|
   | 🔴 **Urgent** | Stop using / don't eat / don't drive now | CFIA **Class 1**; health products **Type I**; child car and booster seats; consumer infant products; consumer choking, strangulation, suffocation, entrapment, lead or magnet/button-battery hazards; vehicle notices saying not to drive or to park outside |
   | 🟠 **High** | Stop using until fixed | CFIA Class 2; health products Type II; consumer fire, burn, electric-shock or cut hazards; vehicle airbags, brakes, steering, fuel, seat belts, wheels/tires and similar systems |
   | 🟡 **Medium** | Fix when convenient | CFIA Class 3; health products Type III; any other consumer or vehicle recall |

   Consumer hazards are searched only in the notice's own title, category, issue and instructions (not page boilerplate). The agent may raise a level (e.g. an infant product and kids under 3), never lower it.
3. **Worth knowing:** picks up to 5 urgent/high candidates (recalls in a watched category that aren't your items and weren't shown before).

### 3.3 action-writer
For each entry: a headline, **what's wrong**, **is mine affected?** (where the code is printed and the exact codes to compare; for vehicles, a VIN check), **what to do now** (2–4 steps from the notice), the **remedy**, and contact phone/link (only values from the recall). Plus a one-sentence note per worth-knowing pick.
- **Facts only from the recall and the item** (`facts.check`): every phone number, link, dollar amount and 3+ digit number must appear there. Links must be on `config/url_allowlist.txt` or a domain the recall mentions.
- **Medicine rule:** for drug and natural-health recalls the first step is exactly "Talk to your pharmacist or doctor before you stop taking it.", and no other text may add "stop taking", "discontinue", "throw away"… unless the recall itself says it.

### 3.4 receipt-reader
Reads all screenshots of one purchase together (overlapping screenshots list an item once) and saves brand, product, size, category, store and date per purchase. The schema rejects any other field, so names, addresses, payment details, order numbers and prices have nowhere to go.

---

## 4. Custom tools (local MCP server, `src/recallwatch/mcp_server.py`)

A stdio `MCPServer` (mcp 2.x), started by each `claude -p --mcp-config runs/<run>/mcp.json --strict-mcp-config`. It loads the run folder once per session. Tools appear as `mcp__recallwatch__<tool>`.

| Tool | Used by | What it does |
|---|---|---|
| `recall_details(recall_ids)` | matcher | Full details for a few recalls, within a 20k-character budget (larger tool results become files agents can't read) |
| `get_matches()` | risk-analyst | Matches with each recall's floor, household facts, worth-knowing candidates and the limit |
| `get_risk()` | action-writer | Risk entries with full recall details, phones, and whether the medicine rule applies |
| `save_stage(stage, data)` | matcher, risk-analyst, action-writer | Validates and saves `matches` / `risk` / `report`; returns field errors to fix |
| `validate_stage(stage)` | director (and `main` directly) | Is a stage saved and still consistent with the stages before it? |
| `save_receipt(receipt_id, data)` | receipt-reader | Validates and stores one purchase's products |
| `receipts_status()` | receipt-reader | Which staged purchases are still unsaved |

Permissions (`run.py`): `--permission-mode dontAsk`, explicit `--allowedTools` per session (above), and `--disallowedTools Bash Write Edit MultiEdit NotebookEdit WebFetch WebSearch Read Glob Grep` (plus `Agent`/`Task` for the matcher and receipt-reader). Agents **can't read the watchlist file**; they see items only through the prompt and tools.

---

## 5. Data

### 5.1 Recalls: recalls-rappels.canada.ca (checked 2026-12-03)

Requests use a generic User-Agent, never a personal email address. **Everything is downloaded the same way whatever you own.**

1. **Index file** (~16 MB, ~34,000 recalls): `…/opendata-donneesouvertes/HCRSAMOpenData.json`, with `NID`, `Title`, `URL`, `Organization`, `Category`, `Recall class`, `Last updated` and summary fields. Fetched once per run with a **conditional GET** (`ETag`/`Last-Modified`), so an unchanged index isn't downloaded again; cached for 6 hours. Recalls are selected by `Last updated`.

   | Group | `Organization` | Classification |
   |---|---|---|
   | Consumer | `Consumer product safety` | — (severity from the hazard text) |
   | Food | `CFIA` | `Class 1` / `2` / `3` |
   | Health | `Drugs and health products`, `Medical devices`, `Marketed health products`, `Controlled substances and cannabis` | `Type I` / `II` / `III` |
   | Vehicles | `TC` (vehicles, child car and booster seats, tires) | — |

2. **Detail page for every recall in the window.** The index has no UPCs, models, lot codes or provinces, so each page is parsed (`sources/hc.py`): *Brand(s)*, the *Affected products* table (UPC, model, code/lot/best-before columns), *Issue*, *What to do*, *Distribution* (provinces), dates, class, phone numbers. **Transport Canada pages** list `YEAR | MAKE | MODEL, …`, which becomes vehicle rows (134 of 138 recalls in the old Transport Canada CSV were also here, with identical rows; the CSV path was removed).
   - Pages are fetched at ~1 per second and cached by `NID` + last-updated date. The first 90-day run fetches ~435 pages (a few minutes, once).
   - A page that can't be fetched or parsed keeps the recall with its index fields ("details unavailable"). If more than 20% fail, the download counts as failed and the report says so.

### 5.2 The watchlist (`config/watchlist.yaml`, gitignored; `watchlist.example.yaml` is committed)
```yaml
household:
  province: "ON"                # flags food recalls distributed only elsewhere
  kids_under_3: true            # lets the risk-analyst raise infant-product severity
watch_categories: [infant products, car seats, toys]   # free text; the matcher decides what belongs

items:
  - category: car_seat
    brand: Britax
    product: B-Safe Gen2 infant car seat
    bought: 2022                # optional: model, upc and lot make matches "confirmed"
  - category: vehicle
    make: Honda
    model: CR-V
    year: 2021
```
- `recallwatch add` asks a few questions and appends an item; `recallwatch list` shows the watchlist and the receipt items. Both are plain code.
- Every item gets a code-generated `item_id` (a hash of its identifying fields).

### 5.3 What gets matched (`pipeline.select_to_match`)
- The download window is **90 days**, or further back if the last complete download is older (a failed download's days are fetched again).
- A recall goes to the matcher if its **version** (last-updated date, plus `|summary` when only the index summary was available) hasn't been checked yet; then every item is compared with it.
- If some items are **new**, already-checked recalls in their lookback are sent too, marked so only the new items are compared with them. Lookback: 30 days before the purchase date for a receipt item, the full 90 days for a watchlist item.
- A summary-only recall counts as checked after 3 runs; if its page loads later, it's matched again with full details.

### 5.4 Receipts (`receipts/`, gitignored)
Each purchase is a folder named with its date (`receipts/2026-11-20/`, `receipts/2026-11-27 costco/`); loose images also work. A purchase is read once (identified by a hash of its images; hashes are cached by size and modification time). Adding a screenshot re-reads the folder and replaces its items. HEIC is converted with `sips`. Staged copies are deleted after reading. Items live in `data/receipt_items.json`, are merged into each run (one item per product, latest purchase), and expire by category. `recallwatch promote <id>` copies one into the watchlist.

### 5.5 State (`data/state.json`)
One file: the last complete download per source, item ids ever checked, checked recall versions, summary-only tries, every reported match (written up and open, dismissed, or **pending** when its write-up failed) and worth-knowing notes already shown. Older `state.json` + `seen.json` + `open_matches.json` files are migrated on first load (kept as `*.bak`). `data/run.lock` (an OS `flock`) allows one run at a time; `dismiss` takes it too.

---

## 6. Data contracts (`src/recallwatch/schemas.py`, Pydantic v2)

```python
Recall        # recall_id "HC-<NID>", publisher HC|CFIA|TC, group consumer|food|health|vehicles, title, url,
              # category, company, brands, issue, what_to_do, products[{brand,name,size,upcs,models,codes}],
              # affected_text, provinces, phones, official_class, vehicles[{make,model,year}], published,
              # last_updated, details_available, raw_text, severity_floor, floor_reason
Item          # category, brand, product, model, upc, lot, make, year, bought, size, source watchlist|receipt,
              # purchased, item_id
AgentMatchesStage   # the matcher's save: matches[{item_id, recall_id, verdict, evidence_quote, reason}],
                    # ruled_out[{item_id, recall_id, reason}], worth_knowing[{recall_id, category, reason}]
Match         # matches.json, written by code: id "m1", item_id, recall_id, verdict, evidence_quote, reason,
              # outside_province, updated
RiskStage     # entries[{entry_id, match_ids, severity urgent|high|medium, severity_reason}],
              # worth_knowing[{recall_id, severity urgent|high, reason}]
ReportStage   # entries[{entry_id, headline, whats_wrong, is_mine_affected, what_to_do_now[],
              # remedy, contact_phone, contact_url}], worth_knowing[{recall_id, headline, summary}]
ReceiptStage  # is_receipt, purchase_date, store, items[{category, brand, product, size}] (extra fields forbidden)
```

---

## 7. Quality and safety gates

| Layer | Type | Checks |
|---|---|---|
| 1. Parsing | Code | Every recall kept; a page that fails is "details unavailable", never dropped; >20% failures = failed download |
| 2. Matcher output | Code | Real item and recall ids, no duplicates, quote word for word in the recall, watched categories real |
| 2b. Exact-code tripwire | Code | An exact UPC/model/lot hit the matcher didn't list is added as a match |
| 3. Severity floor | Code | Risk entries and worth-knowing picks can't go below the floor |
| 4. Coverage | Code | Every match in exactly one risk entry; one report entry per risk entry; stale stages detected (`validate_stage`) |
| 5. Fact check | Code | Phones, links, amounts and numbers must come from the recall or the item; URL allowlist |
| 6. Medicine rule | Code | Required first step; no unsupported stop/discard wording |
| 7. Fallback cards | Code | Any match without agent text is shown from the recall's own fields (with the medicine step) |
| 8. Warnings + disclaimer | Template | Failed download/matching/write-up said at the top; "This is a helper, not an official notice" on every report |

---

## 8. Report design (Markdown, `templates/report.md.j2`)

```markdown
# Recall Watchdog — 2026-12-03
Recalls from 2026-09-04 to 2026-12-03 · 38 items checked · 435 recalls in the window
Sources: ✅ Health Canada / CFIA / Transport Canada

**🔴 1 urgent · 🔍 1 to check · 📌 2 still open**

## 🔴 URGENT — Britax B-Safe car seats: carry handle can detach
**Your item:** Britax B-Safe Gen2 infant car seat · ✅ Confirmed
**What's wrong:** … **Is mine affected?** … **What to do now** - [ ] … **Remedy:** … **Contact:** …
**Official notice:** [link]
<details><summary>Why we think this matches</summary> verdict, quote, severity reason </details>

## 📌 Still open (reported earlier)            ← until `recallwatch dismiss RECALL_ID [ITEM_ID]`
<details><summary>Looked at and ruled out (n)</summary> near misses </details>
## Worth knowing (your watched categories)
_This is a helper, not an official notice. …_
```

- Cards are sorted by severity; "📍 sold outside your province" and "🔄 Updated recall" flags are added by code.
- **No new matches:** "✅ No new recalls matched your N items", with how many recalls were checked.
- **Notification:** urgent → sound + "🔴 Urgent recall: <item>"; otherwise a quiet summary.

---

## 9. Runner and code layout

```
main.py         CLI: run (default) [--since D (debug, records nothing)] [--dry-run] [--no-open] [--no-receipts]
                | add | list | promote ITEM_ID | dismiss RECALL_ID [ITEM_ID]; the run orchestrator
pipeline.py     prepare, select_to_match, finish_matching, record, snapshot_open, clean (code steps)
run.py          builds and launches the three claude -p sessions; stream-json logs (redacted), timeout
catalog.py      the matcher's compact catalog and prompt
mcp_server.py   the MCP tools (§4); stages.py: what agents read and the checks on what they save
sources/hc.py   index + detail-page parser (all agencies) with caches
severity.py     floors · facts.py fact checks and medicine rule · match.py province flag, worth-knowing picks
watchlist.py    load/validate/add/list · receipts.py receipt folders, staging, storage, expiry
render.py       report context, Markdown, notification text · notify.py macOS notification
state.py        data/state.json, migration, run lock · trace_hook.py SubagentStop hook → trace.jsonl
schemas.py      contracts (§6) · config.py paths (RECALLWATCH_HOME moves data/runs/output) and settings
```

The `claude -p` command: no `ANTHROPIC_API_KEY`, `--agent <name>`, `--model` from the agent's `model:` line, `--strict-mcp-config`, `dontAsk`, the allow and deny lists, `--max-budget-usd 2`, `--output-format stream-json --verbose`, a 25-minute watchdog.

- **Short-circuits:** no new recall versions and no new items → no matcher call; nothing to write up and no worth-knowing candidates → no director call.
- **State:** saved whenever matching finished, even if the download partly failed or the write-up failed (unwritten matches become pending and only the write-up is redone). Nothing is saved after a failed matching call, a `--since` run or a dry run.
- **Pruning:** run folders and cached pages older than `[runs] keep_days` (90) are deleted after every run.
- **Runtime:** Python 3.12 (`.venv` + `pip install -e .`, or `uv`). Dependencies: `mcp`, `pydantic`, `httpx`, `beautifulsoup4`, `pyyaml`, `jinja2`.

---

## 10. Project layout

```
recall-watchdog/
├── README.md · pyproject.toml           ← entry point `recallwatch`
├── docs/                                ← this plan, use cases, sequence diagrams, reviews
├── .claude/
│   ├── settings.json                    ← the SubagentStop trace hook
│   └── agents/ (recall-matcher, recall-director, risk-analyst, action-writer, receipt-reader).md
├── prompts/director_runbook.md
├── config/ (pipeline.toml, url_allowlist.txt, watchlist.example.yaml, watchlist.yaml ← gitignored)
├── src/recallwatch/                     ← §9
├── templates/report.md.j2
├── tests/ (+ fixtures: real recall pages, real Instacart screenshots)
├── receipts/                            ← your screenshots (gitignored)
├── data/ (state.json, receipt_items.json, receipts_index.json, cache/) ← gitignored
├── runs/<run>/                          ← gitignored
└── output/                              ← gitignored
```

A run folder holds `meta.json` (counts, sources, costs), `recalls.json`, `catalog.jsonl`, `watchlist.json`, `mcp.json`, the stages (`matches_agent.json`, `matches.json`, `risk.json`, `report.json`), `open_matches.json`, and the agent logs (`*_stream.jsonl`, `trace.jsonl`).

---

## 11. Evaluation

Offline tests (no Claude usage) cover the parsers on saved real pages, every code rule, the run flow with fake agents, and the receipt pipeline on real screenshots. Two live, opt-in evals use Claude:

- **Matching eval** (`evals/run_matching_eval.py`, details in [`evals/README.md`](../evals/README.md)): 46 labelled items (34 must-match pairs, 12 hard negatives, a planted prompt injection) against all 435 real recalls of one 90-day window, through the production catalog, prompt and `claude -p` command. On 2026-12-03 **Sonnet found 34/34 with 100% precision on both runs** and resisted the injection. **Haiku found 33/34**: it missed both times the one product listed past the catalog's 15-row cut-off, and it marked most matches "check your label". So Sonnet stays the matcher.
- **Receipt-reader test** (`tests/test_live_receipts.py`, `RECALLWATCH_LIVE=1`): the real screenshots vs. `expected.json`.

Still to add: a second labeller and more households; severity agreement with hand labels; source-failure simulations; a director eval.

---

## 12. Usage and runtime

No per-token bill. A week with no new recall versions and no new items **doesn't start `claude -p` at all**; a normal week sends a few thousand tokens to the matcher; the first run checks all 90 days (~61k tokens). `--max-budget-usd 2` caps each session. Runtime: under a minute to download (a few minutes on the first run), plus 1–3 minutes when agents run.

---

## 13. Risks

| Risk | Mitigation |
|---|---|
| A real recall is missed | Matcher told misses are worse than false alarms; `check_label` for unsure cases; near misses shown; exact-code tripwire; recall measured by the matching eval (§11) |
| Too many false alarms | Word-for-word evidence; confidence labels; precision to be measured |
| Severity understated | Code floors from official classes and specific hazards; agents can only raise |
| Wrong phone number, link or code | Fact check against the recall; URL allowlist |
| Harmful medical advice | Medicine rule in code; disclaimer on every report |
| Government formats change | Tests on saved real pages; unreadable pages kept as "details unavailable"; >20% failures reported |
| Scraping is slow or blocked | ~1 request a second; caches; conditional index download; a failed download's days are fetched again |
| Late or updated notices | Selection by last-updated version; updated notices shown again, marked "Updated" |
| Your data leaks | Watchlist, receipts, data and runs gitignored; receipt schema has no personal fields; stream logs redact images and receipt payloads |
| Prompt injection via recall or receipt text | No shell, write or web tools; schema- and code-checked outputs; untrusted-data rules in every prompt |
