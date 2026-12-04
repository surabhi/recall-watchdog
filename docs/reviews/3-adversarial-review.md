# Recall Watchdog: adversarial review, 2026-12-03

The job here is to argue against the design: what's overkill, what should be simpler, and what's broken or wasteful. Everything was checked against the code in the working tree and the real data in `data/` and `runs/`.

## Status (updated 2026-12-03, same day)

Every item below was fixed, in two commits after the working tree was committed (`aba350c`). The docs (README, PLAN, USE_CASES, SEQUENCE_DIAGRAMS, `diagrams/*.mmd`) and code comments were then updated to match, and status notes were added to both earlier code reviews:

- **Bugs and inefficiencies** (`1c90e4e`): B1–B6 and I1–I7.
- **Overkill** (the commit after it): O1–O11.

Decisions you made for the fixes: O11 was checked first, and three real vehicle pages parsed to exactly the same make/model/year rows as the CSV. Receipt items look back 30 days before purchase. Progress is saved per source. `open` and `receipts` were dropped because you only read the report.

| ID | What changed |
|---|---|
| B1 | Whenever matching finishes, the run records what it checked and matched, even if the download partly failed. Only the download window waits (it reaches back to the last complete download). |
| B2 | A summary-only recall counts as checked after 3 runs (`pipeline.SUMMARY_TRIES`). If its page loads later, it's matched again (versions now look like `date` vs `date|summary`). |
| B3 | `Online` and `Possibly other provinces…` count like `National`. |
| B4 | Fixed by the flock lock (O8). |
| B5 | `RECALLWATCH_HOME` moves `data/`, `runs/` and `output/` together. Your real old state files are migrated on the next run (see O4). That first run will still re-check 90 days once, because the old `seen.json` was in the pre-redesign format. |
| B6 | Leftover receipt copies deleted. Pruning also removes any `receipts/` folder left in a run folder. |
| I1 | A new receipt item looks back 30 days before its purchase date (`[receipts] lookback_days`). The matcher prompt splits items into known items (compared only with recalls marked `"new": true`) and new items (compared with everything). |
| I2 | A failed write-up keeps its matches as pending in `state.json`. The next run reruns only the director, not the matcher. |
| I3 | `recalls.json` holds only the catalog recalls plus those of pending write-ups. |
| I4 | The index is fetched once per run with a conditional GET (`ETag` / `Last-Modified`; the server supports both). |
| I5 / O9 | Only the `SubagentStop` hook remains, kept as a hooks example. |
| I6 | Receipt image hashes are cached by size and mtime in `data/cache/receipt_hashes.json`. |
| I7 / O6 | Run folders and cached pages older than `[runs] keep_days` (90) are pruned after every run. The `clean`, `open` and `receipts` commands were removed. |
| O1 | The window is always 90 days, or further back if the last complete download is older. `overlap_days` and the new-item window branch are gone. `--since` is a debug option that records nothing (fixes L2), and argparse now validates its date (L14). |
| O2 / O3 | One `Match` model and one `matches.json` (`{"matches": [...], "worth_candidates": [...]}`), with ids `m1…`. Removed: `pairs.json`, `catalog_ids.json` (derived from `catalog.jsonl`), `worth_candidates.json`, `metrics.json` (costs are in `meta.json`). `mcp.json` is written once. The risk stage uses `match_ids`. |
| O4 | One `data/state.json` (version 2) replaces `state.json` + `seen.json` + `open_matches.json`. Old files are migrated automatically on first load and renamed `*.bak`. `dismiss` takes the run lock (L3). |
| O5 | The MCP server loads the run once (plain singleton). |
| O7 | `append_item` appends at the end of the file when `items:` is the last section. Otherwise it prints the YAML to paste by hand. |
| O8 | `fcntl.flock` replaces the PID-file lock. |
| O10 | Consumer floor: urgent only for infant products and specific hazards; high for fire, burns, shock and cuts; otherwise medium. Only the notice's own fields are searched. On the 54 real consumer recalls: 13 urgent / 23 high / 18 medium (was 42 / 12 / 0). |
| O11 | `sources/tc.py`, the 200 MB monthly CSV, the dedupe and the URL mapping are gone. Vehicles come from the same index and page parser. The `_parse_pipe_list` comma bug (L16) was fixed too, since it now parses every vehicle page. Note: a vehicle recall appears once it's on recalls-rappels (4 of 138 weren't there yet on 2026-12-03). Vehicle rows go into the catalog once, not three times (products, vehicles and affected text). A live 90-day dry run on a copy of your data: 435 recalls (155 vehicles, all with rows), 0 unreadable pages, catalog ~246k characters (~61k tokens; the CSV version was ~217k for 16 fewer recalls). |

