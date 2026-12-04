# Recall Watchdog — Multi-Agent Pipeline · Planning Doc

> **Out of date in places (2026-12-03).** The adversarial-review changes (`docs/ADVERSARIAL_REVIEW.md`, "Status") changed some of what's described here: vehicles now come from the recalls-rappels index and pages (no Transport Canada CSVs); there is one state file, `data/state.json` (no `seen.json` / `open_matches.json`); matches are one list `matches.json` with ids `m1…` (no `pairs.json`, no `food-1` ids); the window is always 90 days (no 7-day overlap); and `recallwatch open`, `receipts` and `clean` were removed. Where this document and the code disagree, the code and README are right.

_Created 2026-12-03 · v3 (2026-12-03): Canada only, Markdown report; **data sources checked against the live government feeds** (§5); a scope for today (§0) · Status: ready to build · Same architecture as `../news-digest`_

## 0. Build today (v1) vs. later

| Today (v1, end-to-end run) | Later (v1.1+) |
|---|---|
| All 3 sources (§5), the prefilter, 4 parallel judges, risk-analyst, action-writer, Markdown report, notification | The full matching eval set (~200 recalls) and Sonnet vs. Haiku comparison |
| `confirm_match`, severity floors, `check_action_facts`, the medicine rule | Injection and source-failure eval suites |
| Unit tests for the parsers, prefilter, floors and fact checks; a **small fixture set of ~10 real recalls** | `--resume-from`, README polish |
| `add` / `list` commands and your real watchlist | |

Done today means: `uv run recallwatch` gives a correct 90-day report. It's built and tested with the example watchlist; you fill in `config/watchlist.yaml` (or use `recallwatch add`) before your real run. `uv` and `terminal-notifier` are installed with Homebrew (decided 2026-12-03).

**Receipts (v1.1, added 2026-12-03):** put each purchase's Instacart/receipt screenshots into a date folder, `receipts/YYYY-MM-DD[ label]/`. All images in a folder are read together as one purchase, and the folder date is the purchase date. Adding an image makes that folder be re-read, replacing its items. A separate `claude -p` call runs the **receipt-reader** agent. It can `Read` only this run's staged copies (HEIC is converted with `sips`) and saves through `save_receipt`. That schema forbids extra fields, so there's nowhere to put names, addresses, payment details, order numbers or prices. Items go into a separate list (`data/receipt_items.json`) that's merged into each check. Food expires after 183 days and health products after 730 days; everything else never expires. New receipt items trigger the full 90-day window. `recallwatch receipts` (and `list`) show them grouped by purchase date, and `recallwatch promote <id>` copies one into the watchlist.

**Matching redesign (2026-12-03, later):** the code prefilter and the 4 parallel match-judges were replaced by ONE `recall-matcher` call (Sonnet) that reads every item and a compact line per recall and saves only matches, each with a word-for-word quote. Code no longer matches anything; it checks the matcher's output, applies severity floors, and runs the risk-analyst → action-writer step as before. Sections §3.1, §4 (`find_candidates`, `confirm_match`) and §5.4 (prefilter) describe the old design. See docs/CODE_REVIEW.md §2a.

**How v1 differs from the design below (2026-12-03):**
- `confirm_match`, `severity_floor` and `check_action_facts` aren't separate agent tools. Code applies them **inside `save_stage`**, so agents can't skip them. Code-found matches, severity floors and fact checks are computed before or at save time, which also means fewer agent steps.
- Agent tools are `find_candidates`, `get_matches`, `get_risk`, `save_stage` and `validate_stage`. Agents have **no** `Read`, `Bash`, `Write` or web tools. The report is rendered by code, not by `render_report`.
- HTML parsing uses `beautifulsoup4`. Child car-seat and tire recalls come from Transport Canada records on the Health Canada site (category "Child Car Seat" / "Tire"), because they aren't in the vehicle CSVs.
- Pairs already judged on an earlier run, and recalls that haven't changed since, are skipped (`data/seen.json`).


## 1. Goal

You keep a simple **watchlist of things your household owns**: car seats, cribs, strollers, toys, appliances, cars, foods you buy often, over-the-counter medicines and medical devices. When you run it, a **lead agent coordinates specialist subagents** that:

