"""Launch the agents with headless Claude Code (`claude -p`) on the user's subscription, never the API.

Up to three separate sessions per run, each with its own least-privilege tool list: receipt-reader (Read
scoped to the staged images), recall-matcher (one call over the catalog via stdin) and recall-director
(starts risk-analyst then action-writer as subagents). They share the run's mcp.json (written once), stream
stream-json events to runs/<run>/*.jsonl (redacted), and enforce a timeout. Called only from main.cmd_run.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import catalog, config
from .schemas import Watchlist

# WHAT: Tool allow/deny lists passed to `claude -p`.
# WHY:  Least privilege. The director session (director + risk-analyst + action-writer) may use exactly
#       the tools those three agents list, plus Agent to start them; every built-in tool that could touch
#       the file system, shell or web is denied (recall text is untrusted input, so a prompt-injected agent
#       has nothing dangerous to call). "Task", the Agent tool's old name, is only ever denied.
#       The deny list isn't redundant with dontAsk: an allow rule in the user's own settings could
#       otherwise grant e.g. Bash, and an explicit deny wins.
ALLOWED = [
    "Agent",
    "mcp__recallwatch__validate_stage",
    "mcp__recallwatch__get_matches",
    "mcp__recallwatch__get_risk",
    "mcp__recallwatch__save_stage",
]
DENIED = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch", "Read", "Glob", "Grep"]


# WHAT: Write runs/<run>/mcp.json, which starts this package's MCP server with the run folder in its env.
# WHY:  A per-run config pins the server to this run's files; sys.executable keeps it in the same venv.
#       ROOT, HOME and DATA_DIR are passed too, so a test's temporary folders are the ones the server uses.
# WHO CALLS: run_matcher, run_agents and read_receipts, before each `claude -p` (only the first one writes).
def write_mcp_config(run_dir: Path) -> Path:
    path = run_dir / "mcp.json"
    if path.exists():  # one per run folder; every session of the run uses the same one
        return path
    cfg = {
        "mcpServers": {
            "recallwatch": {
                "command": sys.executable,
                "args": ["-m", "recallwatch.mcp_server"],
                "env": {
                    "RECALLWATCH_RUN_DIR": str(run_dir.resolve()),
                    "RECALLWATCH_ROOT": str(config.ROOT),
                    "RECALLWATCH_HOME": str(config.HOME),
                    "RECALLWATCH_DATA_DIR": str(config.DATA_DIR),
                },
            }
        }
    }
    path.write_text(json.dumps(cfg, indent=1))
    return path


# WHAT: The director's prompt: the fixed runbook plus this run's match and worth-knowing counts.
# WHY:  The director only orchestrates the risk-analyst and action-writer (matching already happened in
#       its own call); the counts let it skip the risk step when there is nothing to rate. The runbook is
#       a file in prompts/ so its orchestration rules can be read and edited without touching code.
# WHO CALLS: run_agents. (Not the matcher's prompt: that's catalog.build_prompt.)
def build_prompt(meta: dict) -> str:
    runbook = (config.PROMPTS_DIR / "director_runbook.md").read_text()
    matches = meta["matches"]
    return (
        runbook
        + "\n\n## This run\n"
        + f"- Matches found by the recall-matcher: {matches}\n"
        + f"- 'Worth knowing' candidates: {meta['worth_candidates']}\n"
    )


# WHAT: The `model:` from .claude/agents/<agent>.md frontmatter.
# WHY:  One source of truth for each agent's model. Subagents already read their own file; the lead
#       agent gets the same value through --model, so a change in the .md file applies everywhere.
#       Raises rather than defaulting, so a missing model line can't silently run on an unintended model.
# WHO CALLS: build_command, for the lead agent of each session.
def agent_model(agent: str) -> str:
    text = (config.ROOT / ".claude" / "agents" / f"{agent}.md").read_text()
    front = text.split("---")[1] if text.startswith("---") else ""
    for line in front.splitlines():
        if line.startswith("model:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError(f".claude/agents/{agent}.md has no model: line")


# WHAT: The full `claude -p` command line for one headless agent session. With prompt=None the prompt
#       is read from stdin (used for the matcher's large catalog).
# WHY:  dontAsk + explicit allow/deny = unattended runs that can't prompt for (or gain) permissions;
#       --strict-mcp-config ignores any other MCP servers the user has configured; --setting-sources project
#       loads only this repo's .claude/ settings, so the user's own hooks, permissions and instructions can't
#       change how the agents behave (review M7; checked with CLI 2.1.336); --max-budget-usd
#       caps usage; stream-json gives an event log we save and parse.
#       allowed/denied default to the director session's lists; callers pass narrower ones. `model`
#       overrides the agent file's model (used by the matching eval to compare models).
# WHO CALLS: run_matcher (prompt via stdin), run_agents (director) and read_receipts.
def build_command(
    prompt: str | None,
    mcp_path: Path,
    agent: str = "recall-director",
    allowed: list[str] | None = None,
    denied: list[str] | None = None,
    model: str | None = None,
) -> list[str]:
    s = config.settings()["agents"]
    return [
        "claude",
        "-p",
        *([prompt] if prompt is not None else []),
        "--agent",
        agent,
        "--model",
        model or agent_model(agent),
        "--mcp-config",
        str(mcp_path),
        "--strict-mcp-config",
        "--setting-sources",
        "project",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        *(allowed or ALLOWED),
        "--disallowedTools",
        *(denied or DENIED),
        "--max-budget-usd",
        str(s["max_budget_usd"]),
        "--output-format",
        "stream-json",
        "--verbose",
    ]


# WHAT: The matcher's tool permissions: read recall details and save its matches, nothing else.
# WHY:  Least privilege. The matcher sees untrusted recall text, so it gets no file, shell, web or Agent tools.
MATCHER_ALLOWED = ["mcp__recallwatch__recall_details", "mcp__recallwatch__save_stage"]


# WHAT: The single matching call: the recall-matcher agent reads every item and the compact catalog of the
#       recalls to check (sent through stdin) and saves its matches with save_stage("matches").
# WHY:  All matching is done by the model, in one call. stdin is used because a full 90-day catalog is
#       ~250 KB, too large to pass comfortably as a command-line argument. Raises if the catalog is too big
#       for one context, so the user can shorten the window instead of the run failing mid-way. (Not
#       --since: a --since run records nothing, so the next run would be just as big.)
#       Agent/Task are also denied, so the matcher can't hand its judgment to an unconstrained subagent.
#       Success is judged by the caller from the saved stage, not from this call's result.
# WHO CALLS: main.cmd_run (step 4a), only when pipeline.prepare found recalls to match.
def run_matcher(run_dir: Path, log=print, model: str | None = None) -> dict:
    text = (run_dir / "catalog.jsonl").read_text()
    if len(text) > catalog.MAX_CATALOG_CHARS:
        raise RuntimeError(
            f"the recall list is too large for one matching call ({len(text):,} characters); "
            "lower [window] first_run_days in config/pipeline.toml"
        )
    wl = Watchlist.model_validate_json((run_dir / "watchlist.json").read_text())
    meta = json.loads((run_dir / "meta.json").read_text())
    n = len(text.splitlines()) if text else 0
    prompt = catalog.build_prompt(wl, text, n, meta.get("new_items"))
    mcp_path = write_mcp_config(run_dir)
    denied = DENIED + ["Agent", "Task"]
    cmd = build_command(None, mcp_path, agent="recall-matcher", allowed=MATCHER_ALLOWED, denied=denied, model=model)
    return _run_claude(run_dir, cmd, "matcher_stream.jsonl", log, stdin_text=prompt)


# WHAT: Run the recall-director session after matching: the director starts the risk-analyst, checks its
#       save with validate_stage, then starts the action-writer (retrying a failed subagent once).
# WHY:  Severity and action steps are judgment, kept in agents; orchestration by an LLM director is a
#       deliberate multi-agent learning goal. Runs with the default ALLOWED/DENIED lists.
# WHO CALLS: main.cmd_run (step 4b), only when there are new matches or worth-knowing candidates.
def run_agents(run_dir: Path, meta: dict, log=print) -> dict:
    mcp_path = write_mcp_config(run_dir)
    return _run_claude(run_dir, build_command(build_prompt(meta), mcp_path), "stream.jsonl", log)


# WHAT: A separate `claude -p` session for the receipt-reader, listing each staged purchase and its images.
# WHY:  Image reading needs the Read tool, so it is isolated from the recall team and scoped to this
#       run's staged copies only: "Read(//abs/path/**)" (the leading "//" is Claude Code's syntax for an
#       absolute path; img_dir already starts with "/"). Agent/Task are denied so it can't spawn helpers.
#       The prompt groups images by purchase so overlapping screenshots of one order become one save.
# WHO CALLS: main.cmd_run (step 1), after receipts.stage copied new purchase folders into the run.
def read_receipts(run_dir: Path, staged: list[dict], log=print) -> dict:
    """Separate claude -p call: the receipt-reader may Read only this run's staged images."""
    mcp_path = write_mcp_config(run_dir)
    img_dir = (run_dir / "receipts").resolve()
    allowed = ["mcp__recallwatch__save_receipt", "mcp__recallwatch__receipts_status", f"Read(/{img_dir}/**)"]
    denied = [t for t in DENIED if t != "Read"] + ["Agent", "Task"]
    blocks = []
    for r in staged:
        when = (
            f"purchase date {r['folder_date']} (from the folder name)"
            if r["folder_date"]
            else "date: read it from the receipt"
        )
        imgs = "\n".join(f"    - {p}" for p in r["paths"])
        blocks.append(
            f"- receipt_id {r['receipt_id']} · folder '{r['key']}' · {when} · {len(r['paths'])} image(s):\n{imgs}"
        )
    prompt = (
        "Each receipt_id below is ONE purchase. Read all of its images together and save its products "
        "once with save_receipt (one call per receipt_id). Then call receipts_status and fix anything missing.\n\n"
        + "\n".join(blocks)
    )
    cmd = build_command(prompt, mcp_path, agent="receipt-reader", allowed=allowed, denied=denied)
    return _run_claude(run_dir, cmd, "receipts_stream.jsonl", log)