## Ground rules (from your answers)

- **Taken as given, not challenged:** the LLM recall-director (a learning goal) and AI-only matching in one `claude -p` call with no code backstop. Only how well they're built is reviewed.
- **Receipts are core.** You'll add screenshots weekly, so receipt cost problems are fixed here, not cut.
- **The WHAT/WHY/WHO CALLS comment style is wanted.** It isn't flagged.
- Earlier findings are referenced by their ID (`H2`, `M3`, `L4`, `U1`…) from [the second code review](2-second-code-review.md) and the `REVIEW(...)` markers in the code. They aren't repeated. Everything without an ID is **new**.

## 1. Verdict

The core idea is sound, and the safety layer earns its keep. Code checks every agent save (word-for-word quotes, severity floors, phone/link/number fact checks, the medicine rule), and code writes fallback cards when an agent fails. The overkill is elsewhere:

1. **Bookkeeping.** One match is stored in three shapes across three files. "Already reported" is tracked in two state files. "What's new" is decided by two separate mechanisms.
2. **Data plumbing.** A whole second vehicle source (a 200 MB CSV) may duplicate what the Health Canada index already gives you.
3. **Cost.** Weekly receipts quietly turn every run into the most expensive kind of run.

The worst bugs are about **state that never moves forward**. One failed source, or one recall page that can't be read, keeps every later run doing full, repeated work.

## 0. Housekeeping first (urgent)

The whole AI-only matching redesign is **uncommitted**: 36 changed files (+2,520 / −852). New files such as `catalog.py`, `recall-matcher.md`, `conftest.py` and five test files are untracked. One `git checkout .` or `git stash` mistake would lose a day's work. Commit it before changing anything else.

## 2. Bugs