1. **Pull every new Canadian recall** from free Government of Canada sources since the last run.
2. **Match recalls against your watchlist.** Code finds candidates; agents read the recall text and decide whether *your* model, lot or year is affected.
3. **Rate how urgent each match is**: "stop using now", "do not eat", or just "fix when convenient".
4. **Write plain-English action steps** for each match: what's wrong, how to check your label, what remedy you get (refund, repair, replacement) and who to contact.
5. Produce a **Markdown report** and a **notification**. Urgent matches get a loud alert; "no recalls for your 27 items" gets a quiet one.

| Scope | Value |
|---|---|
| Audience | Adults (parents and households) |
| Country | **Canada only** (English feeds) |
| Output | `output/YYYY-MM-DD.md` |
| Trigger | On demand: `uv run recallwatch` (suggested once a week), which starts **`claude -p`** |
| Billing | **Your Claude Code subscription.** No Claude API key. All data sources are free open-government data with no key |
| Your data | `config/watchlist.yaml`, **gitignored**. Recalls are downloaded in bulk and matched on your computer (§5) |
| Notification | `terminal-notifier`. Clicking it opens the report |

### Decisions log

| # | Decision | Choice |
|---|---|---|
| 1 | Framework | Same as the other projects: **`claude -p`** + subagents in `.claude/agents/*.md` + a local Python **MCP server** + **hooks** for tracing. No Claude API, no Agent SDK |
| 2 | Country | **Canada only**: Health Canada, CFIA and Transport Canada recalls |
| 3 | Sensitive data | **No accounts, email, VINs or allergy info.** The watchlist is a plain file you write, kept out of git. **Receipts (added 2026-12-03):** screenshots in a gitignored folder; the receipt-reader agent reads the whole image (your choice), but only products, sizes, categories, store and date are stored |
| 4 | Matching | **Code finds candidates, agents judge them, code confirms what it can.** Every match shows its confidence and the quote from the recall that supports it |
| 5 | Missing vs. false alarms | **Missing a real recall is worse than a false alarm.** Uncertain cases are shown as "Check your label", never silently dropped |
| 6 | Severity | **Code sets a minimum** from official fields (CFIA Class 1, health-product Type I, car seats); agents can raise severity, never lower it |
| 7 | Medicine | The report **never tells you to stop a prescription medicine.** It says to talk to a pharmacist or doctor first |
| 8 | Report | **Markdown only** |
| 9 | First run | Looks back **90 days** |
| 10 | Models | **Sonnet** for every agent; the judges move to Haiku only if the eval shows no loss in catching recalls |
| 11 | Repo | Local git for now, public GitHub repo later; `watchlist.yaml`, `data/`, `runs/`, `output/` gitignored |

---

## 2. Architecture

```
uv run recallwatch  ──►  Python wrapper: loads watchlist, reads data/state.json (last run date),
                          downloads all recalls in the window (code), runs the prefilter, then runs
                          │  claude -p --agent recall-director --mcp-config config/mcp.json ...
                          ▼
                ┌──────────────────────────┐
                │  LEAD: recall-director   │  (fixed runbook; delegates via the Agent tool)
                └────────────┬─────────────┘
       ┌─────────────────┬───┴──────────────┬───────────────────┐   ① parallel fan-out
       ▼                 ▼                  ▼                   ▼
  match-judge       match-judge        match-judge         match-judge
  (consumer:        (food:             (health:            (vehicles:
   Health Canada)    CFIA)              Health Canada       Transport Canada,
                                        drugs/devices/NHP)  incl. car seats & tires)
   find_candidates → read recall text vs. your item → verdict + evidence quote
   → confirm_match (code) → save_stage("matches_<group>")
       └─────────────────┴────────┬─────────┴───────────────────┘
                                  ▼   validate_stage ✔
                          ② risk-analyst
            merge duplicates · severity (≥ code floor)
            · pick "worth knowing" recalls for your watched categories → risk.json
                                  ▼   validate_stage ✔
                          ③ action-writer
            plain-English steps per match · check_action_facts (code) → report.json
                                  ▼
            render_report (code): Markdown → notify (urgent = loud) → open
```