# WHAT: Start `claude -p` (optionally writing the prompt to stdin), save every stream-json line to the run
#       folder, print progress, and return the final "result" event (cost, turns, duration). A watchdog
#       timer kills the process after timeout_minutes even if it prints nothing; stderr goes straight to a
#       file; the prompt is written to stdin from a thread.
# WHY:  ANTHROPIC_API_KEY is removed so the CLI uses the user's subscription, never API billing (a project
#       constraint). The saved stream is the audit log. The timer catches a silent hang; stderr in a file
#       (not a pipe read at the end) and stdin in a thread mean no pipe can fill up and deadlock the run.
#       An error result (e.g. the budget cap was reached) is logged but not raised: main checks which
#       stages were actually saved, and a saved stage has already passed validation.
#       Raises RuntimeError only for: claude missing, timeout, or a non-zero exit with no result event.
# WHO CALLS: run_matcher, run_agents, read_receipts.
def _run_claude(run_dir: Path, cmd: list[str], stream_name: str, log, stdin_text: str | None = None) -> dict:
    if not shutil.which("claude"):
        raise RuntimeError("the `claude` CLI is not on PATH")
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # never switch to API billing
    env["RECALLWATCH_RUN_DIR"] = str(run_dir.resolve())  # read by trace_hook
    timeout = config.settings()["agents"]["timeout_minutes"] * 60
    result: dict = {}
    err_path = run_dir / f"{stream_name}.stderr.txt"
    with open(run_dir / stream_name, "w") as stream_log, open(err_path, "w") as err_file:
        proc = subprocess.Popen(
            cmd,
            cwd=config.ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=err_file,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        timed_out = threading.Event()

        # WHAT: Mark the timeout and kill claude.
        # WHY:  A hung session that prints nothing would otherwise block the run forever.
        # WHO CALLS: the threading.Timer watchdog below, after timeout_minutes.
        def _kill() -> None:
            timed_out.set()
            proc.kill()

        watchdog = threading.Timer(timeout, _kill)
        watchdog.start()
        if stdin_text is not None:
            # WHAT: Write the prompt to stdin and close it.
            # WHY:  In a thread, so a large prompt can't deadlock against stdout filling up mid-write.
            # WHO CALLS: a daemon thread started right below, only when stdin_text is given.
            def _feed() -> None:
                assert proc.stdin is not None  # stdin=PIPE whenever stdin_text is given
                try:
                    proc.stdin.write(stdin_text)
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass  # the process exited early; its exit code and stderr explain why

            threading.Thread(target=_feed, daemon=True).start()
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    stream_log.write(line)
                    continue
                stream_log.write(json.dumps(_redact(event), ensure_ascii=False) + "\n")
                _log_event(event, log)
                if event.get("type") == "result":
                    result = event
            proc.wait()
        finally:
            watchdog.cancel()
    err = err_path.read_text()
    if not err.strip():
        err_path.unlink()
    if timed_out.is_set():
        raise RuntimeError(f"agent run exceeded {timeout // 60} minutes and was stopped")
    if result.get("is_error"):
        log(f"  note: claude reported an error result ({result.get('subtype', 'unknown')}); checking saved stages")
    if proc.returncode != 0 and not result:
        raise RuntimeError(f"claude exited with code {proc.returncode}: {err.strip()[:500]}")
    return result


# WHAT: A copy of a stream event with image data and receipt payloads removed.
# WHY:  The saved stream is an audit log, not a second copy of the user's receipt screenshots (base64
#       images from the Read tool) or of what the reader extracted (kept only in receipt_items.json).
#       Without this, the log kept megabytes of purchase history per run. Recursive, since the payload can
#       sit at any depth inside an event.
# WHO CALLS: _run_claude, on every parsed stream event before it is written to disk.
def _redact(value):
    if isinstance(value, dict):
        if value.get("type") == "image":
            return {"type": "image", "source": "[removed]"}
        if value.get("name") == "mcp__recallwatch__save_receipt" and isinstance(value.get("input"), dict):
            return {**value, "input": {"receipt_id": value["input"].get("receipt_id"), "data": "[removed]"}}
        return {k: _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


# WHAT: Print one short progress line per tool call ("→ agent risk-analyst", " ↳ save_stage risk").
# WHY:  A run takes minutes; live progress shows the user which agent is working, without dumping JSON.
#       parent_tool_use_id marks a call made inside a subagent, so the director's team reads as a tree.
# WHO CALLS: _run_claude, for each stream event.
def _log_event(event: dict, log) -> None:
    if event.get("type") != "assistant":
        return
    inside = " ↳" if event.get("parent_tool_use_id") else ""  # tool call made inside a subagent
    for block in event.get("message", {}).get("content", []):
        if block.get("type") != "tool_use":
            continue
        name = block.get("name", "")
        args = block.get("input", {})
        if name in ("Agent", "Task"):
            log(f"  → agent {args.get('subagent_type', '?')}: {args.get('description', '')}")
        else:
            short = name.replace("mcp__recallwatch__", "")
            detail = args.get("stage") or ", ".join(args.get("recall_ids") or []) or ""
            detail = detail or args.get("receipt_id") or Path(str(args.get("file_path", ""))).name
            log(f" {inside} {short} {detail}".rstrip())