| ID | Sev | Where | Bug | Fix |
|---|---|---|---|---|
| B1 | **High** | `main.py:173`, `pipeline.py:193` | **One failed source freezes all progress.** State is saved only when *every* source worked. If Health Canada keeps failing (for example, more than 20% of pages blocked by rate limiting): (1) matches from the source that *did* work are reported as **new, with a notification, on every run**; (2) `last_success` never moves, so the download window grows every week; (3) every recall is sent to the matcher again on every run; (4) eventually the catalog passes `MAX_CATALOG_CHARS` and the run refuses to start ("use --since"), so the tool is stuck until someone steps in. | Save progress per source: record `seen` for recalls from sources that worked, and keep `last_success` per source. Only the failed source's window is redone. |
| B2 | Med | `pipeline.py:197-199`, `pipeline.py:54-57`, `hc.py:136` | **One permanently broken recall page means the matcher runs every week.** Summary-only recalls (`details_available=False`) are never recorded as checked, so `select_to_match` sends them again on every run. A page that always returns 404 makes "a quiet week costs no Claude usage" false, forever. The page is also fetched again every run. | After N tries (say 3), record the summary-only version as checked. Keep retrying the page *fetch*, and re-match only if the page later parses (its version changes). |
| B3 | Low | `match.py:23-29` | **"Online" counts as outside your province.** Real data in the 90-day window: 18 recalls list `Online` and 4 list `Possibly other provinces and territories`. Only "National" is treated as everywhere, so an online-only recall gets "📍 sold outside your province" for every household. The flag never drops a match, but it gives the wrong signal on exactly the products people buy on Instacart. | Treat `Online` and `Possibly…` like `National`. |
| B4 | Low | `state.py:157-166` | **An empty lock file locks you out for good.** If a run dies between creating `run.lock` and writing its PID, the file is empty, so `pid = 0`. `os.kill(0, 0)` signals *your own process group* and succeeds, so every later run says "Another recallwatch run is in progress (process 0)". | Fixed for free by the `fcntl.flock` change (L4 / O8). |
| B5 | Low | `config.py:23-26` | **Test runs aren't fully isolated.** `RECALLWATCH_DATA_DIR` moves `data/` but not `runs/` or `output/`. The 14:41 and 15:35 runs used scratchpad data folders but wrote into the real `runs/` and `output/latest.md`. So `latest.md` shows a run against throwaway state, while the real `data/seen.json` is still in the **pre-redesign format** (`pairs`/`worth`, no `recalls`/`matched`). Your first real run will re-match 90 days and report every earlier match as **new** again. | One `RECALLWATCH_HOME` that moves `data/`, `runs/` and `output/` together. Before the first real run, expect (or reset) the one-time re-report. |
| B6 | Low (privacy) | `runs/2026-12-03_1230*`, `_1253*`, `_1307*` | Three runs from before the "delete staged images" code still hold **7 copies of your receipt screenshots** in `runs/*/receipts/`. They're gitignored, but they are purchase history sitting outside `receipts/`. | `rm -rf runs/*/receipts`. Or have `clean` remove any `receipts/` folder it finds in old runs. |

## 3. Inefficiencies

| ID | Where | Waste | Fix |
|---|---|---|---|
| I1 | `main.py:33-36`, `pipeline.py:54-57` | **Weekly receipts make every run a full run.** Any product bought for the first time is a "new item". A new item forces (a) the full 90-day download window and (b) sending *every* recall in the window to the matcher for *every* item. A weekly grocery order nearly always has a first-time product, so the cheap incremental path almost never runs. Measured: the full run was a 216,814-char catalog (~54k tokens, 419 recalls, $0.56 notional). A normal week should be a few thousand tokens. | Two changes: **(1)** Split the matcher prompt: *new items × every recall in the window*, and *known items × only new or updated recalls*. (Mark catalog lines `"new": true` and list items in two groups.) This cuts the comparison work but not the input size. **(2)** Give receipt items a shorter lookback, e.g. `receipts.lookback_days = 30` before the purchase date, instead of 90. With a weekly cadence, that's about ⅓ of the catalog. This is a window, not a code match filter, so it fits the "AI-only matching" rule. |
| I2 | `main.py:135-139`, `main.py:173` | **A director failure throws away a good matcher result.** If the risk/report step fails, nothing is saved, so the next run repeats the ~54k-token matching call to find the same matches. | Once the matcher's save validates, record its checked recalls. Put its matches in the open-matches state marked "not written up yet", so the next run only reruns the director. |
| I3 | `pipeline.py:112`, `stages.py:42-54`, `render.py:65` | **`recalls.json` holds the whole window** (419 recalls, 0.7–2 MB) even when only 30 are being matched. It's re-validated through Pydantic when each MCP server starts and 3× during rendering (L7). | Write only the recalls in the catalog. Nothing downstream reads the others (render reads pairs from the catalog; still-open comes from state). Keep `recall_count` in `meta` as a number. |
| I4 | `hc.py:63-73`, `pipeline.py:93` | The 16 MB index is downloaded again after 6 hours, and parsed twice when the HC step failed (L6). | Pass the index from the HC step to the TC step. Try a conditional GET (`If-Modified-Since` / `ETag`). Check first that the server supports it. |
| I5 | `.claude/settings.json` | **Two Python start-ups per tool call** (Pre and Post hooks), to write `trace.jsonl`. The stream-json log already records every tool call with its subagent (U1). | Delete the hooks and `trace_hook.py` (see O9). |
| I6 | `receipts.py:102-118` | Every receipt image is SHA-1 hashed on every run *and* on `list`/`receipts` (L5). With weekly receipts this grows without limit. | Cache hashes by `(path, size, mtime_ns)` in the index. |
| I7 | `runs/` | 21 MB of run folders after one day. Pruning is a manual `clean` with a 180-day default. | Prune automatically at the end of every run (keep the last N runs or days). I3 also shrinks each run folder by about 10×. |