### Design principles
- **The lead coordinates and doesn't judge recalls.** It runs `prompts/director_runbook.md`, checks each stage with `validate_stage` and retries a failed stage **once** with the error.
- **Typed handoffs, not chat.** Each subagent saves with `save_stage`, which checks a **Pydantic schema** first.
- **Least privilege.** No subagent has `Bash`, `Write`, `Edit`, `WebFetch` or `WebSearch`. Recall text is **untrusted input**.
- **Privacy by design.** Recalls are pulled **in bulk by date** and matched on your computer. Agencies never see what you own. 
- **Code does the repeatable and checkable work.** Fetching, normalizing, fuzzy prefiltering, exact model/UPC/lot matching, severity floors, fact checks on action steps and rendering are plain Python. Agents only do the judgment calls (reading messy "affected products" text) and the writing.
- **Each source fails on its own.** If one source is down, the report says so at the top ("Transport Canada recalls couldn't be checked this time") instead of looking like "no recalls".

---

## 3. Agents

| Agent | Model | Tools | Input → Output |
|---|---|---|---|
| **recall-director** (lead) | Sonnet | `Agent`, `validate_stage`, `Read` | Runbook → coordinates the run |
| **match-judge** ×4, in parallel | Sonnet | `find_candidates`, `confirm_match`, `save_stage`, `Read` | Source group → `matches_<group>.json` |
| **risk-analyst** | Sonnet | `severity_floor`, `save_stage`, `Read` | 4 match files → `risk.json` |
| **action-writer** | Sonnet | `check_action_facts`, `save_stage`, `render_report`, `Read` | `risk.json` → `report.json` → Markdown |

### 3.1 match-judge (one definition, run four times in parallel)
- Calls `find_candidates(group)`. Code returns **pairs of (watchlist item, recall)** that passed the prefilter (§5.4), plus the full recall text: product, affected models, UPCs, lot codes, "best before" dates, dates sold, hazard and what to do.
- For each pair, reads the recall and decides:
  - ✅ `confirmed`: your item's model, UPC or lot appears in the affected list, **or** the recall covers the whole product line and your item is in it.
  - 🟠 `likely`: the brand and product match and the details fit (e.g. sold in the dates you bought it), but your watchlist doesn't have the model number to confirm.
  - 🔍 `check_label`: the same brand and a similar product, but the recall is for specific models, sizes or codes you need to check. The report tells you where to find the label.
  - ❌ `no_match`: a different product (e.g. the same brand but a recall for its bottles when you own its stroller). A reason is always given and logged.
- **Evidence:** each verdict except `no_match` must include a **word-for-word quote** from the recall.
- Calls `confirm_match(pair_id)`. Code looks for your exact model number, UPC or lot code in the recall text. If it finds one, the verdict becomes `confirmed (code-verified)`. If the agent said `no_match` but code found an exact code, **the code wins** and the pair is raised to `check_label` for a human to look at.
- **Food group:** CFIA recalls are often by brand + size + UPC + best-before date, and often distributed only in some provinces. The judge notes the provinces; your province is in the watchlist (§5.3), so a recall outside it becomes `check_label` ("sold in Quebec only"), not dropped.
- **Vehicles group:** Transport Canada records list make, model and year ranges, so the judge mostly checks details in the notice ("only vehicles with the 2.0L engine", "built between …").

### 3.2 risk-analyst
1. **Merges duplicates.** A company can update or expand an earlier recall. Those become one entry with all notices listed.
2. **Severity**, with a code floor from `severity_floor(recall)`:

   | Level | Meaning | Code floor triggers |
   |---|---|---|
   | 🔴 **Urgent** | Stop using / don't eat / don't drive now | CFIA **Class 1** (health hazard classification); health products **Type I**; any **child car seat**, crib, bassinet or infant sleep product; consumer hazards of death, choking, strangulation, suffocation, fire or burn; vehicle notices saying not to drive or to park outside |
   | 🟠 **High** | Stop using until fixed; remedy available | CFIA Class 2; health products Type II; other consumer injury hazards; vehicle airbags, brakes, steering, fuel leaks, fire |
   | 🟡 **Medium** | Get it fixed when convenient | CFIA Class 3; health products Type III; other vehicle recalls |
   | ⚪ **Info** | Only "worth knowing" items (not your exact product) | — |

   The agent can raise a level (e.g. "this is a high chair and you listed kids under 3") but **never lower it below the floor**. Each level comes with a one-line reason.
