"""Local stdio MCP server: the only tools the agents get (seven thin wrappers over stages.py / receipts.py).

Started as a child process by each `claude -p --mcp-config runs/<run>/mcp.json --strict-mcp-config` (one
server per session); finds its run folder through RECALLWATCH_RUN_DIR. Tools appear to agents as
mcp__recallwatch__<name>, and each agent's .md `tools:` line plus run.py's allow list decide who sees which.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from pydantic import ValidationError

from . import config, receipts, stages

# WHAT: The stdio MCP server instance; each @mcp.tool below becomes mcp__recallwatch__<name>.
# WHY:  Least privilege: agents have no Bash/Write/Read/web tools, so these thin wrappers are their
#       ONLY way to see data and save results, and every save goes through code-side validation.
mcp = MCPServer("recallwatch")


# WHAT: The stages.Run for this server's run folder, loaded on the first tool call and kept for the life of
#       the process. Stage files (matches_agent, risk, report) are always read fresh by Run.load.
# WHY:  recalls.json can be large and validating every recall takes time, so reloading it per tool call made
#       each call slow. Each `claude -p` session starts its own server, and nothing the Run caches changes
#       during a session (matches.json is written between the matcher's session and the director's), so no
#       invalidation is needed (review O5: an mtime-keyed cache here never fired).
# WHO CALLS: recall_details, get_matches, get_risk, save_stage, validate_stage (every run-scoped tool).
_RUN: stages.Run | None = None


def _run() -> stages.Run:
    global _RUN
    if _RUN is None:
        _RUN = stages.Run(config.run_dir_from_env())
    return _RUN


# WHAT: Accept the stage payload as a JSON string (or an already-parsed dict).
# WHY:  Agents are told to send a JSON string; some clients pass objects, so both are accepted.
#       A JSONDecodeError is left to the caller, which turns it into a fixable error message for the agent.
# WHO CALLS: save_stage, save_receipt.
def _parse(data: str | dict) -> dict:
    if isinstance(data, dict):
        return data
    return json.loads(data)


# WHAT: recall-matcher reads full details for recalls it's unsure about (the catalog in its prompt is compact).
# WHY:  Some recalls are limited by details not in the catalog (engine size, best-before ranges); the
#       matcher checks them before choosing check_label vs. a confident verdict or no match.
# WHO CALLS: the recall-matcher agent (mcp__recallwatch__recall_details).
@mcp.tool()
def recall_details(recall_ids: list[str]) -> dict:
    """Full details (issue, what to do, all affected products, vehicles, text) for up to a few recalls.
    Ids that didn't fit in one result are listed in `not_included`; ask for them in another call."""
    return stages.recall_details(_run(), recall_ids)


# WHAT: risk-analyst reads the matcher's matches with code severity floors.
# WHY:  The floor is shown up front so the agent sets severity >= floor on the first try. Also returns the
#       worth-knowing candidates with the matcher's category and reason, for the risk-analyst to pick from.
# WHO CALLS: the risk-analyst subagent (mcp__recallwatch__get_matches).
@mcp.tool()
def get_matches() -> dict:
    """All matches found by the recall-matcher, with each recall's code severity floor,
    plus the 'worth knowing' candidates for the household's watched categories."""
    return stages.get_matches(_run())


# WHAT: action-writer reads the risk entries with full recall details (contacts, codes, text).
# WHY:  The writer may only use facts from these records; save_stage fact-checks against them. It reads
#       the risk stage, not the raw matches, so it writes only for what the risk-analyst kept.
# WHO CALLS: the action-writer subagent (mcp__recallwatch__get_risk).
@mcp.tool()
def get_risk() -> dict:
    """The saved risk entries with full recall details (contacts, affected products, text) for writing the report."""
    return stages.get_risk(_run())


# WHAT: Every worker agent's only write path. Validates schema + code rules and returns errors.
# WHY:  Typed hand-offs: invalid output is rejected with fixable error messages instead of being
#       passed downstream. Code checks (evidence quotes, severity floors, fact checks) live in stages.py,
#       which this wraps; bad JSON is reported the same way, as an error the agent can fix.
# WHO CALLS: recall-matcher ("matches"), risk-analyst ("risk"), action-writer ("report").
@mcp.tool()
def save_stage(stage: str, data: str) -> dict:
    """Validate and save a stage. stage is 'matches', 'risk' or 'report'; data is a JSON object string.
    Returns {"ok": true} or {"ok": false, "errors": [...]} — fix every error and save again."""
    try:
        payload = _parse(data)
    except json.JSONDecodeError as exc:
        return {"ok": False, "errors": [f"data is not valid JSON: {exc}"]}
    return stages.save_stage(_run(), stage, payload)


# WHAT: The director's gate between steps: has a stage been saved (and passed validation)?
# WHY:  Lets the director (an LLM orchestrator, kept deliberately as a learning goal) see whether a
#       subagent's stage is saved and current, and retry it once. main.cmd_run makes the same check by
#       calling stages.validate_stage directly.
# WHO CALLS: the recall-director agent (mcp__recallwatch__validate_stage).
@mcp.tool()
def validate_stage(stage: str) -> dict:
    """Director only: check that a stage ('matches', 'risk' or 'report') has been saved and passed validation."""
    return stages.validate_stage(_run(), stage)


# WHAT: receipt-reader saves the products from one purchase.
# WHY:  The schema (extra="forbid") has no fields for names, addresses, payment or order numbers,
#       so personal data from the screenshot has nowhere to go. Pydantic errors are flattened into
#       "field: message" strings the agent can act on.
# WHO CALLS: the receipt-reader agent (mcp__recallwatch__save_receipt), once per purchase.
@mcp.tool()
def save_receipt(receipt_id: str, data: str) -> dict:
    """Receipt reader only: save the products from one receipt image.
    data is a JSON object string: {"is_receipt": bool, "purchase_date": "YYYY-MM-DD" or null,
    "store": str or null, "items": [{"category": ..., "brand": ..., "product": ..., "size": ...}]}.
    No other fields are accepted (never send names, addresses, payment details, order numbers or prices)."""
    try:
        return receipts.save(config.run_dir_from_env(), receipt_id, _parse(data))
    except json.JSONDecodeError as exc:
        return {"ok": False, "errors": [f"data is not valid JSON: {exc}"]}
    except ValidationError as exc:
        return {"ok": False, "errors": [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]}


# WHAT: Which staged receipts are still unsaved.
# WHY:  Lets the receipt-reader self-check that it covered every purchase before finishing; main.cmd_run
#       reads the same status afterwards to report what will be retried next run.
# WHO CALLS: the receipt-reader agent (mcp__recallwatch__receipts_status).
@mcp.tool()
def receipts_status() -> dict:
    """Receipt reader only: which staged receipt images still need to be saved."""
    return receipts.pending_status(config.run_dir_from_env())


if __name__ == "__main__":
    mcp.run()