## 4. Overkill, and how to simplify it

Ordered by payoff. Line counts are rough.

### O1. Two "what's new" mechanisms → keep one
Now: a **date window** (`last_success`, `overlap_days`, the new-item branch in `_since`, `--since`) *and* **per-version tracking** (`seen.recalls`). The page cache, the 6-hour index cache and the monthly TC cache already make a 90-day download nearly free. Per I1, weekly receipts mean the full-window branch runs almost every week anyway.
**Simplify:** always load `max(90 days, since last success)` and let `seen` versions decide what goes to the matcher. Drop `overlap_days` and the new-item window branch. Keep `--since` only as a debug override that never records state, which also fixes L2. **Saves** ~25 lines and a whole class of window bugs.

### O2. One match, three shapes → one
Now: the matcher saves `AgentMatch` → code turns it into `Pair` (pairs.json, grouped by source) **plus** `MatchVerdict` (matches.json). Pair IDs are numbered per group (`food-1`), left over from the old per-group judges. `meta.pairs_by_group` exists only to add up those dicts.
**Simplify:** one `matches.json` list. Code adds `id` (`m1`…), `outside_province`, `updated` and `already_reported` to each match the agent saved. Delete `Pair`, `MatchVerdict`, the group-keyed dicts and `pairs.json`. The risk stage refers to `m1`. **Saves** ~60 lines, 2 models and 2 files.

### O3. Run-folder sprawl (≈16 files per run) → ~8
- `catalog_ids.json`: derive it from `catalog.jsonl`.
- `worth_candidates.json`: fold it into `matches.json`.
- `metrics.json`: it's `meta.json` plus three cost fields, so put them in `meta`.
- `mcp.json` is rewritten 3× per run with the same content: write it once.
- `trace.jsonl`: see O9.

### O4. Three state files + lock → one state file + flock
Now: `state.json` (last success, known items), `seen.json` (`recalls`, `matched`, `worth`) and `open_matches.json`. Both `seen.matched` and `open_matches` track "this pair was reported", under the same `item|recall` key, and `dismiss` has to reason about both.
**Simplify:** one `data/state.json` = `{last_success (per source, B1), known_items, checked_recalls, reported: {"item|recall": {last_updated, headline, severity, url, first_reported, dismissed}}, worth_shown}`. "Still open" means `reported` entries where `dismissed` is false. `snapshot_open`/`record_open`/`record_seen` become one function. **Saves** ~50 lines and removes the two-files-out-of-sync risk.

### O5. MCP server cache with mtime invalidation → a plain singleton
`mcp_server._run()` reloads the run when `pairs.json` or `worth_candidates.json` changes (`mcp_server.py:29-43`). That never happens: each `claude -p` session starts its own server, and those files don't change during a session (`finish_matching` runs *between* the matcher's session and the director's). **Simplify:** load it once on first use. **Saves** ~10 lines and a misleading comment.

### O6. 8 CLI commands → 5
- `receipts` is the second half of `list`. Drop it, or make it `list --receipts`.
- `open` repeats the report's "📌 Still open" section. Keep it only if you actually use it from the terminal.
- `clean` should run automatically at the end of a run (I7).
- Keep `run`, `add`, `list`, `promote`, `dismiss`.

### O7. Hand-rolled YAML insertion → ruamel or "append to the end"
`watchlist.append_item` is ~45 lines of line scanning, indentation guessing and before/after re-validation, written to preserve comments (U5). **Simplify:** `ruamel.yaml` round-trip mode does this in ~8 lines. Or, since `items:` is the last key in both templates, append to the end of the file and fall back to printing the snippet.