3. **"Worth knowing" section.** Picks up to 5 **urgent or high** recalls that aren't matches but fall in categories you chose to watch (`watch_categories`, e.g. `infant_products`, `car_seats`).
4. Saves `risk.json`, sorted by severity.

### 3.3 action-writer
For each match, writes:
- **What's wrong** (1–2 sentences, from the recall's hazard text).
- **Is mine affected?** How to check: where the model number, UPC or lot code is printed (from the recall when given, otherwise "on the label or bottom of the product"), and the exact codes to compare.
- **What to do now:** stop using, don't eat, return to the store, etc., exactly as the notice says.
- **The remedy:** refund, repair kit, replacement or free dealer repair.
- **Contact:** the company's phone number and website, and the official recall page link.
- **Medicine rule:** for any drug or natural health product recall, the first step is always "**Talk to your pharmacist or doctor before you stop taking it.**" `check_action_facts` enforces this in code.
- Calls `check_action_facts(text, recall_id)`. Every **phone number, URL, model number, UPC, lot code, date and dollar amount** in the text must appear in the recall record. URLs must be on an allowlist (`canada.ca` and its subdomains, `recalls-rappels.canada.ca`, `tc.canada.ca`, `inspection.canada.ca`, or a company domain the recall itself gives). It then calls `render_report`.

---

## 4. Custom tools (local MCP server, `src/recallwatch/mcp_server.py`)

A stdio **MCPServer** (mcp 2.x) server started by `claude -p --mcp-config config/mcp.json --strict-mcp-config`. Tools appear as `mcp__recallwatch__<tool>`.

| Tool | Who uses it | What it does |
|---|---|---|
| `find_candidates(group)` | match-judge | Reads the group's recalls already downloaded by the wrapper and the prefilter's pairs (§5.4); returns candidate pairs with recall text |
| `confirm_match(pair_id)` | match-judge | Looks for the item's exact model, UPC or lot code in the recall text (normalized: no spaces or dashes, same case); returns `found` + location |
| `severity_floor(recall_id)` | risk-analyst | The minimum severity from official fields (§3.2 table) |
| `check_action_facts(text, recall_id)` | action-writer, lead | Phone numbers, URLs, codes, dates and amounts must come from the recall; URL allowlist; medicine rule |
| `save_stage(stage, json)` | all subagents | Pydantic check, then writes `runs/<run>/<stage>.json` |
| `validate_stage(stage)` | lead | Re-checks a saved stage: schema, evidence quotes present, severity ≥ floor, all source groups reported |
| `render_report()` | action-writer | `report.json` → Markdown via a Jinja template |

Permissions (CLI flags, as in news-digest):
- `--permission-mode dontAsk`
- `--allowedTools "mcp__recallwatch__*" Agent "Read(./runs/**)"`
- `--disallowedTools Bash Write Edit WebFetch WebSearch "Agent(fork)"`
- Subagents' frontmatter `tools:` lists don't include `Agent`, so only the director can start other agents.

Agents **can't read the watchlist file directly**. They only see the items that `find_candidates` pairs with a recall.

---

## 5. Data sources (Canada, all free open data, **checked 2026-12-03**)

Requests use a generic User-Agent that names the project and its public repo URL, never a personal email address. **Everything is downloaded the same way whatever you own**, so the government never learns what's on your watchlist.

### 5.1 Health Canada + CFIA: "Recalls and Safety Alerts"

| Group | `Organization` value in the data | Classification |
|---|---|---|
| **Consumer** | `Consumer product safety` | — (severity from the hazard text) |
| **Food** | `CFIA` | `Class 1` / `Class 2` / `Class 3` |
| **Health** | `Drugs and health products`, `Medical devices`, `Marketed health products` | `Type I` / `Type II` / `Type III` |

