"""Run state: last successful run date and what has already been judged/reported."""

from __future__ import annotations

import json
from datetime import date

from . import config

STATE = config.DATA_DIR / "state.json"
SEEN = config.DATA_DIR / "seen.json"


def last_success() -> date | None:
    if STATE.exists():
        value = json.loads(STATE.read_text()).get("last_success")
        return date.fromisoformat(value) if value else None
    return None


def known_items() -> set[str]:
    if STATE.exists():
        return set(json.loads(STATE.read_text()).get("items", []))
    return set()


def record_success(day: date, item_ids: list[str]) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    items = sorted(known_items() | set(item_ids))
    STATE.write_text(json.dumps({"last_success": day.isoformat(), "items": items}))


def load_seen() -> dict:
    if SEEN.exists():
        return json.loads(SEEN.read_text())
    return {"pairs": {}, "worth": {}}


def save_seen(seen: dict) -> None:
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, indent=1))


def pair_key(item_id: str, recall_id: str) -> str:
    return f"{item_id}|{recall_id}"
