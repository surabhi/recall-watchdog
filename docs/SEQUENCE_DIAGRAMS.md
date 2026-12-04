# Recall Watchdog: sequence diagrams and flows

How a `recallwatch` run moves between code, headless Claude Code (`claude -p`), the agents, the local MCP server and the files on disk. Every diagram follows the code in `src/recallwatch/` as of 2026-12-03 (after the adversarial-review changes). The function names in the diagrams are the real ones, so you can jump straight to them.

The diagrams are [Mermaid](https://mermaid.js.org/). They render on GitHub and in VS Code's built-in Markdown preview (VS Code 1.121 or later). For a shorter tour of the five most common flows, see [USE_CASES.md](USE_CASES.md).

**Contents**
1. [Cast: who's who](#1-cast-whos-who)
2. [The whole run at a glance](#2-the-whole-run-at-a-glance)
3. [Step 1: receipts (receipt-reader agent)](#3-step-1-receipts-receipt-reader-agent)
4. [Step 2: the watchlist and the window](#4-step-2-the-watchlist-and-the-window)
5. [Step 3: download and prepare (code only)](#5-step-3-download-and-prepare-code-only)
6. [Step 4a: matching (recall-matcher agent)](#6-step-4a-matching-recall-matcher-agent)
7. [Step 4b: severity and action steps (director, risk-analyst and action-writer)](#7-step-4b-severity-and-action-steps-director-risk-analyst-and-action-writer)
8. [Step 5: finish (report, state, notification, pruning)](#8-step-5-finish-report-state-notification-pruning)
9. [How one `claude -p` call runs](#9-how-one-claude--p-call-runs)
10. [Failure paths and what the user sees](#10-failure-paths-and-what-the-user-sees)
11. [The other CLI commands (no agents)](#11-the-other-cli-commands-no-agents)
12. [Files: what each step reads and writes](#12-files-what-each-step-reads-and-writes)

---

## 1. Cast: who's who

| Participant | What it is | Code |
|---|---|---|
| **User** | Runs `recallwatch`, reads the report, dismisses matches | n/a |
| **CLI** | The `recallwatch` command: parses args, orchestrates a run | `main.py` |
| **Receipts** | Finds new receipt folders, stages images, stores extracted items | `receipts.py` |
| **Watchlist** | Loads and validates `config/watchlist.yaml`, merges receipt items | `watchlist.py`, `schemas.py` |
| **Pipeline** | Code-only steps around the agents | `pipeline.py` |
| **Recall source** | recalls-rappels.canada.ca index and detail pages: Health Canada, CFIA and Transport Canada | `sources/hc.py` |
| **Runner** | Starts `claude -p`, saves its event stream, enforces the timeout | `run.py` |
| **Claude CLI** | Headless Claude Code (`claude -p`), on your subscription (`ANTHROPIC_API_KEY` is removed) | external |
| **MCP server** | The agents' **only** tools: thin wrappers over code-side validation | `mcp_server.py` → `stages.py`, `receipts.py` |
| **receipt-reader** | Agent: reads receipt screenshots and lists the products | `.claude/agents/receipt-reader.md` |
| **recall-matcher** | Agent: compares the items with the recalls to check and tags watched categories | `.claude/agents/recall-matcher.md` |
| **recall-director** | Agent: runs the next two agents in order and retries a failed one once | `.claude/agents/recall-director.md`, `prompts/director_runbook.md` |
| **risk-analyst** | Subagent: groups matches into entries, sets severity, picks "worth knowing" | `.claude/agents/risk-analyst.md` |
| **action-writer** | Subagent: writes the plain-English, fact-checked report text | `.claude/agents/action-writer.md` |
| **Trace hook** | Claude Code hook that logs each subagent stop to `trace.jsonl` | `trace_hook.py`, `.claude/settings.json` |
| **Renderer** | Builds the report context and Markdown from the run folder | `render.py`, `templates/report.md.j2` |
| **Notifier** | macOS notification | `notify.py` |
| **State** | `data/state.json` and the run lock | `state.py` |

**Ground rule: code does the facts, agents do the judgement.** Downloads, severity floors, match ids, province flags, fact checks, the medicine rule, rendering and every state change are code. Agents decide whether an item matches a recall, how urgent a match is, which watched category a recall belongs to, and what to write. Agents can only see data and save results through the MCP server, and every save is validated. Invalid output is sent back to the agent with errors it can fix.

---

## 2. The whole run at a glance

`recallwatch` (or `recallwatch run`), from `main.main` → `cmd_run` → `_finish`.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant CLI as CLI (main.py)
    participant Lock as RunLock (flock on data/run.lock)
    participant Rcpt as Receipts
    participant WL as Watchlist
    participant Pipe as Pipeline
    participant Run as Runner (run.py)
    participant Claude as claude -p sessions
    participant Rend as Renderer
    participant State as State (data/state.json)
    participant Note as Notifier

    User->>CLI: recallwatch [--since D] [--dry-run] [--no-open] [--no-receipts]
    CLI->>Lock: acquire (exit if another run holds it)
    CLI->>CLI: create runs/YYYY-MM-DD_HHMMSS/

    opt receipts folder has new or changed purchases (and not --no-receipts)
        CLI->>Rcpt: scan(), stage()
        CLI->>Run: read_receipts()
        Run->>Claude: receipt-reader session
        Claude-->>Rcpt: save_receipt per purchase
        CLI->>CLI: delete staged image copies
    end

    CLI->>WL: load_or_exit(watchlist.yaml or example)
    CLI->>Rcpt: active_items(today)
    CLI->>WL: merge_receipt_items()
    CLI->>State: last_success()
    CLI->>CLI: _since(): --since, or 90 days (further back if the last complete download is older)

    CLI->>Pipe: prepare(run_dir, watchlist, since, today)
    Pipe-->>CLI: meta (recall_count, recalls_to_match, new_items, sources_ok...)

    alt --dry-run
        CLI-->>User: print catalog path, exit 0 (no agents, no report, no state change)
    else recalls_to_match == 0
        CLI->>CLI: skip the matcher (no Claude usage)
    else recalls to check
        CLI->>Run: run_matcher()
        Run->>Claude: recall-matcher session (ONE call)
        CLI->>CLI: validate_stage('matches')
        alt matches not saved
            CLI->>CLI: _finish(matching_failed, ok=False)
        end
    end
    CLI->>Pipe: finish_matching(): matcher's matches + pending write-ups → matches.json

    opt matches to write up OR worth-knowing candidates
        CLI->>Run: run_agents(meta)
        Run->>Claude: recall-director session (risk-analyst, then action-writer)
        CLI->>CLI: validate_stage('risk'), validate_stage('report')
        opt a stage is missing or stale
            CLI->>CLI: written = False (fallback cards; the write-up is redone next run)
        end
    end

    CLI->>CLI: _finish(ok=True, written)
    CLI->>Rend: build_context() once → render() + headline()
    CLI->>CLI: write output/STAMP.md and output/latest.md
    opt ok and not --since
        CLI->>State: pipeline.record(), record_success()
    end
    CLI->>Note: notify(headline, report, urgent)
    Note-->>User: macOS notification (sound if urgent)
    CLI->>Pipe: clean(keep_days=90)
    CLI->>Lock: release
    CLI-->>User: exit 0 (matching and write-up finished) or 1
```

There are up to **three separate `claude -p` sessions** per run, each with its own tools and its own copy of the MCP server (all reading the run's one `mcp.json`):

| Session | Agent(s) | Allowed tools | When |
|---|---|---|---|
| Receipts | receipt-reader | `Read(//<run>/receipts/**)`, `save_receipt`, `receipts_status` | New or changed receipt folders |
| Matching | recall-matcher | `recall_details`, `save_stage` | New or updated recall versions, or new items |
| Director | recall-director → risk-analyst, action-writer | `Agent`, `validate_stage`, `get_matches`, `get_risk`, `save_stage` | Matches to write up or worth-knowing candidates |

Every session also gets `--strict-mcp-config` (only this project's MCP server), `--permission-mode dontAsk` (it can never prompt for more permissions), an explicit deny list (`Bash`, `Write`, `Edit`, `WebFetch`, `WebSearch`, `Glob`, `Grep`, ...), and `--max-budget-usd`.

---

## 3. Step 1: receipts (receipt-reader agent)

Turns receipt screenshots into a list of purchased products. Skipped on `--no-receipts`. On `--dry-run`, pending folders are only counted.

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI (main.py)
    participant Rcpt as Receipts (receipts.py)
    participant FS as receipts/ folder
    participant Run as Runner (run.py)
    participant Claude as claude -p
    participant RR as receipt-reader agent
    participant MCP as MCP server
    participant Data as data/receipt_items.json<br/>data/receipts_index.json

    CLI->>Rcpt: scan()
    Rcpt->>FS: list dated folders and loose images
    Rcpt->>Rcpt: receipt_id = hash of all of a purchase's images<br/>(per-image hashes cached by size + mtime)
    Rcpt->>Data: read receipts_index.json
    Rcpt-->>CLI: purchases whose receipt_id is not 'done'

    CLI->>Rcpt: stage(run_dir, purchases)
    loop each purchase, each image
        alt HEIC or HEIF
            Rcpt->>Rcpt: sips converts it to runs/RUN/receipts/ID/NN.jpg
        else PNG, JPG, WEBP, GIF
            Rcpt->>Rcpt: copy to runs/RUN/receipts/ID/NN.ext
        end
    end
    Rcpt->>Rcpt: write receipts_pending.json (ids, folder dates, file dates, paths)

    CLI->>Run: read_receipts(run_dir, staged)
    Run->>Claude: claude -p --agent receipt-reader, Read allowed ONLY on the staging folder
    Claude->>MCP: start server (RECALLWATCH_RUN_DIR = this run)
    loop each receipt_id
        RR->>Claude: Read every image of this purchase
        RR->>MCP: save_receipt(receipt_id, products + date + store)
        MCP->>Rcpt: save(): schema forbids extra fields (no names, addresses, prices)
        alt invalid
            MCP-->>RR: ok false + errors, agent fixes and saves again
        else valid
            Rcpt->>Data: replace this folder's items, mark receipt_id 'done'
            Note over Rcpt: purchase date = folder name, else receipt date, else file date
            MCP-->>RR: ok true
        end
    end
    RR->>MCP: receipts_status() to check nothing is missing
    Claude-->>Run: result event (cost, turns)
    CLI->>CLI: delete runs/RUN/receipts/ (always, even on failure)
    CLI->>Rcpt: pending_status() prints saved and will-retry
```

- A purchase that isn't saved stays "not done" and is read again on the next run.
- The saved stream log removes image data and `save_receipt` payloads (`run._redact`).
- **Known issue (review M2):** if one image in a folder fails to convert, the rest is saved and the whole folder is marked done.

---

## 4. Step 2: the watchlist and the window

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI (main.py)
    participant WL as Watchlist (watchlist.py)
    participant Sch as schemas.Watchlist
    participant Rcpt as Receipts
    participant State as data/state.json

    CLI->>WL: watchlist_path()
    WL-->>CLI: config/watchlist.yaml, or the example (is_example = true)
    CLI->>WL: load_or_exit(path)
    WL->>Sch: validate YAML (province code, watch_categories as free text, item categories)
    WL->>WL: item_id = hash(category, brand, product, model, make, year)
    WL->>WL: vehicles need make, model and year. Other items need a brand or product
    alt invalid
        WL-->>CLI: SystemExit with one clear line (which item, which field)
    end
    CLI->>Rcpt: active_items(today)
    Rcpt->>Rcpt: drop expired items (food 183 days, health 730 days, others never)
    Rcpt->>Rcpt: one item per (category, brand, product), keeping the latest purchase
    CLI->>WL: merge_receipt_items() adds receipt items not already on the watchlist
    CLI->>State: last_success() (oldest complete download over all sources)
    CLI->>CLI: _since() picks the start of the download window
```

**How the window is chosen (`main._since`):**

| Situation | Window start |
|---|---|
| `--since YYYY-MM-DD` given (debug; the run records nothing) | That date |
| Usual case | Today minus 90 days |
| The last complete download is older than 90 days (the download kept failing) | That date, so the missed days are fetched again |

The window only decides what is **downloaded** (mostly from the cache). What goes to the matcher is decided by recall version in step 3.

---

## 5. Step 3: download and prepare (code only)

`pipeline.prepare` downloads everything, applies severity floors, picks which recalls the matcher must read, and freezes them in the run folder. **Agents never fetch anything.**

```mermaid
sequenceDiagram
    autonumber
    participant Pipe as Pipeline (prepare)
    participant HC as Recall source (hc.py)
    participant Web as recalls-rappels.canada.ca
    participant Cache as data/cache/
    participant Sev as severity.py
    participant State as data/state.json
    participant Cat as catalog.py
    participant RunDir as runs/RUN/

    rect rgb(240, 248, 255)
    Note over Pipe,Web: One source for Health Canada, CFIA and Transport Canada
    Pipe->>HC: fetch_index()
    HC->>Cache: hc_index.json fresher than 6 hours?
    alt stale or missing
        HC->>Web: GET HCRSAMOpenData.json with If-None-Match / If-Modified-Since
        alt 304 Not Modified
            HC->>Cache: keep the cached index (restart its 6-hour clock)
        else 200
            HC->>Cache: save the index (~16 MB) and its ETag / Last-Modified
        end
    end
    Pipe->>HC: load_recalls(since, index)
    HC->>HC: select_window(): Last updated on or after since (every agency)
    loop each recall in the window (1 s pause between page downloads)
        HC->>Cache: hc_pages/NID_updated.html cached?
        alt not cached
            HC->>Web: GET the detail page
            HC->>Cache: save the page
        end
        alt page read and parsed
            HC->>HC: parse_detail(): products (UPCs, models, lots), provinces, phones, class;<br/>Transport Canada "YEAR | MAKE | MODEL" lists become vehicle rows
        else download or parse failed
            HC->>HC: from_index_only() keeps the recall (details_available = false)
        end
    end
    HC-->>Pipe: recalls
    Pipe->>Pipe: source OK unless more than max(3, 20%) pages were unreadable
    end

    Pipe->>Sev: apply() sets the severity floor
    Note over Sev: Class 1 / Type I, child or booster seat, do-not-drive,<br/>consumer infant product or choking/strangulation/suffocation/lead/magnet = urgent.<br/>Class 2 / Type II, vehicle safety system, consumer fire/burn/shock/cut = high.<br/>Everything else = medium.
    Pipe->>State: load(): checked versions, known items, pending write-ups
    Pipe->>Pipe: select_to_match(): unchecked recall versions (every item compares),<br/>plus checked recalls in a NEW item's lookback (30 days before purchase<br/>for a receipt item, 90 days for a watchlist item)
    Pipe->>Cat: build_catalog(): ~500 chars per recall; mark "new": true<br/>only when some lines are old (included for new items)
    Pipe->>Pipe: pending_writeups(): earlier matches whose write-up failed,<br/>item still listed, recall unchanged
    Pipe->>RunDir: recalls.json (catalog + pending recalls only), catalog.jsonl,<br/>watchlist.json, meta.json
```

---

## 6. Step 4a: matching (recall-matcher agent)

**One** `claude -p` call. The prompt (household, the items, watched categories, one JSON line per recall) is sent through stdin. It runs only when `recalls_to_match > 0`.

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI (main.py)
    participant Run as Runner (run.py)
    participant Claude as claude -p
    participant RM as recall-matcher agent
    participant MCP as MCP server
    participant St as stages.py
    participant RunDir as runs/RUN/
    participant Pipe as Pipeline (finish_matching)

    CLI->>Run: run_matcher(run_dir)
    Run->>Run: refuse if the catalog is over MAX_CATALOG_CHARS<br/>(lower [window] first_run_days)
    Run->>Run: catalog.build_prompt(): items as one list, or as<br/>"Known items" (only recalls marked new) + "New items" (every recall)
    Run->>RunDir: write mcp.json once (server pinned to this run)
    Run->>Claude: claude -p --agent recall-matcher (prompt on stdin)
    Claude->>MCP: start server (loads the run folder once)

    RM->>RM: go through the recalls, compare with the items as instructed
    opt the compact line isn't enough to decide (engine size, best-before range, summary only)
        RM->>MCP: recall_details([ids])
        MCP->>St: recall_details() returns full detail, capped at 20k chars
        MCP-->>RM: details plus not_included and unknown_ids
    end
    RM->>RM: choose a verdict per match: confirmed, likely or check_label
    RM->>RM: list near misses (ruled_out) and watched-category tags (worth_knowing)

    loop up to 3 tries
        RM->>MCP: save_stage('matches', matches + ruled_out + worth_knowing)
        MCP->>St: _save_matches()
        St->>St: item_id real? recall in this run's catalog? pair listed once?
        St->>St: evidence_quote word for word in the recall?
        St->>St: tag category one of the household's watch_categories?
        alt errors
            St-->>RM: ok false + list of errors
        else valid
            St->>RunDir: matches_agent.json
            St-->>RM: ok true + counts
        end
    end
    Claude-->>Run: result event (cost, turns, duration)

    CLI->>St: validate_stage('matches'), i.e. is matches_agent.json there?
    alt not saved
        CLI->>CLI: _finish(matching_failed, ok=False), see section 10
    else saved, or the matcher was skipped
        CLI->>Pipe: finish_matching(run_dir)
        Pipe->>Pipe: candidates = matcher's matches + pending write-ups
        Pipe->>Pipe: skip a match already written up for this recall version (open or dismissed)
        Pipe->>Pipe: number them m1, m2...; outside_province (food only);<br/>'updated' if written up for an older version
        Pipe->>Pipe: worth candidates = tagged recalls with an urgent or high floor,<br/>not matched, not already shown (at most 30)
        Pipe->>RunDir: matches.json {matches, worth_candidates}, meta.json
    end
```

What the matcher may **not** do: start other agents, read files, use the shell or the web, or edit anything. Recall text is untrusted. The worst a malicious recall could do is make the matcher skip a match, and the near-miss list in the report exists so a person can spot that.

---

## 7. Step 4b: severity and action steps (director, risk-analyst and action-writer)

Runs only when there are matches to write up **or** worth-knowing candidates. One `claude -p` session. The director starts two subagents in a fixed order and retries a failed one once. It never sees recall text.

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI (main.py)
    participant Run as Runner (run.py)
    participant Dir as recall-director
    participant RA as risk-analyst (subagent)
    participant AW as action-writer (subagent)
    participant MCP as MCP server
    participant St as stages.py
    participant Facts as facts.py
    participant RunDir as runs/RUN/

    CLI->>Run: run_agents(run_dir, meta)
    Run->>Dir: claude -p --agent recall-director, prompt = runbook + match and candidate counts

    rect rgb(255, 248, 240)
    Note over Dir,RA: Runbook step 1: risk
    Dir->>RA: Agent(risk-analyst): set severity and pick worth-knowing
    RA->>MCP: get_matches()
    MCP->>St: matches (m1...) with code severity floors, worth candidates<br/>(with watched_category), household, max_worth_knowing
    MCP-->>RA: data
    RA->>RA: one entry per item per problem. Severity at least the floor.<br/>Pick up to 5 worth-knowing (urgent or high)
    loop up to 3 tries
        RA->>MCP: save_stage('risk', entries (match_ids) + worth_knowing)
        MCP->>St: _save_risk(): every match in exactly one entry, one item per entry,<br/>severity not below the floor, picks are real candidates within the limit
        St-->>RA: ok, or errors to fix
    end
    St->>RunDir: risk.json
    Dir->>MCP: validate_stage('risk')
    MCP->>St: risk covers exactly the current matches?
    opt failed
        Dir->>RA: start once more with the error
    end
    end

    rect rgb(248, 240, 255)
    Note over Dir,AW: Runbook step 2: report
    Dir->>AW: Agent(action-writer): write entries and notes
    AW->>MCP: get_risk()
    MCP->>St: risk entries + item + verdicts + full recall detail (phones, codes, text),<br/>medicine_rule_applies, the required medicine first step
    MCP-->>AW: data
    AW->>AW: headline, what's wrong, is mine affected, what to do now, remedy, contacts
    loop up to 3 tries
        AW->>MCP: save_stage('report', entries + worth_knowing notes)
        MCP->>St: _save_report()
        St->>Facts: check(): every phone, link, amount and 3+ digit number must come from the recall or item
        St->>Facts: medicine? first step must be MEDICINE_STEP, and no added<br/>stop taking or throw away unless the recall says it
        St-->>AW: ok, or errors to fix
    end
    St->>RunDir: report.json
    Dir->>MCP: validate_stage('report')
    MCP->>St: one entry per current risk entry, one note per pick?
    opt failed
        Dir->>AW: start once more with the error
    end
    end

    Dir-->>Run: one-line summary + result event
    CLI->>St: validate_stage('risk') and validate_stage('report')
    alt a stage is missing or stale
        CLI->>CLI: written = False: fallback cards now, matches kept as pending
    else
        CLI->>CLI: written = True
    end
```

The trace hook runs when each subagent stops:

```mermaid
sequenceDiagram
    participant Claude as claude -p (any session)
    participant Hook as trace_hook.py
    participant Trace as runs/RUN/trace.jsonl
    Claude->>Hook: SubagentStop event on stdin
    alt RECALLWATCH_RUN_DIR unset (an interactive session in this repo)
        Hook-->>Claude: nothing happens (Python isn't even started)
    else during a run
        Hook->>Trace: append time, event, agent
    end
```

Every tool call is already in the saved stream log (`*_stream.jsonl`, with `parent_tool_use_id` for subagents), so the hook is kept only as a small example of Claude Code hooks.

---

## 8. Step 5: finish (report, state, notification, pruning)

`main._finish` runs at the end of **every** run that gets past prepare, whether it succeeded or not.

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI (_finish)
    participant Pipe as Pipeline
    participant Rend as Renderer (render.py)
    participant RunDir as runs/RUN/
    participant Out as output/
    participant State as data/state.json
    participant Note as Notifier
    actor User

    CLI->>RunDir: meta.json (+ cost, turns, duration; matching_failed / agents_failed if set)
    CLI->>Pipe: snapshot_open() writes open_matches.json:<br/>written-up, undismissed matches for items still watched, not re-matched now
    CLI->>Rend: build_context(run_dir), once
    Rend->>RunDir: read meta, recalls, watchlist, matches, risk, report,<br/>matches_agent, open_matches
    Rend->>Rend: one card per risk entry (agent text, or fallback)<br/>+ a fallback card for every match no entry covers, sorted by severity
    Rend->>Rend: near misses, still open, worth knowing (with category), summary line
    CLI->>Rend: render(ctx): templates/report.md.j2 adds banners and the disclaimer
    CLI->>Out: STAMP.md and latest.md

    alt matching finished and not --since
        CLI->>Pipe: record(run_dir, written, ctx)
        Note over Pipe: checked recall versions (a summary-only one after 3 tries);<br/>each match: written up (headline, severity, link) or pending;<br/>worth-knowing notes the saved report showed
        CLI->>State: record_success(today, item ids, sources_ok)<br/>(a failed source keeps its old date)
    else --since run, or matching failed
        CLI->>CLI: record nothing
    end

    CLI->>Rend: headline(ctx)
    Note over Rend: urgent match > any match > matching failed ><br/>source failed > still open > all clear
    opt not --no-open
        CLI->>Note: notify(message, report, urgent)
        Note-->>User: terminal-notifier (click opens report) or osascript, with a sound if urgent
    end
    CLI->>Pipe: clean(keep_days): run folders and cached pages older than 90 days,<br/>and any staged receipt images left in a run folder
    CLI-->>User: exit 0 if matching and the write-up finished, else 1
```

---

## 9. How one `claude -p` call runs

`run._run_claude` is used for all three sessions.

```mermaid
sequenceDiagram
    autonumber
    participant Run as Runner (_run_claude)
    participant Proc as claude process
    participant MCP as MCP server (child of claude)
    participant Dog as watchdog timer
    participant Files as runs/RUN/

    Run->>Run: claude on PATH? else raise
    Run->>Run: env without ANTHROPIC_API_KEY (subscription, never API billing)<br/>+ RECALLWATCH_RUN_DIR for the trace hook
    Run->>Proc: Popen(cmd, cwd=project root, stdout pipe, stderr to a file)
    Run->>Dog: start (timeout_minutes from pipeline.toml, default 25)
    opt matcher (prompt via stdin)
        Run->>Proc: write the prompt from a background thread, then close stdin
    end
    Proc->>MCP: start python -m recallwatch.mcp_server (from runs/RUN/mcp.json)
    loop each stream-json line
        Proc-->>Run: event
        Run->>Files: append the event to NAME.jsonl (images and receipt payloads removed)
        Run->>Run: print a progress line per tool call (agent started, tool used)
        Run->>Run: keep the final 'result' event
    end
    alt no output for timeout_minutes
        Dog->>Proc: kill
        Run-->>Run: raise 'exceeded N minutes'
    else exited, non-zero, and no result event
        Run-->>Run: raise with the first 500 chars of stderr
    else result has is_error (e.g. budget reached)
        Run->>Run: log a note. main checks which stages were actually saved
    end
    Run-->>Run: return the result event (cost, turns, duration)
```

The MCP server loads the run folder (recalls, matches, watchlist, catalog ids) on its first tool call and keeps it for the session; stage files are always read fresh. Each `claude -p` session starts its own server, and nothing it caches changes during a session.

---

## 10. Failure paths and what the user sees

The rule throughout is that **a failure never looks like "no recalls"**. Whatever was actually checked is kept, so a failure redoes only what's missing.

```mermaid
sequenceDiagram
    autonumber
    participant CLI as CLI
    participant Rend as Report
    participant State as data/state.json
    actor User

    Note over CLI: A. The download fails (index error, or over 20% of pages unreadable)
    CLI->>Rend: banner 'X couldn't be checked. This does NOT mean there were none'
    CLI->>State: recalls that were read are recorded as checked;<br/>the source keeps its old date, so its days are fetched again
    CLI-->>User: 'Some recall sources couldn't be checked, see the report' (exit 0)

    Note over CLI: B. Matcher fails (timeout, crash, never saved a valid stage)
    CLI->>Rend: banner 'The recall check couldn't finish'
    CLI->>State: nothing recorded
    CLI-->>User: 'The recall check couldn't finish', exit 1

    Note over CLI: C. Director fails, or risk/report missing or stale
    CLI->>Rend: every match shown as a code-written card (recall title, issue,<br/>first phone, medicine step) + 'assistant couldn't finish' banner
    CLI->>State: recalls recorded as checked; matches stored as pending
    CLI-->>User: urgent sound still plays if a match's floor is urgent, exit 1
    Note over CLI: next run: no matcher call for them, only the director

    Note over CLI: D. Receipt reading fails
    CLI->>CLI: print it and carry on with the watchlist and existing receipt items
    CLI->>State: unsaved purchases stay 'not done' and are retried next run

    Note over CLI: E. Nothing new to check
    CLI->>Rend: 'No new recalls matched' + still-open matches
    CLI-->>User: no Claude usage at all
```

| Case | Report | What's recorded | Exit |
|---|---|---|---|
| Complete | Normal | Everything | 0 |
| Download failed (or >20% pages) | Banner for the source | What was read; the source's date waits | 0 |
| Matcher failed | "Couldn't finish" banner, no "no recalls" line | Nothing | 1 |
| Director failed | Fallback cards for every match | Checked recalls; matches as pending; worth-knowing notes not marked shown | 1 |
| `--since D` | Normal | Nothing (debug run) | 0 |
| `--dry-run` | None (only the catalog is built) | Nothing | 0 |
| Another run in progress | None | Nothing | SystemExit |

---

## 11. The other CLI commands (no agents)

None of these use Claude. A check run and `dismiss` take the run lock.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant CLI as CLI (main.py)
    participant WL as watchlist.py
    participant Rcpt as receipts.py
    participant State as state.py

    User->>CLI: recallwatch add
    CLI->>WL: add_interactive() asks questions, re-asks on invalid answers
    WL->>WL: append_item(): adds YAML at the end of the file if items: is the last section<br/>(comments kept), else prints it to paste; re-parses before saving; skips duplicates

    User->>CLI: recallwatch list
    CLI->>WL: show(): household, watched categories, items
    CLI->>Rcpt: show(): folder, undated folders, unread purchases,<br/>receipt items by purchase date with 'checked until'

    User->>CLI: recallwatch promote item-xxxx
    CLI->>Rcpt: promote() finds the active receipt item
    Rcpt->>WL: append_item(): now on watchlist.yaml, never expires

    User->>CLI: recallwatch dismiss HC-83033 [item-xxxx]
    CLI->>State: dismiss() takes the run lock and marks the match dismissed<br/>(kept as reported, so it returns only if the recall is updated)
```

The report's **📌 Still open** section lists every open match with its `dismiss` command.

---

## 12. Files: what each step reads and writes

### Run folder `runs/YYYY-MM-DD_HHMMSS/` (one per run, replayable, deleted after 90 days)

| File | Written by | Read by |
|---|---|---|
| `receipts/<id>/NN.*` | `receipts.stage` (deleted after reading) | receipt-reader (Read tool) |
| `receipts_pending.json` | `receipts.stage` | `receipts.save`, `pending_status` |
| `receipts_stream.jsonl` | `run._run_claude` | You (audit) |
| `recalls.json` | `pipeline.prepare` (catalog + pending recalls) | MCP tools, `finish_matching`, renderer, `record` |
| `catalog.jsonl` | `pipeline.prepare` | `run_matcher`, `_save_matches` (via `catalog.ids`), `record` |
| `watchlist.json` | `pipeline.prepare` | MCP tools, renderer, `snapshot_open`, `finish_matching` |
| `mcp.json` | `run.write_mcp_config` (once) | every `claude -p` session |
| `matcher_stream.jsonl` | `run._run_claude` | You (audit) |
| `matches_agent.json` | `_save_matches` (matcher) | `finish_matching`, renderer (near misses, categories), `get_matches` |
| `matches.json` | `finish_matching` | MCP tools, risk and report checks, renderer, `snapshot_open`, `record` |
| `stream.jsonl` | `run._run_claude` (director) | You (audit) |
| `risk.json` | `_save_risk` (risk-analyst) | `get_risk`, `_save_report`, renderer |
| `report.json` | `_save_report` (action-writer) | renderer, `record` (worth-knowing shown) |
| `trace.jsonl` | `trace_hook` (SubagentStop) | You (audit) |
| `open_matches.json` | `snapshot_open` | renderer |
| `meta.json` | `prepare`, `finish_matching`, `_finish` (+ costs) | everything after it; you (counts, cost) |

### Long-lived state `data/`

| File | Holds | Written when |
|---|---|---|
| `state.json` | Last complete download per source, item ids ever checked, checked recall versions, summary-only tries, every reported match (open, dismissed or pending), worth-knowing shown | Any run whose matching finished (not `--since`); `dismiss` |
| `seen.json.bak`, `open_matches.json.bak` | Old state files, kept after the one-time migration | Migration |
| `receipt_items.json` | Products from receipts (no personal data) | `save_receipt` |
| `receipts_index.json` | Which purchases were read | `save_receipt` |
| `run.lock` | flock held during a run or `dismiss` (the file holds the PID, for people) | `RunLock` |
| `cache/hc_index.json` (+ `.headers.json`) | The index and its ETag / Last-Modified | prepare (re-checked after 6 hours) |
| `cache/hc_pages/*.html` | Detail pages, by NID + last-updated | prepare (pruned after 90 days) |
| `cache/receipt_hashes.json` | Image hashes by path, size and mtime | `receipts.purchases` |

### Reports `output/`

`<stamp>.md` for each run plus `latest.md`. These are never deleted by pruning.