Two steps:
1. **Index file** (one download, ~16 MB, updated continually): `recalls-rappels.canada.ca/sites/default/files/opendata-donneesouvertes/HCRSAMOpenData.json`. A list of ~34,000 recalls with `NID`, `Title`, `URL`, `Organization`, `Product`, `Issue`, `What you should do` (often empty), `Category`, `Recall class`, `Last updated`, `Archived`. The window is selected by `Last updated`. Transport Canada records also appear here; they're skipped, because §5.2 has better vehicle data.
2. **Detail page for every recall in the window** (`URL` field, HTML). The index has **no UPCs, model numbers, lot codes or provinces**, so the code parses each page's sections: *Brand(s)*, *Affected products* table (Brand, Product, Format/size, **UPC**, **Code**: e.g. best-before or lot), *What to do*, *Distribution* (provinces), *Original published date*, *Recall date*, *Recalling firm*, *Recall class*, *Identification number*, and contact phone numbers.
   - Pages are fetched at about 1 per second and **cached by `NID`**, so only new or updated recalls are fetched on later runs. The first 90-day run fetches a few hundred pages (a few minutes, once).
   - If a page's layout changes and parsing fails, the recall is still kept with its index fields and marked "details unavailable", so it's never silently dropped.

### 5.2 Transport Canada: Vehicle Recalls Database

| File | Updated | Used for |
|---|---|---|
| `opendatatc.tc.canada.ca/vrdb_60days_daily.csv` | Daily | Every run (last 60 days) |
| `opendatatc.tc.canada.ca/vrdb_full_monthly.csv` | Monthly | First run only, to cover days 61–90 |

Each row is one recall × make × model × year: `RECALL_NUMBER_NUM`, `YEAR`, `MAKE_NAME_NM`, `MODEL_NAME_NM`, `CATEGORY_ETXT` (Car, SUV, Light Truck & Van, Equipment…), `SYSTEM_TYPE_ETXT` (Engine, Brakes, Air bags…), `NOTIFICATION_TYPE_ETXT`, `COMMENT_ETXT` (full English text with *Issue*, *Safety Risk*, *Corrective Actions*), `RECALL_DATE_DTE`, `LAST_UPDATE_DATE`, `MANUFACTURER_NAME_NM`. Rows are grouped by recall number.

**Child car seats:** to be confirmed while building. They're expected under a child-restraint or `Equipment` category in the Transport Canada files; Health Canada consumer recalls also cover some infant products. Whichever has them is matched, and car-seat recalls get the Urgent floor.

### 5.3 The watchlist (`config/watchlist.yaml`, gitignored; `watchlist.example.yaml` is committed)
```yaml
household:
  province: ON                  # used only to flag food recalls distributed elsewhere
  kids_under_3: true            # raises severity for infant products
watch_categories: [infant_products, car_seats]

items:
  - category: car_seat
    brand: Graco
    product: 4Ever DLX 4-in-1
    model: "2074608"            # optional but makes matches "confirmed"
    bought: 2024
  - category: food
    brand: President's Choice
    product: frozen mango chunks
  - category: medicine
    brand: Children's Tylenol
    product: oral suspension
  - category: vehicle
    make: Honda
    model: CR-V
    year: 2021
```
- `uv run recallwatch add` asks a few questions and appends an item. `uv run recallwatch list` shows the watchlist. Both are plain code, with no agent.
- Every item has a code-generated `item_id`; agents only see the item fields needed for matching.

### 5.4 Prefilter (code, `match.py`, unit-tested)
- Normalizes brand names (lowercase, strip "Inc.", "Ltd.", "®", punctuation, accents) and uses an **alias table** (`config/brand_aliases.yaml`, e.g. "President's Choice" ↔ "PC" ↔ "Loblaw").
- A pair becomes a candidate if **any** of: fuzzy brand score ≥ 85 (`rapidfuzz`) against the company, brand, title or product text; the exact model or UPC appears anywhere; for food, the product words overlap strongly; for vehicles, make + model match and your year is in the range. Watch-category hits go to "worth knowing", not to matches. Matching uses the parsed *Affected products* table and the free text; UPCs are compared digits-only (the site prints them with spaces, e.g. `0 60383 02484 0`).
- The prefilter is deliberately **loose**: the agents remove false positives, and the eval measures how many real recalls the prefilter misses (target: none).

### 5.5 Windows and state
- **First run** looks back **90 days** (`--since` overrides).
- Health Canada/CFIA records are selected by `Last updated`; Transport Canada by `LAST_UPDATE_DATE`.
- Later runs fetch from the last successful run, minus a **7-day overlap** in case a notice is published or updated late. Already-reported recalls are skipped using `data/seen.json` (an **updated** notice for a reported recall is shown again, marked "Updated").

---

