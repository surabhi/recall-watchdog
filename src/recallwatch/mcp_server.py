"""Local stdio MCP server: the only tools the agents get.

Started by `claude -p --mcp-config runs/<run>/mcp.json --strict-mcp-config`.
Tools appear to agents as mcp__recallwatch__<name>.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from pydantic import ValidationError

from . import config, receipts, stages

mcp = MCPServer("recallwatch")


def _run() -> stages.Run:
    return stages.Run(config.run_dir_from_env())


def _parse(data: str | dict) -> dict:
    if isinstance(data, dict):
        return data
    return json.loads(data)


@mcp.tool()
def find_candidates(group: str, page: int = 1) -> dict:
    """Candidate (your item, recall) pairs for one source group: consumer, food, health or vehicles.
    Pairs reference `items` and `recalls` by id. If `next_page` is not null, call again with that page
    and judge every pair on every page before saving."""
    return stages.find_candidates(_run(), group, page)


@mcp.tool()
def get_matches() -> dict:
    """All non-'no_match' verdicts from the match judges, with each recall's code severity floor,
    plus the 'worth knowing' candidates for the household's watched categories."""
    return stages.get_matches(_run())


@mcp.tool()
def get_risk() -> dict:
    """The saved risk entries with full recall details (contacts, affected products, text) for writing the report."""
    return stages.get_risk(_run())


@mcp.tool()
def save_stage(stage: str, data: str) -> dict:
    """Validate and save a stage. stage is 'matches_<group>', 'risk' or 'report'; data is a JSON object string.
    Returns {"ok": true} or {"ok": false, "errors": [...]} — fix every error and save again."""
    try:
        payload = _parse(data)
    except json.JSONDecodeError as exc:
        return {"ok": False, "errors": [f"data is not valid JSON: {exc}"]}
    return stages.save_stage(_run(), stage, payload)


@mcp.tool()
def validate_stage(stage: str) -> dict:
    """Director only: check that a stage ('matches', 'risk' or 'report') has been saved and passed validation."""
    return stages.validate_stage(_run(), stage)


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


@mcp.tool()
def receipts_status() -> dict:
    """Receipt reader only: which staged receipt images still need to be saved."""
    return receipts.pending_status(config.run_dir_from_env())


if __name__ == "__main__":
    mcp.run()
