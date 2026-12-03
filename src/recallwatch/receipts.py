"""Receipt screenshots → a separate, gitignored list of items to check.

- Drop images (PNG/JPG/WEBP/HEIC) into the receipts folder (default: ./receipts).
- Each new image (by content hash) is read once by the receipt-reader agent.
- Only products + purchase date are stored (data/receipt_items.json); the schema has
  no fields for names, addresses, payment details or order numbers.
- Items expire by category (food 6 months, health 2 years, everything else never).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from . import config
from .schemas import Item, ReceiptStage

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}
INDEX = config.DATA_DIR / "receipts_index.json"
ITEMS = config.DATA_DIR / "receipt_items.json"
HEALTH = {"medicine", "natural_health", "medical_device"}


def folder() -> Path:
    value = config.settings().get("receipts", {}).get("folder", "receipts")
    p = Path(value).expanduser()
    return p if p.is_absolute() else config.ROOT / p


def _read_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:12]


def scan() -> list[tuple[str, Path]]:
    """New receipt images not processed successfully before: [(receipt_id, path)]."""
    d = folder()
    if not d.exists():
        return []
    index = _read_json(INDEX, {})
    out, seen = [], set()
    for p in sorted(d.iterdir()):
        if p.suffix.lower() not in IMAGE_EXT or not p.is_file():
            continue
        rid = _hash(p)
        if rid in seen or index.get(rid, {}).get("status") == "done":
            continue
        seen.add(rid)
        out.append((rid, p))
    return out


def stage(run_dir: Path, new: list[tuple[str, Path]]) -> list[dict]:
    """Copy (and convert HEIC → JPEG) into runs/<run>/receipts/ so the agent can only read there."""
    dest = run_dir / "receipts"
    dest.mkdir(parents=True, exist_ok=True)
    staged = []
    for rid, src in new:
        ext = src.suffix.lower()
        if ext in (".heic", ".heif"):
            target = dest / f"{rid}.jpg"
            res = subprocess.run(["sips", "-s", "format", "jpeg", str(src), "--out", str(target)],
                                 capture_output=True, text=True)
            if res.returncode != 0:
                continue
        else:
            target = dest / f"{rid}{'.jpg' if ext == '.jpeg' else ext}"
            shutil.copyfile(src, target)
        fallback = datetime.fromtimestamp(src.stat().st_mtime).date().isoformat()
        staged.append({"receipt_id": rid, "file": src.name, "path": str(target.resolve()), "file_date": fallback})
    (run_dir / "receipts_pending.json").write_text(json.dumps(staged, indent=1))
    return staged


def save(run_dir: Path, receipt_id: str, data: dict) -> dict:
    pending = {r["receipt_id"]: r for r in _read_json(run_dir / "receipts_pending.json", [])}
    if receipt_id not in pending:
        return {"ok": False, "errors": [f"unknown receipt_id; pending: {sorted(pending)}"]}
    stage_ = ReceiptStage.model_validate(data)
    if stage_.is_receipt and not stage_.items:
        return {"ok": False, "errors": ["is_receipt is true but no items were given"]}
    info = pending[receipt_id]
    purchased = stage_.purchase_date or info["file_date"]
    items = _read_json(ITEMS, [])
    items = [i for i in items if i.get("receipt_id") != receipt_id]  # re-reads replace
    for it in stage_.items:
        items.append({**it.model_dump(), "purchased": purchased, "receipt_id": receipt_id,
                      "store": stage_.store})
    ITEMS.parent.mkdir(parents=True, exist_ok=True)
    ITEMS.write_text(json.dumps(items, indent=1, ensure_ascii=False))
    index = _read_json(INDEX, {})
    index[receipt_id] = {"file": info["file"], "status": "done", "is_receipt": stage_.is_receipt,
                         "items": len(stage_.items), "purchased": purchased,
                         "processed": date.today().isoformat()}
    INDEX.write_text(json.dumps(index, indent=1))
    return {"ok": True, "receipt_id": receipt_id, "items_saved": len(stage_.items), "purchase_date": purchased}


def pending_status(run_dir: Path) -> dict:
    pending = _read_json(run_dir / "receipts_pending.json", [])
    index = _read_json(INDEX, {})
    done = [p["receipt_id"] for p in pending if index.get(p["receipt_id"], {}).get("status") == "done"]
    return {"pending": [{"receipt_id": p["receipt_id"], "path": p["path"]} for p in pending],
            "saved": done, "missing": [p["receipt_id"] for p in pending if p["receipt_id"] not in done]}


def keep_days(category: str) -> int | None:
    cfg = config.settings().get("receipts", {})
    if category == "food":
        return cfg.get("keep_days_food", 183)
    if category in HEALTH:
        return cfg.get("keep_days_health", 730)
    return None  # household, baby products, appliances…: indefinitely


def active_items(today: date | None = None) -> tuple[list[Item], int]:
    """Receipt items still within their keep period, deduplicated (latest purchase wins)."""
    today = today or date.today()
    best: dict[tuple, dict] = {}
    expired = 0
    for raw in _read_json(ITEMS, []):
        days = keep_days(raw["category"])
        bought = date.fromisoformat(raw["purchased"])
        if days is not None and bought < today - timedelta(days=days):
            expired += 1
            continue
        key = (raw["category"], raw["brand"].strip().lower(), raw["product"].strip().lower())
        if key not in best or raw["purchased"] > best[key]["purchased"]:
            best[key] = raw
    items = [Item(category=r["category"], brand=r["brand"], product=r["product"], size=r.get("size", ""),
                  source="receipt", purchased=r["purchased"]) for r in best.values()]
    return items, expired


def show(today: date | None = None) -> str:
    items, expired = active_items(today)
    from .watchlist import _item_id
    lines = [f"Receipt folder: {folder()}"]
    for it in sorted(items, key=lambda i: (i.category, i.purchased or ""), reverse=False):
        days = keep_days(it.category)
        until = "always" if days is None else (date.fromisoformat(it.purchased) + timedelta(days=days)).isoformat()
        lines.append(f"  {_item_id(it)}  [{it.category}] {it.label()}  · checked until {until}")
    lines.append(f"{len(items)} active receipt items · {expired} expired")
    return "\n".join(lines)


def promote(item_id: str) -> str:
    from .watchlist import _item_id
    items, _ = active_items()
    match = [i for i in items if _item_id(i) == item_id]
    if not match:
        return f"No active receipt item {item_id}. See `recallwatch receipts`."
    it = match[0]
    path = config.WATCHLIST
    data = yaml.safe_load(path.read_text()) if path.exists() else {"household": {}, "watch_categories": [], "items": []}
    entry = {"category": it.category, "brand": it.brand, "product": it.product}
    if it.purchased:
        entry["bought"] = int(it.purchased[:4])
    data.setdefault("items", []).append(entry)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return f"Added {it.label()} to {path} (kept forever)."