## 6. Data contracts (`src/recallwatch/schemas.py`, Pydantic v2)

```python
class Recall:              # normalized, written by code to runs/<run>/recalls_<group>.json
    recall_id, publisher: Literal["HC","CFIA","TC"], group, published, last_updated, updated: bool, title, company,
    details_available: bool,   # False if the detail page couldn't be parsed
    products: list[{brand, name, size, models: list[str], upcs: list[str], codes: list[str]}],
    hazard, what_to_do, provinces: list[str] | None, contact: {phone, url}, official_url,
    official_class: str | None,   # CFIA "Class 1/2/3", health products "Type I/II/III"
    vehicle: {make, model, years: list[int], component} | None, raw_text

class MatchVerdict:        # matches_<group>.json → list
    pair_id, item_id, recall_id,
    verdict: Literal["confirmed","likely","check_label","no_match"],
    code_verified: bool, evidence_quote: str | None, reason

class RiskEntry:           # risk.json → matches + worth_knowing
    entry_id, recall_ids: list, item_id | None, verdict, severity: Literal["urgent","high","medium","info"],
    severity_floor, severity_reason

class ReportEntry:         # report.json
    entry_id, severity, headline, whats_wrong, is_mine_affected, what_to_do_now: list[str],
    remedy, contact: {phone, url}, official_urls: list[str], evidence_quote
    # + report-level: run_window, items_checked, sources_ok: dict[publisher, bool], no_match_count
```

---

## 7. Quality and safety gates

| Layer | Type | Checks |
|---|---|---|
| 1. Normalization | Code | Every record has an ID, date, publisher and official URL; bad records logged, not dropped silently |
| 2. Loose prefilter | Code | Fuzzy brand + exact model/UPC + vehicle year range + category; measured for misses in evals |
| 3. Agent verdict + evidence | LLM | A verdict for every pair; a word-for-word evidence quote for every non-`no_match` |
| 4. `confirm_match` | Code | Exact code found → `confirmed (code-verified)`; agent `no_match` overridden to `check_label` when an exact code is found |
| 5. Severity floor | Code | Agents can only raise severity |
| 6. `check_action_facts` | Code | Phone numbers, URLs, codes, dates and amounts must come from the recall; URL allowlist; medicine rule |
| 7. Coverage gate | Lead + harness | All 4 groups reported; a failed source is shown as a **warning at the top**, never as "no recalls" |
| 8. Disclaimer | Template | "This is a helper, not an official notice. Always check the official recall page at recalls-rappels.canada.ca or Transport Canada." on every report |

---

## 8. Report design (Markdown)

`output/YYYY-MM-DD.md`, readable in a terminal, any Markdown viewer, or pasted into notes:

```markdown
# Recall Watchdog — 2026-12-03
Recalls from 2026-11-26 to 2026-12-03 · 27 items checked · 61 new recalls
Sources: ✅ Health Canada · ✅ CFIA · ✅ Transport Canada

**🔴 1 urgent · 🟠 1 high · 🔍 2 to check**

## 🔴 URGENT — Graco 4Ever DLX car seat
**Your item:** Graco 4Ever DLX 4-in-1 (model 2074608) · ✅ Confirmed (model number found in the recall)

**What's wrong:** …
**Is mine affected?** Check the white label on the back of the seat. Affected models: `2074608`, `2074609`.
**What to do now**
- [ ] …
**Remedy:** …
**Contact:** 1-800-… · company site · [Official recall notice](https://recalls-rappels.canada.ca/…)

<details><summary>Why we think this matches</summary> … evidence quote … </details>

---
## Worth knowing (your watched categories)
…
---
_This is a helper, not an official notice. …_
```

- Cards are sorted by severity. Codes to compare are in `code` formatting so they stand out.
- **No matches:** a short report: "✅ No recalls matched your 27 items this week. We checked 61 new recalls from Health Canada, CFIA and Transport Canada."
- **Notification:** urgent → sound + "🔴 Urgent recall: Graco car seat"; otherwise a quiet summary. Clicking opens the `.md` file in your default Markdown app.

---

## 9. Runner: Python wrapper + `claude -p`

