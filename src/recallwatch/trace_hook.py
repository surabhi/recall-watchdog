"""Claude Code hook: append each tool call / subagent stop to runs/<run>/trace.jsonl.

Only active when RECALLWATCH_RUN_DIR is set (i.e. during `recallwatch run`).
"""

from __future__ import annotations

import json
import os
import sys
import time


def main() -> None:
    run_dir = os.environ.get("RECALLWATCH_RUN_DIR")
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return
    if not run_dir:
        return
    record = {
        "ts": time.time(),
        "event": event.get("hook_event_name"),
        "tool": event.get("tool_name"),
        "agent": event.get("agent_type") or event.get("subagent_type"),
        "input": {k: (str(v)[:200]) for k, v in (event.get("tool_input") or {}).items()},
    }
    with open(os.path.join(run_dir, "trace.jsonl"), "a") as f:
        f.write(json.dumps(record) + "\n")


if __name__ == "__main__":
    main()
