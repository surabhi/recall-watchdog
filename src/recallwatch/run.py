"""Launch the agent team with headless Claude Code (`claude -p`) on your subscription."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config

ALLOWED = ["mcp__recallwatch", "mcp__recallwatch__*", "Agent", "Task"]
DENIED = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch", "Read", "Glob", "Grep"]


def write_mcp_config(run_dir: Path) -> Path:
    cfg = {"mcpServers": {"recallwatch": {
        "command": sys.executable,
        "args": ["-m", "recallwatch.mcp_server"],
        "env": {"RECALLWATCH_RUN_DIR": str(run_dir.resolve()), "RECALLWATCH_ROOT": str(config.ROOT),
                "RECALLWATCH_DATA_DIR": str(config.DATA_DIR)},
    }}}
    path = run_dir / "mcp.json"
    path.write_text(json.dumps(cfg, indent=1))
    return path


def build_prompt(meta: dict) -> str:
    runbook = (config.PROMPTS_DIR / "director_runbook.md").read_text()
    groups = [f"{g} ({n} pairs)" for g, n in meta["pairs_by_group"].items() if n]
    return (runbook
            + "\n\n## This run\n"
            + f"- Groups with candidate pairs: {', '.join(groups) or 'none'}\n"
            + f"- 'Worth knowing' candidates: {meta['worth_candidates']}\n")


def build_command(prompt: str, mcp_path: Path, agent: str = "recall-director",
                  allowed: list[str] | None = None, denied: list[str] | None = None) -> list[str]:
    s = config.settings()["agents"]
    return [
        "claude", "-p", prompt,
        "--agent", agent,
        "--model", s["model"],
        "--mcp-config", str(mcp_path), "--strict-mcp-config",
        "--permission-mode", "dontAsk",
        "--allowedTools", *(allowed or ALLOWED),
        "--disallowedTools", *(denied or DENIED),
        "--max-budget-usd", str(s["max_budget_usd"]),
        "--output-format", "stream-json", "--verbose",
    ]


def run_agents(run_dir: Path, meta: dict, log=print) -> dict:
    mcp_path = write_mcp_config(run_dir)
    return _run_claude(run_dir, build_command(build_prompt(meta), mcp_path), "stream.jsonl", log)


def read_receipts(run_dir: Path, staged: list[dict], log=print) -> dict:
    """Separate claude -p call: the receipt-reader may Read only this run's staged images."""
    mcp_path = write_mcp_config(run_dir)
    img_dir = (run_dir / "receipts").resolve()
    allowed = ["mcp__recallwatch__save_receipt", "mcp__recallwatch__receipts_status", f"Read(/{img_dir}/**)"]
    denied = [t for t in DENIED if t != "Read"] + ["Agent", "Task"]
    blocks = []
    for r in staged:
        when = f"purchase date {r['folder_date']} (from the folder name)" if r["folder_date"] else "date: read it from the receipt"
        imgs = "\n".join(f"    - {p}" for p in r["paths"])
        blocks.append(f"- receipt_id {r['receipt_id']} · folder '{r['key']}' · {when} · {len(r['paths'])} image(s):\n{imgs}")
    prompt = ("Each receipt_id below is ONE purchase. Read all of its images together and save its products "
              "once with save_receipt (one call per receipt_id). Then call receipts_status and fix anything missing.\n\n"
              + "\n".join(blocks))
    cmd = build_command(prompt, mcp_path, agent="receipt-reader", allowed=allowed, denied=denied)
    return _run_claude(run_dir, cmd, "receipts_stream.jsonl", log)


def _run_claude(run_dir: Path, cmd: list[str], stream_name: str, log) -> dict:
    if not shutil.which("claude"):
        raise RuntimeError("the `claude` CLI is not on PATH")
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # never switch to API billing
    env["RECALLWATCH_RUN_DIR"] = str(run_dir.resolve())
    timeout = config.settings()["agents"]["timeout_minutes"] * 60
    result: dict = {}
    start = time.time()
    with open(run_dir / stream_name, "w") as stream_log:
        proc = subprocess.Popen(cmd, cwd=config.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            stream_log.write(line)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            _log_event(event, log)
            if event.get("type") == "result":
                result = event
            if time.time() - start > timeout:
                proc.kill()
                raise RuntimeError(f"agent run exceeded {timeout // 60} minutes")
        proc.wait()
        err = proc.stderr.read() if proc.stderr else ""
        if err.strip():
            (run_dir / f"{stream_name}.stderr.txt").write_text(err)
    if proc.returncode != 0 and not result:
        raise RuntimeError(f"claude exited with code {proc.returncode}: {err.strip()[:500]}")
    return result


def _log_event(event: dict, log) -> None:
    if event.get("type") != "assistant":
        return
    inside = " ↳" if event.get("parent_tool_use_id") else ""
    for block in event.get("message", {}).get("content", []):
        if block.get("type") != "tool_use":
            continue
        name = block.get("name", "")
        args = block.get("input", {})
        if name in ("Agent", "Task"):
            log(f"  → agent {args.get('subagent_type', '?')}: {args.get('description', '')}")
        else:
            short = name.replace("mcp__recallwatch__", "")
            detail = args.get("group") or args.get("stage") or ""
            detail = detail or args.get("receipt_id") or Path(str(args.get("file_path", ""))).name
            log(f" {inside} {short} {detail}".rstrip())