### O8. PID-file lock → `fcntl.flock`
~30 lines of stale-lock and PID handling (L4) become ~8 lines. The OS releases the lock when the process dies. This also fixes B4.

### O9. Trace hook → delete
`trace_hook.py`, plus three hook entries in `.claude/settings.json`, duplicate the stream-json log (U1) and cost I5. If you want to keep a hooks example as a learning goal, keep *one* `SubagentStop` hook (cheap, fires rarely) and drop the Pre/Post-every-tool pair.

### O10. Consumer severity floors carry no information
For consumer recalls `floor()` returns `urgent` (infant words or any hazard word) or else **`high`**. So **100% of consumer recalls are ≥ high**: that's the code's default, not just the 78% urgent rate in M3. As a result the "urgent/high only" filter on worth-knowing candidates is a no-op for consumer recalls, and the risk-analyst can't lower anything. That's machinery with no effect. **Simplify:** consumer default `medium`. `urgent` only for infant products and specific hazards (choking, strangulation, suffocation, magnet/button-battery swallowing, lead). Drop bare `fire` and the stock phrase "serious injury or death".

### O11. Possibly the biggest cut: drop the Transport Canada CSV path *(verify first)*
Now: `tc.py` (164 lines) streams a 200 MB monthly CSV, keeps a per-month cache, and needs `_dedupe_tc`, `tc_recall_urls` and the `TC_RECALL_PAGE` fallback link to fit with the Health Canada index.
Evidence: **134 of the 138 TC recalls in the current 90-day window are already in the Health Canada index**, with a recalls-rappels page. Seat and tire pages from the same index already list `YEAR | MAKE | MODEL`, and `_parse_pipe_list` already parses that.
**If** vehicle pages use the same format, vehicles can come through the same index + page path as everything else. That deletes `tc.py`, the 200 MB download, the dedupe and the URL mapping. **First check** 2–3 vehicle pages, and whether the 4 missing ones are just publication lag.

### Things that look like overkill but aren't (keep them)
- **Code checks on every agent save** (quotes, floors, facts, medicine rule) and **fallback cards**. This is the product's safety case.
- **The frozen run folder** that agents read through MCP tools only. It makes runs reproducible and enforces least privilege.
- **Explicit allow and deny tool lists**, `--strict-mcp-config`, and removing `ANTHROPIC_API_KEY` from the environment.
- **Threaded stdin plus a watchdog timer** in `_run_claude`. Simpler versions can deadlock or hang.
- **The privacy-by-schema receipt model** and stream redaction.

## 5. Suggested order

1. **Commit** the working tree (§0). Delete the leftover receipt copies (B6).
2. **I1**, the weekly-receipt cost: a split prompt plus a shorter receipt lookback.
3. **B1**, per-source progress, and **B2**, the retry cap for summary-only recalls. Together these stop "state never moves" failures.
4. **O11** check (fetch 2–3 vehicle pages). If it holds, remove `tc.py`.
5. **One data-shape refactor** covering O2 + O3 + O4 + I2 + I3. They touch the same files, so do them together, with the tests updated in the same change.
6. Quick wins: B3, O5, O6, O8 (fixes B4), O9, O10, I4, I6, I7.

## 6. Open questions for you

1. **O11:** OK to fetch 2–3 Transport Canada vehicle pages to check whether they list `YEAR | MAKE | MODEL`? If they do, `tc.py` can go.
2. **I1:** For a receipt item, is checking recalls from **30 days before the purchase date** enough, or do you want the full 90 days? A food recall from 80 days before you bought something rarely affects it, but it can if the lot sat on a shelf.
3. **B1:** Was the "save nothing unless every source worked" rule deliberate (for example, to keep one consistent snapshot)? Or is per-source progress fine?
4. **O6:** Do you actually use `recallwatch open` and `recallwatch receipts` from the terminal, or only read the report?
5. Do you want these fixed, or flagged in the code as `REVIEW(<id>)` markers like the last review?