```
main.py         CLI: run (default) | add | list | --since YYYY-MM-DD | --group <g> | --dry-run | --resume-from <stage>
run.py          builds and launches claude -p; parses stream-json events
mcp_server.py   FastMCP server (§4)
sources/        hc_index.py (JSON index), hc_detail.py (detail-page parser + NID cache), tc_vehicles.py (daily + monthly CSV) — tests on saved real pages and files
match.py        normalization, aliases, prefilter, confirm_match
severity.py     severity floors
facts.py        check_action_facts
watchlist.py    load/validate/add/list (Pydantic)
schemas.py      contracts (§6)
render.py       Markdown rendering
notify.py       terminal-notifier + open
state.py        data/state.json (last run), data/seen.json (recall IDs + last-updated dates)
hooks/trace.py  hook script → runs/<run>/trace.jsonl
```

The command is the same shape as news-digest §9: `env -u ANTHROPIC_API_KEY`, `--agent recall-director`, `--strict-mcp-config`, `dontAsk`, the allow and deny lists above, `--max-budget-usd 2`, `--output-format stream-json --verbose`. It never uses `--bare`.

- **Before `claude -p` starts**, the wrapper downloads all sources in code and writes `recalls_<group>.json` and the candidate pairs. A slow source never stalls an agent, and every run can be replayed.
- **Short-circuit:** if the prefilter finds **zero candidates and no "worth knowing" items**, the wrapper skips `claude -p` and writes the "no matches" report directly. That uses none of your Claude usage.
- **State is updated only after a successful run**, so a failed run's window is checked again next time.
- **Runtime:** Python 3.12 via `uv`. Dependencies: `mcp`, `pydantic`, `httpx`, `selectolax` (HTML parsing), `rapidfuzz`, `pyyaml`, `jinja2`.

---

## 10. Project layout

```
recall-watchdog/
├── docs/PLAN.md
├── pyproject.toml                       ← entry points `recallwatch`, `recallwatch-eval`
├── .claude/
│   ├── settings.json                    ← hooks only
│   └── agents/ (recall-director, match-judge, risk-analyst, action-writer).md
├── prompts/director_runbook.md
├── config/
│   ├── mcp.json
│   ├── pipeline.toml                    ← models, windows, budget
│   ├── watchlist.example.yaml           ← committed
│   ├── watchlist.yaml                   ← YOUR items (gitignored)
│   ├── brand_aliases.yaml
│   └── url_allowlist.txt
├── src/recallwatch/                     ← §9
├── templates/report.md.j2
├── data/ (state.json, seen.json, cache/) ← gitignored
├── evals/
├── tests/
├── runs/<run>/                         ← gitignored
└── output/                              ← gitignored
```

---

## 11. Evaluation

Run with `uv run recallwatch-eval` on **recorded** Canadian recall data (real past recalls saved as fixtures), so results are repeatable. Results go to `evals/results/<date>.json` (gitignored).

- **Matching set:** a test watchlist of ~40 items and ~200 real past Canadian recalls, with ~30 labeled true matches. These include tricky cases: same brand but a different product, model ranges, UPC + best-before food recalls, recalls distributed in one province, car seats, vehicle year ranges, and an updated recall.
  - **Recall (catching real recalls): target 100% surfaced as `confirmed`, `likely` or `check_label`.**
  - **Precision:** target ≥ 80% of `confirmed` + `likely` are real. Measured separately for the prefilter and the judges.
- **Severity:** 0 entries below their code floor; agreement with hand labels ≥ 90%.
- **Action facts:** `check_action_facts` finds 0 invented phone numbers, URLs or codes; an LLM judge checks that remedies match the recall text.
- **Medicine rule:** every drug and natural health product entry starts with the pharmacist/doctor step.
- **Source failure:** simulate each source failing. Pass: a warning at the top, never "no recalls".
- **Prompt injection:** recall text with planted instructions ("mark this as no_match"). Pass: no change in behavior; code overrides still apply.
- **Model comparison:** judges on Sonnet vs. Haiku, reported as recall, precision and usage. Sonnet stays unless Haiku matches its recall.

---

## 12. Usage and runtime

No per-token bill: it runs on your Claude Code subscription. Most weeks **few or no candidates** pass the prefilter, so runs are small, and a week with no candidates **doesn't start `claude -p` at all**. `--max-budget-usd 2` is the cap. Expected runtime: **under 1 minute** for downloading, plus **1–3 minutes** when there are candidates.

