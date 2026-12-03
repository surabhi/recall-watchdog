"""Receipt screenshots → a separate, gitignored list of items to check, by purchase date.

Layout of the receipts folder (default ./receipts):

    receipts/
      2026-11-20/            ← one purchase: every screenshot from that order/day
        IMG_0412.PNG
        IMG_0413.PNG
      2026-11-27 costco/     ← anything after the date is just a label
        receipt.heic
      loose.png              ← still works; date read from the image (or file date)

- Each purchase folder is read once by the receipt-reader agent, all images together.
  Adding a screenshot to a folder later makes it re-read; its items are replaced.
- Only products + purchase date + store are stored (data/receipt_items.json); the schema has
  no fields for names, addresses, payment details or order numbers.
- Items expire by category (food 6 months, health 2 years, everything else never).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from . import config
from .schemas import Item, ReceiptStage

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}
INDEX = config.DATA_DIR / "receipts_index.json"
ITEMS = config.DATA_DIR / "receipt_items.json"
HEALTH = {"medicine", "natural_health", "medical_device"}
DATE_DIR = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def folder() -> Path:
    value = os.environ.get("RECALLWATCH_RECEIPTS_DIR") or config.settings().get("receipts", {}).get("folder", "receipts")
    p = Path(value).expanduser()
    return p if p.is_absolute() else config.ROOT / p


def _read_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _images(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXT)


def _folder_date(name: str) -> str | None:
    m = DATE_DIR.match(name)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1)).isoformat()
    except ValueError:
        return None


def purchases() -> list[dict]:
    """Every purchase in the receipts folder: {key, folder_date, files, receipt_id}."""
    root = folder()
    if not root.exists():
        return []
    out = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            files = _images(entry)
            if files:
                out.append({"key": entry.name, "folder_date": _folder_date(entry.name), "files": files})
        elif entry.is_file() and entry.suffix.lower() in IMAGE_EXT:
            out.append({"key": entry.name, "folder_date": None, "files": [entry]})
    for p in out:
        digest = hashlib.sha1("".join(sorted(_file_hash(f) for f in p["files"])).encode()).hexdigest()
        p["receipt_id"] = digest[:12]
    return out


def scan() -> list[dict]:
    """Purchases that are new or changed since they were last read successfully."""
    index = _read_json(INDEX, {})
    return [p for p in purchases() if index.get(p["receipt_id"], {}).get("status") != "done"]


def undated_folders() -> list[str]:
    root = folder()
    if not root.exists():
        return []
    return [d.name for d in root.iterdir() if d.is_dir() and _folder_date(d.name) is None and _images(d)]


def stage(run_dir: Path, new: list[dict]) -> list[dict]:
    """Copy (and convert HEIC → JPEG) into runs/<run>/receipts/<receipt_id>/ so the agent can only read there."""
    staged = []
    for p in new:
        dest = run_dir / "receipts" / p["receipt_id"]
        dest.mkdir(parents=True, exist_ok=True)
        paths = []
        for n, src in enumerate(p["files"], 1):
            ext = src.suffix.lower()
            if ext in (".heic", ".heif"):
                target = dest / f"{n:02d}.jpg"
                res = subprocess.run(["sips", "-s", "format", "jpeg", str(src), "--out", str(target)],
                                     capture_output=True, text=True)
                if res.returncode != 0:
                    continue
            else:
                target = dest / f"{n:02d}{'.jpg' if ext == '.jpeg' else ext}"
                shutil.copyfile(src, target)
            paths.append(str(target.resolve()))
        if not paths:
            continue
        file_date = min(datetime.fromtimestamp(f.stat().st_mtime).date() for f in p["files"]).isoformat()
        staged.append({"receipt_id": p["receipt_id"], "key": p["key"], "folder_date": p["folder_date"],
                       "file_date": file_date, "paths": paths})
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
    # The folder name is the purchase date; otherwise the date on the receipt; otherwise the file date.
    purchased = info["folder_date"] or stage_.purchase_date or info["file_date"]
    items = [i for i in _read_json(ITEMS, []) if i.get("key") != info["key"] and i.get("receipt_id") != receipt_id]
    for it in stage_.items:
        items.append({**it.model_dump(), "purchased": purchased, "key": info["key"],
                      "receipt_id": receipt_id, "store": stage_.store})
    ITEMS.parent.mkdir(parents=True, exist_ok=True)
    ITEMS.write_text(json.dumps(items, indent=1, ensure_ascii=False))
    index = _read_json(INDEX, {})
    index = {rid: v for rid, v in index.items() if v.get("key") != info["key"]}  # older versions of this folder
    index[receipt_id] = {"key": info["key"], "status": "done", "is_receipt": stage_.is_receipt,
                         "images": len(info["paths"]), "items": len(stage_.items), "purchased": purchased,
                         "processed": date.today().isoformat()}
    INDEX.write_text(json.dumps(index, indent=1))
    return {"ok": True, "receipt_id": receipt_id, "items_saved": len(stage_.items), "purchase_date": purchased}


def pending_status(run_dir: Path) -> dict:
    pending = _read_json(run_dir / "receipts_pending.json", [])
    index = _read_json(INDEX, {})
    done = [p["receipt_id"] for p in pending if index.get(p["receipt_id"], {}).get("status") == "done"]
    return {"pending": [{"receipt_id": p["receipt_id"], "folder": p["key"], "images": p["paths"]} for p in pending],
            "saved": done, "missing": [p["receipt_id"] for p in pending if p["receipt_id"] not in done]}


def keep_days(category: str) -> int | None:
    cfg = config.settings().get("receipts", {})
    if category == "food":
        return cfg.get("keep_days_food", 183)
    if category in HEALTH:
        return cfg.get("keep_days_health", 730)
    return None  # household, baby products, appliances…: indefinitely


def _expired(raw: dict, today: date) -> bool:
    days = keep_days(raw["category"])
    return days is not None and date.fromisoformat(raw["purchased"]) < today - timedelta(days=days)


def _check_until(raw: dict) -> str:
    days = keep_days(raw["category"])
    return "always" if days is None else (date.fromisoformat(raw["purchased"]) + timedelta(days=days)).isoformat()


def _to_item(raw: dict) -> Item:
    return Item(category=raw["category"], brand=raw["brand"], product=raw["product"], size=raw.get("size", ""),
                source="receipt", purchased=raw["purchased"])


def active_items(today: date | None = None) -> tuple[list[Item], int]:
    """Receipt items still within their keep period. A product bought on several dates is checked
    once, using its latest purchase date."""
    today = today or date.today()
    best: dict[tuple, dict] = {}
    expired = 0
    for raw in _read_json(ITEMS, []):
        if _expired(raw, today):
            expired += 1
            continue
        key = (raw["category"], raw["brand"].strip().lower(), raw["product"].strip().lower())
        if key not in best or raw["purchased"] > best[key]["purchased"]:
            best[key] = raw
    return [_to_item(r) for r in best.values()], expired


def by_date(today: date | None = None) -> list[dict]:
    """Every purchase, newest first: {date, store, folder, items: [{item_id, label, category, until, expired}]}."""
    from .watchlist import _item_id
    today = today or date.today()
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for raw in _read_json(ITEMS, []):
        groups[(raw["purchased"], raw.get("key", ""))].append(raw)
    out = []
    for (day, key), rows in sorted(groups.items(), reverse=True):
        stores = sorted({r.get("store") for r in rows if r.get("store")})
        items = []
        for r in sorted(rows, key=lambda r: (r["category"], r["brand"], r["product"])):
            it = _to_item(r)
            items.append({"item_id": _item_id(it), "category": r["category"],
                          "label": " ".join(x for x in (r["brand"], r["product"], r.get("size", "")) if x),
                          "until": _check_until(r), "expired": _expired(r, today)})
        out.append({"date": day, "store": ", ".join(stores), "folder": key, "items": items})
    return out


def show(today: date | None = None) -> str:
    groups = by_date(today)
    lines = [f"Receipt folder: {folder()}  (one folder per purchase date, e.g. receipts/2026-11-20/)"]
    if bad := undated_folders():
        lines.append(f"⚠️  Folders without a YYYY-MM-DD date in the name (date taken from the receipt instead): {bad}")
    waiting = scan()
    if waiting:
        lines.append(f"🕓 {len(waiting)} purchase folder(s) not read yet: {[p['key'] for p in waiting]} (read on the next run)")
    if not groups:
        lines.append("No receipt items yet.")
    active = 0
    for g in groups:
        lines.append(f"\n{g['date']}  {g['store'] or ''}  [{g['folder']}]".rstrip())
        for i in g["items"]:
            state = "expired" if i["expired"] else f"checked until {i['until']}"
            active += not i["expired"]
            lines.append(f"  {i['item_id']}  [{i['category']}] {i['label']}  · {state}")
    lines.append(f"\n{len(groups)} purchase(s) · {active} active item(s)")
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
