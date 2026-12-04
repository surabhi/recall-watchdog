"""Claude Code hook: append each tool call and subagent stop to runs/<run>/trace.jsonl.

Wired up in .claude/settings.json (PreToolUse, PostToolUse, SubagentStop) and run as
`python -m recallwatch.trace_hook` by Claude Code itself, not by our code. Only active when
RECALLWATCH_RUN_DIR is set (i.e. during `recallwatch run`), so interactive sessions aren't traced.
"""

from __future__ import annotations

import json
import os
import sys
import time


# WHAT: Registered in .claude/settings.json for PreToolUse, PostToolUse and SubagentStop. Reads the
#       hook event from stdin and appends a compact record (time, event, tool, agent, truncated input)
#       to the current run's trace.jsonl.
# WHY:  Gives an auditable, per-agent timeline of what every agent did (which tools, in what order)
#       without giving agents any write tool. It is a no-op outside `recallwatch run` (env var unset),
#       so interactive Claude Code sessions in this repo aren't traced (settings.json doesn't even start
#       Python then). Inputs are cut to 200 chars to keep the trace small; receipt payloads aren't logged.
# WHO CALLS: Claude Code's hook runner (inside every `claude -p` the CLI starts), via the commands in
#       .claude/settings.json; never called from Python code.
# REVIEW(U1): the saved stream-json logs already record every tool call with its subagent
#       (parent_tool_use_id). Keep this only as a hooks example; otherwise remove it and its settings.
def main() -> None:
    run_dir = os.environ.get("RECALLWATCH_RUN_DIR")
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return
    if not run_dir:
        return
    tool_input = event.get("tool_input") or {}
    if event.get("tool_name") == "mcp__recallwatch__save_receipt":
        # Receipt payloads stay out of the trace: a rejected one could contain personal details the
        # schema refused to save.
        tool_input = {"receipt_id": tool_input.get("receipt_id"), "data": "[not logged]"}
    record = {
        "ts": time.time(),
        "event": event.get("hook_event_name"),
        "tool": event.get("tool_name"),
        "agent": event.get("agent_type") or event.get("subagent_type"),
        "input": {k: (str(v)[:200]) for k, v in tool_input.items()},
    }
    with open(os.path.join(run_dir, "trace.jsonl"), "a") as f:
        f.write(json.dumps(record) + "\n")


if __name__ == "__main__":
    main()