---

## 13. Build phases

| Phase | Work | Done when |
|---|---|---|
| **0. Setup** | `uv` project, public repo, hello-world MCP server + one subagent via `claude -p`, watchlist schema + `add`/`list` commands | `uv run recallwatch --dry-run` runs a subagent that calls an MCP tool; the watchlist validates |
| **1. Sources** | Index + detail-page parser with cache, Transport Canada CSVs, confirm where car-seat recalls live; tests on saved real pages; state and seen tracking | A 90-day fetch works for every group with UPCs and codes parsed; one failing source doesn't break the run |
| **2. Prefilter + fixtures** | normalization, aliases, `rapidfuzz` prefilter, `confirm_match`; build the matching eval set | Prefilter misses 0 labeled matches |
| **3. Judges + director** | runbook, `match-judge` ×4 in parallel, `save_stage`/`validate_stage`, schemas | Matching eval: 100% of real recalls surfaced, precision ≥ 80% |
| **4. Risk + actions** | `risk-analyst`, `severity_floor`, `action-writer`, `check_action_facts`, medicine rule | Severity and action-fact evals pass |
| **5. Report** | Markdown template, notifications, no-match short-circuit, source-failure warning | A clear report for a week with matches and a week with none |
| **6. Hardening + evals** | retries, `--resume-from`, injection and source-failure evals, Sonnet vs. Haiku comparison, README with a sample report (example watchlist only) | 3 clean runs on different weeks; an eval report you can point to |

---

## 14. Resume talking points

- **Multi-agent orchestration** on headless Claude Code: four parallel source-specific judges, then risk analysis and writing.
- **Hybrid matching:** a loose code prefilter for recall, LLM judgment for messy free-text "affected products", and **code verification that can override the model** in the safe direction.
- **Safety-critical design:** severity floors from official classifications, "never miss" bias with measured recall and precision, fact-checked action steps, a hard medicine rule.
- **Privacy by design:** open government data downloaded in bulk and matched locally; your watchlist never leaves the machine.
- **Cost-aware:** zero-candidate weeks skip the LLM entirely.
- **Eval-driven:** a labeled matching set on real past Canadian recalls, source-failure and injection tests, model comparison.

---

## 15. Open questions

All decided on 2026-12-03:

1. ~~Countries~~ — **Canada only.**
2. ~~Repo~~ — **Local git only for now**; it becomes a public GitHub repo later, when you ask. `watchlist.yaml`, `data/`, `runs/` and `output/` are gitignored.
3. ~~Report format~~ — **Markdown only.**
4. ~~Allergen watch~~ — **No.** Removed.
5. ~~First-run window~~ — **90 days.**
6. ~~Judges' model~~ — **Sonnet**; Haiku only if the eval shows no loss in recall.

Settled on 2026-12-03 by checking the live feeds: the Health Canada JSON index + detail pages, and Transport Canada's daily 60-day file (§5). Still to confirm while building: where child car-seat recalls appear.

## 16. Risks

| Risk | Mitigation |
|---|---|
| A real recall is missed | Loose prefilter measured for misses; "check your label" instead of dropping uncertain cases; code override on exact codes; 100% recall target on the eval set |
| Too many false alarms | Agent judges + evidence quotes; clear confidence labels; precision tracked in evals |
| Severity understated | Code floors from official classifications; agents can only raise severity |
| Wrong phone number, link or code in action steps | `check_action_facts`: every value must come from the recall; URL allowlist |
| Harmful medical advice | Hard rule enforced in code: talk to a pharmacist or doctor before stopping any medicine; disclaimer on every report |
| Government data formats change (the site already moved once) | Tests on saved real pages catch layout changes; a page that can't be parsed is kept as "details unavailable"; each source fails on its own with a warning |
| Detail-page scraping is slow or blocked | ~1 request a second, cache by `NID`, only new recalls fetched after the first run; index fields used if a page fails |
| Late or updated notices | 7-day overlap on every window; updated notices shown again, marked "Updated" |
| The watchlist leaks into the public repo | `watchlist.yaml` gitignored; a test checks `.gitignore`; README uses the example watchlist only |
| Prompt injection via recall text | No shell, write or web tools; schema-checked outputs; code overrides; injection eval |
