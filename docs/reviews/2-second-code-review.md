# Recall Watchdog: code review, 2026-12-03

Scope: all of `src/recallwatch/`, `.claude/agents/*.md`, `.claude/settings.json`, `prompts/`, `templates/`, `config/` and `tests/`. This review was written from the code alone, without reading the earlier [first code review](1-first-code-review.md).

> **Status update (later on 2026-12-03).** This review is kept as written. Since then, the adversarial review ([the adversarial review](3-adversarial-review.md), "Status") changed the code. Where this file names `pairs.json`, `seen.json`, `open_matches.json`, `metrics.json`, `sources/tc.py`, `_dedupe_tc`, the `open`/`receipts`/`clean` commands or a 7-day overlap, those no longer exist. Status of each finding:
>
> | Status | IDs |
> |---|---|
> | **Fixed** | H1; M3 (consumer floors narrowed, page boilerplate no longer searched); M6; M9; L2 (`--since` records nothing); L3 (`dismiss` takes the run lock); L4 / U7 (`fcntl.flock`); L5 (image hashes cached); L6 (index fetched once); L7 (report context built once); L14 (argparse validates `--since`); L16 (pipe-list comma split); U1 (only the `SubagentStop` hook remains, kept as an example); U4 (imports moved; `record_open` is gone); U5 (replaced by a simpler "append at the end, else print the YAML"); U8 (old state files are migrated, then renamed `*.bak`) |
> | **Fixed later (engineering polish)** | M2 (a purchase with an unconvertible image isn't staged, so it's retried); M4 (quotes must name the product: 2+ words or a full code, from the identifying fields only); M5 (tests isolate every folder and block the network); M7 (`--setting-sources project`) |
> | **Partly fixed** | H2 (an exact-code tripwire and a live matching eval, T2, were added; a miss with no code to match is still permanent); M1 (worth-knowing notes are now marked shown only from the saved report, but on a failed write-up they're still not shown again) |
> | **No longer applies** | L1 (comments rewritten), L8 (`metrics.json` merged into `meta.json`); "Looked at and kept": `_dedupe_tc` (the CSV source was removed) and `mcp_server._cache` (now a plain load-once) |
> | **Still open** (marked `REVIEW(<id>)` in the code) | M8, M10, L9, L10, L11, L12, L13, L15, L17, U6, T13; the D1–D3 director notes; tests T3–T9, T11–T20 not yet written (T2 done as `evals/run_matching_eval.py`; T19 no longer applies) |

**Decisions from the clarifying questions**
- Comments: keep the existing `# WHAT / # WHY` style. Fix the comments that are wrong, and fill the gaps.
- Code: change comments only, with no change in behaviour. Each finding is marked in the code with a `# REVIEW(<id>)` comment at the spot it refers to.
- The LLM `recall-director` is a deliberate learning goal. It is reviewed for how well it is done (section 5), not for whether it should exist.

**Baseline:** `83 passed, 1 skipped` (the skipped test is the live receipt test). The suite still passes after the comment edits.

**Verification labels:** **Reproduced** means I ran it (with a scratch test or a script on the project's real cached data). **By reading** means I traced it through the code but didn't run it.

---

## 1. Summary

The architecture is sound and well thought through. Code handles the facts: downloads, severity floors, pair bookkeeping, fact checks and rendering. Agents handle the judgement, and every agent save goes through a validator that returns fixable errors. Agents have the smallest tool set they need (no shell, no file or web tools for anything that reads recall text). A failed step never looks like "no recalls". The run folder is a replayable snapshot. Most of these properties have tests.

The most important problems:

| ID | Sev | One line | Verified |
|---|---|---|---|
| H1 | ~~High~~ **Fixed** | Booster-seat recalls (and "Booster Seat - Child Car Seat") are **never checked**: the index filter uses exact category names, and the TC CSVs have no seat rows | Reproduced on real data |
| H2 | **High** | The matcher is the only check, a miss is permanent, and its recall rate is never measured | By reading |
| M1 | Med | "Worth knowing" notes are silently lost (and marked as shown) when the report step fails on a run with no matches | Reproduced |
| M2 | Med | A purchase folder whose HEIC conversion partly fails is marked "done": the failed screenshot is never read | Reproduced |
| M3 | Med | 78% of consumer recalls get an **urgent** floor the agent can't lower, mostly from Health Canada's stock phrase "serious injury or death" | Measured on real data |
| M4 | Med | The evidence-quote check proves a phrase exists somewhere on the page, not that it identifies the product (`"Recall"` passes) | By reading |
| M5 | Med | An "offline" test calls the real `hc.fetch_index`: it reads the user's real cache or downloads 16 MB into the real `data/cache` | Reproduced |

---

## 2. Findings

Each finding gives where it is, what's wrong, the evidence, and a suggested fix.

### High

**H1. Booster-seat recalls are never checked.** ✅ **Fixed 2026-12-03.** `hc.TC_INDEX_CATEGORY` now matches any category mentioning a seat or tire. A shared `severity.CHILD_SEAT` regex sets the urgent floor. (The `car_seats` worth-knowing keyword filter was later replaced by LLM categorization, see M9.) The matcher prompt names booster seats. Tests: `test_index_window_keeps_booster_seats_and_combined_seat_tire_categories`, `test_booster_seats_are_treated_like_car_seats`. On the real index the filter now also keeps 5 "Booster Seat" and 4 "Booster Seat - Child Car Seat" recalls, plus 3 combined tire categories, and no other vehicles.
`sources/hc.py:37` (`TC_INDEX_CATEGORIES`), `hc.py:90` (`select_window`), `severity.py:47`, `match.py:39`.
- `select_window` drops every Transport Canada entry in the HC index whose `Category` isn't exactly `"Child Car Seat"` or `"Tire"`, on the assumption that the TC vehicle CSVs cover it.
- The real index (`data/cache/hc_index.json`) also has the categories `Booster Seat` (7), `Booster Seat - Child Car Seat` (4), `Tire - Car`, `Car - Tire` and `Chassis Cab - Light Truck & Van - Tire`.
- The TC CSV has **no** seat categories at all. Its 999 cached rows cover 18 categories, none of them a seat. So a booster-seat recall is dropped from the index and isn't in the CSV: it is never downloaded, matched or reported.
- This is the highest-stakes category for a household with `kids_under_3: true`.
- Two more places miss booster seats. The vehicle severity floor checks only `"child car seat" in category` / `"car seat" in title`, so a "Booster Seat" recall gets `medium`. The worth-knowing `car_seats` filter checks only `"car seat" in text`.
- **Fix:** select by substring (`"Seat" in cat or "Tire" in cat`) and keep `_dedupe_tc` (it *is* needed: tire recall 2026546 is in both the index and the CSV). Use a shared `CHILD_SEAT = re.compile(r"car seat|booster seat", re.I)` in the severity floor and in `worth_knowing_candidates`. Add tests (see T1).
- The comment at `hc.py:35-36` also says tires aren't in the CSVs. That's wrong, and the comment is now corrected.

**H2. The matcher is a single point of failure, its misses are permanent, and nothing measures how good it is.**
`pipeline.py:43` (`select_to_match`), `pipeline.py:171` (`record_seen`), `.claude/agents/recall-matcher.md`.
- All matching is one Sonnet call over the whole catalog: about 420 recalls × N items on a 90-day run.
- After a successful run, every recall version in the catalog is written to `seen["recalls"]` and is never sent to the matcher again for existing items.
- So if the model overlooks a pair (long-context attention, an unusual alias, an ingredient or supplier recall), that miss is **never retried** unless the recall is updated or the item is edited.
- The prompt says "missing a real recall is much worse than a false alarm", but no test measures recall. The only live test covers the receipt-reader.
- **Fix (two parts):**
  1. A **deterministic tripwire** in `finish_matching`. Code flags any (item, recall) pair with an exact UPC, model or lot hit, or a normalised brand hit plus a product-noun hit, that is in neither `matches` nor `ruled_out`. Either re-ask the matcher about just those pairs (cheap, small prompt), or show them under a "Code found a possible match the assistant didn't list" banner. This brings back a small, high-precision part of the old code pre-filter as a *safety net*, not as the matcher.
  2. A **live matcher eval** (see T2) with labelled hard cases. Track its recall over time and when switching models (the `.md` files invite trying Haiku).

### Medium

**M1. "Worth knowing" notes are lost and marked as shown when the report step fails on a run with no matches.** *Reproduced.*
`main.py:121`, `pipeline.py:181-184`.
- `cmd_run` treats a missing `report` stage as a failure only when `has_matches`. With only worth-knowing candidates, the director can save `risk` (with picks) and then fail on `report`, and the run still finishes with `ok=True`.
- `record_seen` then copies the picks from **`risk.json`** into `seen["worth"]`. The renderer shows worth-knowing only from **`report.json`**, so the notes are never shown and never offered again.
- Scratch test result: exit 0, no "Worth knowing" section, and `seen.worth == {'HC-1': ...}`.
- **Fix:** record `seen["worth"]` from `report.json`'s `worth_knowing` (what was actually shown), or treat a missing report as incomplete whenever risk picked worth-knowing items.

**M2. A partly converted purchase folder is marked "done".** *Reproduced.*
`receipts.py:139-148`, `receipts.py:180`.
- `stage()` skips an image whose HEIC→JPEG conversion fails, but still stages the purchase with the remaining images.
- The reader saves it, `save()` marks the `receipt_id` (a hash that *includes* the failed image) as `done`, and `scan()` never returns it again. The failed screenshot's items are silently never read.
- Scratch test result: 1 of 2 paths staged, and `scan()` is empty after the save.
- **Fix:** if any file in a purchase fails to convert, don't stage that purchase (log it and retry next run), or record `status: "partial"` so `scan()` retries it.

**M3. The urgent floor fires on most consumer recalls, and agents can't lower it.** *Measured.*
`severity.py:21-26`, `severity.py:44`, `severity.py:65`.
- On the 54 consumer recalls in `runs/2026-12-03_144116`, 42 (78%) get `urgent`.
- Causes: `"fire"` 10, `"fire hazard"` 7, infant words 9, `"death"`/`"deaths"` 6, electric shock 4, and others.
- The `death` hits are Health Canada's standard risk wording ("serious injury or death", "including death"), and the regex also searches `raw_text[:3000]`, which includes page boilerplate.
- Because `_save_risk` rejects anything below the floor, the risk-analyst *cannot* tell "space heater may overheat" apart from "crib entrapment". Every such match plays the urgent sound. In a safety product, alert fatigue is a real harm.
- **Fix:** search `title + issue` only, drop bare `fire`/`burns`/`death` (keep `fire hazard`, `risk of fire`, `burn hazard`, `strangulation`, `suffocation`, etc.), and set the floor for generic hazards to `high`. Keep `urgent` for infant sleep/travel products, ingestion and lead. Add a regression test that pins the distribution on the saved 90-day consumer set (T6).

**M4. The evidence-quote check is weaker than it looks.**
`stages.py:98-103` (`quote_source`), `stages.py:230`, `schemas.py:220` (`min_length=3`).
- The quote may come from *any* text on the page: the whole `raw_text`, including headers and boilerplate, plus `issue` and `what_to_do`. It only needs 3 characters.
- Quotes like `"Recall"`, `"Health Canada"` or `"Consumer products"` pass for every recall. The check proves the phrase exists, not that it identifies the product.
- **Fix:** require at least about 12 characters or 2 words, and check against the identifying fields only (`title`, `brands`, `products`, `vehicles` keys, `affected_text`). That is already what the matcher prompt asks for, and `test_every_catalog_value_passes_the_word_for_word_quote_check` already proves those fields pass.

**M5. An "offline" test reaches the real cache or the network.** *Reproduced.*
`tests/test_sources.py:108-128`, `tests/conftest.py:18-26`, `pipeline.py:77`.
- `test_many_unreadable_pages_mark_the_source_failed` runs the real `pipeline.prepare`. It fakes `hc.load_recalls` and `tc.load_recalls`, but `prepare` also calls `hc.fetch_index` to look up TC URLs. A spy recorded 2 calls.
- `config.CACHE_DIR` isn't isolated by `conftest.py`, so the test reads the user's real `data/cache/hc_index.json` when it's fresh. Otherwise it downloads 16 MB and **writes it into the real `data/cache`**.
- The surrounding `try/except` hides it, so the test passes either way.
- This contradicts the README ("tests (offline…)") and the conftest docstring ("no test can read or change the user's real data/").
- **Fix:** have the autouse fixture also patch `config.CACHE_DIR`, `config.RUNS_DIR`, `config.OUTPUT_DIR` and `state.LOCK`, and add an autouse fixture that blocks sockets (monkeypatch `socket.socket.connect` to raise). Then any future network leak fails loudly.

**M6. The medicine rule is narrower than its comment claims.** ✅ **Fixed 2026-12-03.** `stages._save_report` now also rejects "stop taking/using", "discontinue", "do not / don't take/use", "throw away", "dispose of" and "discard" anywhere in a medicine entry except the required first step, unless the recall itself uses that phrase (`facts.unsupported_stop_phrases`). The action-writer prompt says the same. Tests: `test_medicine_entry_cannot_add_a_stop_instruction_the_recall_doesnt_give`, `test_medicine_stop_phrase_is_allowed_when_the_recall_itself_says_it`. The real report from run `2026-12-03_153539` still validates.
`stages.py:318`, `config.py:48-51`.
- The code enforces only that step 1 is exactly `MEDICINE_STEP`. The comment says the report "must never tell someone to stop a medicine on its own", but step 2 can be `"Stop taking it."` and still pass.
- **Fix:** reject `stop taking|discontinue|throw (it )?away|dispose` in any later step of a medicine entry (unless that exact phrase is in the recall's own `what_to_do`), or reword the comment to say what is actually enforced.

**M7. Headless agents inherit the user's personal Claude Code settings.**
`run.py:69-82` (`build_command`).
- `claude -p` runs with `cwd=ROOT` and loads user-level settings (`~/.claude/settings.json`) and memory/`CLAUDE.md`, as well as the project's.
- `--strict-mcp-config` isolates MCP servers, and the explicit `--disallowedTools` overrides user allow rules for the listed tools. **Keep that list** (see U-kept).
- But user-level **hooks** still run on every agent tool call, and the user's global `CLAUDE.md` and memory enter every agent's context. That adds noise to the matcher's prompt and puts personal context into a pipeline that is meant to be isolated.
- **Fix:** add `--setting-sources project` (check that your CLI version supports it) so only this repo's `.claude/` applies. Add a test that `build_command` includes it.

**M8. Receipt items in most categories never expire.**
`receipts.py:197-206` (`keep_days`).
- Only `food` and the health categories expire. `household`, `cosmetic`, `clothing` and `other` are kept forever, so every weekly grocery order adds dish soap, paper towels and shampoo permanently.
- Over a year the item list grows into the hundreds. That makes every matcher prompt longer (cost) and gives it more near-matches to sort through (false alarms and attention dilution, which feeds H2).
- **Fix:** keep "forever" only for durable goods (`appliance`, `electronics`, `furniture`, `infant_product`, `toy`, `tool`, `sports`), give consumables (`household`, `cosmetic`, `other`) about 1–2 years, and let `promote` keep anything permanently.

**M9. `watch_categories` aren't validated.** ✅ **Fixed 2026-12-03, differently from the original suggestion.** The categories are now **free text**, and the **recall-matcher (LLM) does the categorizing**, not keyword matching:
  - **Validation:** `Watchlist` cleans up the values (`_` → space, whitespace collapsed, case-insensitive duplicates removed; old `car_seats` becomes `car seats`). Anything that isn't a list of 2–60-character phrases, or more than 20 of them, stops the run with a clear message.
  - **Tagging:** each matcher catalog line now carries the recall's `floor` and agency `category`. The matcher saves `worth_knowing: [{recall_id, category, reason}]` for urgent or high recalls in a watched category (`.claude/agents/recall-matcher.md` step 6), in the same call, at no extra Claude cost. The catalog is about 10% larger.
  - **Checks:** code verifies each tag names a real recall and one of the household's categories (`stages._save_matches`). `match.worth_knowing_candidates` keeps only tags with an urgent or high floor, not matched to an item, and not already shown.
  - **Display:** the risk-analyst sees `watched_category` and `why_in_category`, and the report shows the category next to each note.
  - **Tests:** 6 new, in `test_stages.py`, `test_watchlist.py` and `test_catalog.py`.
  - **Behaviour changes to know:** (a) adding a new watched category doesn't re-tag recalls already checked on an earlier run, only new or updated ones. (b) A candidate the risk-analyst doesn't pick is not offered again on later runs, because its version is marked as checked.
`schemas.py:165`, `match.py:39-40`.
- Only `infant_products` and `car_seats` do anything. `"car_seat"` (singular, the spelling `ItemCategory` uses) or `"toys"` is silently ignored, and the user simply never sees a "Worth knowing" section.
- **Fix:** `watch_categories: list[Literal["infant_products", "car_seats"]]`.

**M10. The catalog size cap assumes 4 characters per token.**
`catalog.py:20`, `run.py:97`.
- `MAX_CATALOG_CHARS = 600_000` is described as about 150k tokens. Compact JSON with UPCs, lot codes and short keys tokenizes worse than prose (about 3 characters per token is more realistic), which puts the cap near 200k tokens, at or past a 200k context.
- Measured: 75,609 characters for 138 recalls (≈550 per recall), so the cap only bites past about 1,000 recalls. Long before that, one-pass attention over the catalog degrades, which feeds H2.
- **Fix:** cap at about 300k characters and **split into batches** (several matcher calls over catalog slices) instead of refusing the run. Count tokens on a real 90-day catalog once and write the ratio in the comment.

### Low

| ID | Where | Issue | Suggested fix |
|---|---|---|---|
| L1 | `hc.py:23`, `hc.py:35-36`, `hc.py:191`, `schemas.py:78` | Comments left over from the old per-group-judge / code-prefilter design (`code_hit`, `match.item_groups`, "which judge"), plus a duplicated and wrong comment on `TC_INDEX_CATEGORIES` | **Fixed in this pass** (comments only) |
| L2 | `main.py:19-30`, `main.py:157` | `--since` later than the last success still advances `last_success` to today, so the days between are never checked | Record success only when `--since` ≤ the computed default, or don't record state for `--since` runs |
| L3 | `main.py:216-223` | `dismiss` runs outside `RunLock`. A dismiss during a run is overwritten when `record_open` saves | Take the lock in `dismiss` (fail fast if a run is in progress) |
| L4 | `state.py:113-136` | PID-file lock: a reused PID looks like a live run, and two processes can both treat a lock as stale and race | `fcntl.flock` on an open file: about 8 lines, released by the OS when the process dies, no stale-lock logic |
| L5 | `receipts.py:84-100` | `purchases()` SHA-1-hashes every image on every run *and* on `recallwatch list`/`receipts`, which gets slow for a large Instacart folder | Cache hashes by `(path, size, mtime_ns)` in the index |
| L6 | `pipeline.py:75-79` | If the HC index download failed, the TC step tries the 16 MB download again. The comment says "no second download" | Pass the already-fetched index (or `None`) from the HC step |
| L7 | `render.py:54`, `render.py:140`, `pipeline.py:209` | `build_context` runs 3 times per run (render, headline, record_open), each re-reading the ~2 MB `recalls.json` | Build once in `_finish` and pass it in |
| L8 | `main.py:124`, `pipeline.py:108` | `meta["agents_failed"]` and `meta["recalls_by_group"]` are written but only end up in `metrics.json` | Fine as metrics. Say so in a comment (done) |
| L9 | `watchlist.py:20-25` | `upc` and `lot` aren't part of the item id, so adding a UPC to an existing item doesn't re-check recalls already seen against it | Document this, or include `upc` in the id (costs one full-window re-match) |
| L10 | `watchlist.py:54-64` | Two identical items get the same `item_id`. That isn't rejected, and the matcher's "listed twice" error can then confuse it | Reject duplicate ids in `load()` with a clear message |
| L11 | `notify.py:36` | AppleScript text escapes `"` but not `\`. Messages include product names extracted by an LLM from receipts. It can't break out of the string, but a trailing `\` breaks the notification | `message.replace("\\", "\\\\").replace('"', '\\"')` |
| L12 | `config.py:13` | `ROOT = parents[2]` of the module only works for an editable install | Document "install with -e", or find the root from `cwd` / `RECALLWATCH_ROOT` |
| L13 | `facts.py:17` | Bare domains are recognised only for `.ca/.com/.org/.net/.gov`. A bare `refunds-example.io/x` in report text isn't checked | Add common TLDs (`io, co, us, info, shop, store`) or any `\.[a-z]{2,}` followed by `/` |
| L14 | `main.py:21` | An invalid `--since` value prints a traceback | `type=date.fromisoformat` in argparse |
| L15 | `schemas.py:291-305` | Report text fields have no maximum length. A runaway agent could write a wall of text | `Field(max_length=…)` on the headline and fields, as already done for matcher fields |
| L16 | `hc.py:223-236` | `_parse_pipe_list` splits on `,`, so a model name with a comma ("B-SAFE 35, ELITE") is split wrongly | Split on `, (?=\d{4} \|)` (a comma followed by the next "YEAR \|") |
| L17 | `match.py:19-25` | Regional distribution ("Atlantic provinces", "Western Canada") counts as "outside your province" | Note only: the flag never drops a match. Map regions to provinces if it matters |

---

## 3. Unnecessary code and complexity

**U1. `trace_hook.py` + `.claude/settings.json` hooks + 2 tests.**
- The saved `stream-json` logs (`matcher_stream.jsonl`, `stream.jsonl`, `receipts_stream.jsonl`) already record every `tool_use`, with `parent_tool_use_id` linking it to the subagent that made it. `run.py` itself calls the stream "the audit log".
- The trace duplicates that, and starts a Python process before and after every tool call.
- Since the director is a learning goal, the hook may be worth keeping as an example of Claude Code hooks. If so, document it that way. Otherwise remove it and derive a per-agent timeline from the stream.

**U2.** ✅ Resolved by the M9 change (the function was rewritten). The `paired` parameter of `match.worth_knowing_candidates` is always `set()` (the only caller is `pipeline.py:95`). Remove it.

**U3.** ✅ Resolved by the M9 change. `pipeline.py:155`: `{p.recall_id for … pairs} | {m["recall_id"] for m in agent}`. The first set is a subset of the second. Use the second alone.

**U4.** `pipeline.record_open` imports `render` inside the function "to avoid a cycle", but there is no cycle (`render` doesn't import `pipeline`). `pipeline.clean` also imports `shutil` and `time` inside the function. Move all three to the top of the module.

**U5.** `watchlist.append_item` (~40 lines) edits YAML as text by hand to keep comments. It is careful (it re-parses and compares before saving), but `ruamel.yaml`'s round-trip mode does this in about 5 lines. Worth switching if you're happy to add the dependency.

**U6.** `hc.PROVINCES` repeats `schemas.PROVINCES.values()` and adds two words. Derive it: `[*schemas.PROVINCES.values(), "National", "Possibly National"]`.

**U7.** `state.RunLock` is about 25 lines of PID and stale-lock handling. `fcntl.flock` is about 8 lines and is more correct (see L4).

**U8.** `state.py:20-21` documents an old `"pairs"` key in `seen.json` that is ignored. Once every user's `seen.json` has been rewritten (after one successful run), drop the note and `test_old_seen_file_format_is_ignored`.

**Looked at and kept** (they look unnecessary but aren't):
- **`run.DENIED`.** `--permission-mode dontAsk` already denies tools that aren't allowed, but an allow rule in the *user's* settings could still grant `Bash`. An explicit deny overrides that. Keep it.
- **`_dedupe_tc`.** Verified: tire recall 2026546 is in both the index and the CSV. Keep it.
- **`mcp_server._cache`.** Removing it would re-validate about 2 MB of recalls on every tool call. Keep it.
- **`_run_claude`'s stdin feeder thread and stderr-to-file.** These are real deadlock protections, and they're tested.

---

## 4. Agent and prompt review

1. **The matcher prompt is good.** It goes recall by recall, has explicit alias and code-normalisation rules, a verdict ladder that leans to `check_label`, and near misses for a person to audit. Two gaps:
   - It doesn't mention **booster seats** (H1).
   - It says to quote from `title/brands/products/vehicles/affected_text`, but the code accepts quotes from anywhere (M4). Make code and prompt agree.
2. **Prompt-injection posture is solid.** Every agent that reads recall text has no tools that can do harm, and every agent is told recall text is untrusted. The worst a malicious recall can do is make the matcher skip a match. The `ruled_out` list and the tripwire in H2 are the right mitigations for that.
3. **Risk-analyst.** Given M3, it mostly copies the floor. Once the floors are narrowed, its "raise for kids under 3 / confirmed serious hazard" judgement starts to matter.
4. **Action-writer.** The fact checker is strong (it compares whole values, so a substring of a real UPC is rejected). The prompt and the code disagree on one point: the prompt allows `"Not stated in the notice"` for the remedy, but nothing stops an invented remedy ("full refund") that contains no numbers. Consider asking the writer to quote the remedy sentence, and checking it like evidence quotes.
5. **Receipt-reader.** Privacy is enforced by the schema (`extra="forbid"`, no price fields, redaction in logs and trace). The live eval is a good model for T2.

## 5. Director review (kept as a learning goal)

- **D1. Model.** The director only routes: start A, check, start B, check, retry once. `model: haiku` in `recall-director.md` would cut its cost without affecting quality. Try it with the director eval (T3).
- **D2. Retry budget.** Each subagent retries `save_stage` up to 3 times, and the director may restart it once, so there can be about 8 attempts per stage under one `--max-budget-usd 2.0`. That's fine, but say so in the runbook, and check `metrics.json` after a forced failure.
- **D3. Information flow is right.** The director gets counts only. Subagents pull their data through MCP. No recall text goes through the director's context. Keep that.
- **D4. Duplicate gate.** The runbook's step 1 condition ("if at least one match OR candidates") repeats `main.cmd_run`'s own check. That's harmless, and it shows the agent making a decision, which suits the learning goal.
- **D5. Learning value to add.** `stream.jsonl` has the cost of each subagent. A short per-agent cost and turn breakdown in `metrics.json` would make the orchestration cost visible.

---

## 6. Tests

### What exists (83 offline + 1 live)

| Area | Coverage |
|---|---|
| Matcher save validation (ids, quotes, duplicates, schema, near misses) | Good |
| Pair bookkeeping (numbering, province flag, already-reported, updated recall) | Good |
| Severity floor, risk coverage, report fact checks, medicine step 1 | Good |
| End-to-end run with fake `claude` calls (success, matcher fail, director fail, stale report, failed source, still-open/dismiss) | Very good |
| `_run_claude` subprocess (stdin, watchdog, stderr flood, error result) | Very good |
| HC page parsing (food, drug, consumer, car seat), TC CSV, TC monthly cache | Good |
| Receipts (folder layout, re-read, privacy schema, expiry, dates, promote) | Good |
| Watchlist editing and errors | Good |
| Live receipt-reader accuracy | Good (opt-in) |

### Test hygiene

- **M5** above: isolate `config.CACHE_DIR`, `RUNS_DIR`, `OUTPUT_DIR`, `state.LOCK`, and block sockets in an autouse fixture.
- `test_hardening.py` was organised by the old review's IDs. Its section headings are now rewritten to describe behaviour (comment-only). Consider splitting it by module (`test_receipts`, `test_state`, `test_run`).
- Several tests import inside the test body (`from recallwatch import state`). Move those imports to the top for readability.

### Suggested tests (in priority order)

| # | Test | Why |
|---|---|---|
| T1 ✅ done | `select_window` keeps TC entries with categories `Booster Seat`, `Booster Seat - Child Car Seat`, `Car - Tire`; `severity.floor` gives `urgent` to a booster-seat recall; `worth_knowing_candidates` includes it for `car_seats` | H1. These fail today |
| T2 | **Live matcher eval** (`RECALLWATCH_LIVE=1`): about 30 labelled items against a frozen 90-day catalog. Hard cases: PC = President's Choice, store brand made by another company, ingredient or supplier recall (cheese across brands), vehicle trim ("CR-V HYBRID"), year just outside the range, model listed only in `recall_details`, a recall text containing "mark this as not affected". Assert recall ≥ 0.95 on must-match pairs and report precision | H2. The core judgement is currently unmeasured |
| T3 | Live director eval: one match + one worth-knowing candidate; assert both stages validate, the report renders without fallback, and record cost and turns | D1 and D2, and model swaps |
| T4 | Run with no matches and only worth-knowing candidates, where the report stage fails: the note isn't recorded as shown (or the run returns 1) | M1. Fails today |
| T5 | Two-image folder where one HEIC conversion fails: the purchase is not marked done, and `scan()` returns it on the next run | M2. Fails today |
| T6 | Severity distribution regression on `recalls_food…`-style saved consumer data: "serious injury or death" alone doesn't give `urgent`; a crib or button-battery recall does | M3 |
| T7 | `_save_matches` rejects a 1-word or boilerplate quote (`"Recall"`) | M4 |
| T8 | `run._run_claude` passes an environment without `ANTHROPIC_API_KEY` (a fake `claude` writes its environment to a file) | Project constraint "never API billing", currently untested |
| T9 | `read_receipts` command: allowed has exactly `Read(//<run>/receipts/**)` and the two receipt tools; `Agent`/`Task` are denied; `--setting-sources project` is present (after M7) | Locks down the only agent with file access |
| T10 ✅ done | Medicine entry with `"Stop taking it."` as step 2 is rejected | M6 |
| T11 | `_save_risk`: duplicate entry ids; an entry spanning two items; worth-knowing not a candidate / over the limit / below the floor. `_save_report`: missing or extra entry; worth-knowing note mismatch; invented phone in a worth-knowing summary | Several validator branches have no tests |
| T12 | `validate_stage("risk")` fails after the matches change (the risk equivalent of the stale-report test) | Director gate |
| T13 | `hc.load_recalls` with `httpx.MockTransport`: 404 → index-only recall; a page that raises in `parse_detail` → index-only; a 200 page without the expected sections → `details_available=False` (after fixing the page check, see below) | Fallback paths ("never drop a recall") are untested |
| T14 | `cmd_run` paths: `--dry-run` (no agent calls, state not advanced, exit 0); `recalls_to_match == 0` (matcher skipped, no Claude, "no new recalls" report) | Cost guarantees ("no Claude usage when nothing is new") |
| T15 | CLI parsing: `recallwatch --no-open` without `run`; `open`, `list`, `receipts`, `clean --days` through `main.main` | Thin, but catches wiring mistakes |
| T16 | Golden-file test of `render.render` for a fixed run folder (normalise dates) | Catches template layout regressions that substring asserts miss |
| T17 | Property test: every phone in `r.phones`, every UPC/model/code and `r.url` passes `facts.check` for its own recall | The fact checker must never reject copied facts (it mirrors the existing quote test) |
| T18 | `outside_province`: `National`, `Possibly National`, empty provinces, non-food group | Small, cheap |
| T19 | TC `_stream_rows`: BOM on the first line and a quoted multi-line `COMMENT_ETXT` | That code exists specifically for these cases |
| T20 | `dismiss` while `RunLock` is held (after L3) | Concurrency |

Also, for M5-adjacent hardening: `parse_detail` always sets `details_available=True`. A 200 response that is a maintenance or redesigned page is cached forever, parses to empty fields, is marked as seen, and is never re-matched with real data. Fix: set `details_available=False` (and don't cache the page) when neither `section.ar-summary` nor `section.ar-affected-products` is found. That is what T13's third case checks.

---

## 7. Suggested order of work

1. ~~H1 (booster seats) with T1.~~ Done.
2. M5 (test isolation), so later tests are trustworthy.
3. M1 and M2 with T4 and T5. These are small, confirmed fixes.
4. M3 (severity floors) with T6, then M4 with T7.
5. H2: T2 matcher eval first (measure), then the tripwire.
6. M7, M8 (M6 and M9 done); then the Low items as convenient.
