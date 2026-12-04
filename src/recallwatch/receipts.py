"""Receipt screenshots → a separate, gitignored list of items to check, by purchase date.

Code side of the receipt-reader agent: find new purchase folders (scan), stage their images for it
(stage), validate and store what it saves (save, via the save_receipt MCP tool), and turn stored rows into
unexpired watchlist items (active_items). Also backs `recallwatch list` / `promote`.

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
from typing import Any

from . import config, state
from .schemas import Item, ReceiptStage
from .watchlist import _item_id, append_item

# WHAT: Image types accepted, the two data files (purchase index, extracted items), the health
#       categories (2-year expiry), and the "YYYY-MM-DD..." folder-name pattern.
# WHY:  The index records which purchases were read; the items file is what gets checked against recalls.
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}
INDEX = config.DATA_DIR / "receipts_index.json"
ITEMS = config.DATA_DIR / "receipt_items.json"
HEALTH = {"medicine", "natural_health", "medical_device"}
DATE_DIR = re.compile(r"^(\d{4}-\d{2}-\d{2})")


# WHAT: The receipts folder: RECALLWATCH_RECEIPTS_DIR, else pipeline.toml [receipts].folder, else ./receipts.
# WHY:  Lets users point at an existing folder (e.g. ~/Documents/Instacart); the env var is for tests.
# WHO CALLS: purchases, undated_folders, show.
def folder() -> Path:
    value = os.environ.get("RECALLWATCH_RECEIPTS_DIR") or config.settings().get("receipts", {}).get(
        "folder", "receipts"
    )
    p = Path(value).expanduser()
    return p if p.is_absolute() else config.ROOT / p


# WHAT: Parse a JSON file, or return `default` if it doesn't exist yet.
# WHY:  The index and items files don't exist before the first receipt is read.
# WHO CALLS: scan, save, pending_status, active_items, by_date.
def _read_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


# WHAT: SHA-1 of a file's bytes.
# WHY:  A purchase's identity is the content of its images, so renaming files doesn't trigger a re-read
#       but adding or changing a screenshot does.
#       SHA-1 is fine here: it's a change detector, not a security boundary.
# WHO CALLS: purchases, for every image (with the HASHES cache).
def _file_hash(path: Path, cache: dict | None = None) -> str:
    if cache is None:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    st = path.stat()
    key, stamp = str(path.resolve()), [st.st_size, st.st_mtime_ns]
    hit = cache.get(key)
    if hit and hit[:2] == stamp:
        return hit[2]
    digest = hashlib.sha1(path.read_bytes()).hexdigest()
    cache[key] = [*stamp, digest]
    return digest


# WHAT: data/cache/receipt_hashes.json = {absolute path: [size, mtime_ns, sha1]}.
# WHY:  Review I6: every image used to be read and hashed on every run and on `list`. A file whose size and
#       modification time haven't changed keeps its hash, so a growing receipts folder stays fast.
HASHES = config.CACHE_DIR / "receipt_hashes.json"


# WHAT: The image files directly in a folder, sorted by name.
# WHY:  A purchase is every screenshot in its folder; other files (notes) are ignored.
#       Not recursive: one folder level is one purchase, which keeps the layout predictable.
# WHO CALLS: purchases, undated_folders.
def _images(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXT)


# WHAT: The purchase date from a folder name ("2026-11-20 costco" -> "2026-11-20"), or None if invalid.
# WHY:  The folder date is the most reliable purchase date (the user chose it), and it sets the expiry.
#       An invalid date ("2026-13-01") returns None rather than raising, so the folder still gets read.
# WHO CALLS: purchases, undated_folders.
def _folder_date(name: str) -> str | None:
    m = DATE_DIR.match(name)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1)).isoformat()
    except ValueError:
        return None


# WHAT: Every purchase in the receipts folder (each subfolder with images, or each loose image), with a
#       receipt_id hashed from the contents of all its images.
# WHY:  One purchase = all its screenshots, read together, so overlapping screenshots aren't listed twice.
# WHO CALLS: scan (each run and `list`), and indirectly show.
def purchases() -> list[dict]:
    """Every purchase in the receipts folder: {key, folder_date, files, receipt_id}."""
    root = folder()
    if not root.exists():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            files = _images(entry)
            if files:
                out.append({"key": entry.name, "folder_date": _folder_date(entry.name), "files": files})
        elif entry.is_file() and entry.suffix.lower() in IMAGE_EXT:
            out.append({"key": entry.name, "folder_date": None, "files": [entry]})
    cache = _read_json(HASHES, {})
    for p in out:
        digest = hashlib.sha1("".join(sorted(_file_hash(f, cache) for f in p["files"])).encode()).hexdigest()
        p["receipt_id"] = digest[:12]
    live = {str(f.resolve()) for p in out for f in p["files"]}
    cache = {k: v for k, v in cache.items() if k in live}  # forget deleted screenshots
    if out:
        state.write_atomic(HASHES, json.dumps(cache))
    return out


# WHAT: Purchases not yet successfully read (new, changed, or failed last time).
# WHY:  Each purchase costs Claude usage only once; failures are retried automatically on the next run.
#       Only status "done" counts, so a purchase whose save never arrived is simply picked up again.
# WHO CALLS: main.cmd_run (step 1, unless --no-receipts), show ("not read yet" warning).
def scan() -> list[dict]:
    """Purchases that are new or changed since they were last read successfully."""
    index = _read_json(INDEX, {})
    return [p for p in purchases() if index.get(p["receipt_id"], {}).get("status") != "done"]


# WHAT: Subfolders with images but no YYYY-MM-DD date in the name.
# WHY:  Shown as a warning in `recallwatch list`, since their date has to be read from the image.
# WHO CALLS: show.
def undated_folders() -> list[str]:
    root = folder()
    if not root.exists():
        return []
    return [d.name for d in root.iterdir() if d.is_dir() and _folder_date(d.name) is None and _images(d)]


# WHAT: Copy each pending purchase's images into runs/<run>/receipts/<receipt_id>/NN.ext (HEIC converted
#       to JPEG with macOS `sips`) and write receipts_pending.json.
# WHY:  The receipt-reader's Read permission is scoped to this staging folder only, so it can't read
#       anything else on disk. HEIC conversion is needed because the Read tool can't open HEIC. A failed
#       conversion is logged (the purchase stays unread and is retried next run); main deletes the staged
#       copies once the reader has finished. Files are renamed NN.ext, so the agent sees neutral names
#       rather than the user's own file names.
# WHO CALLS: main.cmd_run (step 1), for the purchases scan returned, before run.read_receipts.
def stage(run_dir: Path, new: list[dict], log=print) -> list[dict]:
    """Copy (and convert HEIC → JPEG) into runs/<run>/receipts/<receipt_id>/ so the agent can only read there."""
    staged = []
    for p in new:
        dest = run_dir / "receipts" / p["receipt_id"]
        dest.mkdir(parents=True, exist_ok=True)
        paths = []
        failed = False
        for n, src in enumerate(p["files"], 1):
            ext = src.suffix.lower()
            if ext in (".heic", ".heif"):
                target = dest / f"{n:02d}.jpg"
                res = subprocess.run(
                    ["sips", "-s", "format", "jpeg", str(src), "--out", str(target)], capture_output=True, text=True
                )
                if res.returncode != 0:
                    # Review M2: staging the rest would mark the whole purchase "done" once saved (its
                    # receipt_id covers this file too), so this image would never be read. Skip the purchase.
                    log(f"  couldn't convert {src.name} in '{p['key']}' to JPEG: {res.stderr.strip()[:200]}")
                    failed = True
                    break
            else:
                target = dest / f"{n:02d}{'.jpg' if ext == '.jpeg' else ext}"
                shutil.copyfile(src, target)
            paths.append(str(target.resolve()))
        if failed or not paths:
            shutil.rmtree(dest, ignore_errors=True)
            log(
                f"  '{p['key']}' wasn't read this time (an image couldn't be prepared); it will be tried again next run"
            )
            continue
        # Last-resort purchase date (the earliest file modification time) when the folder has no date
        # and none is visible on the receipt.
        file_date = min(datetime.fromtimestamp(f.stat().st_mtime).date() for f in p["files"]).isoformat()
        staged.append(
            {
                "receipt_id": p["receipt_id"],
                "key": p["key"],
                "folder_date": p["folder_date"],
                "file_date": file_date,
                "paths": paths,
            }
        )
    (run_dir / "receipts_pending.json").write_text(json.dumps(staged, indent=1))
    return staged


# WHAT: Backend of the save_receipt MCP tool. Validates the agent's data (privacy schema), picks the
#       purchase date (folder > receipt > file date), replaces this purchase's earlier items, and marks the
#       purchase done in the index.
# WHY:  Replacing by folder key means re-reading a folder after adding a screenshot doesn't duplicate items,
#       and the "done" status stops it from being read (and billed) again.
#       Both data files are written atomically, items before the index, so a crash leaves it "not done".
# WHO CALLS: mcp_server.save_receipt (the receipt-reader's tool); raises ValidationError, which the
#       tool turns into field errors for the agent.
def save(run_dir: Path, receipt_id: str, data: dict) -> dict:
    pending = {r["receipt_id"]: r for r in _read_json(run_dir / "receipts_pending.json", [])}
    if receipt_id not in pending:
        return {"ok": False, "errors": [f"unknown receipt_id; pending: {sorted(pending)}"]}
    stage_ = ReceiptStage.model_validate(data)
    if stage_.is_receipt and not stage_.items:
        return {"ok": False, "errors": ["is_receipt is true but no items were given"]}
    info = pending[receipt_id]
    # The folder name is the purchase date; otherwise the date on the receipt; otherwise the file date.
    purchased = (
        info["folder_date"] or (stage_.purchase_date.isoformat() if stage_.purchase_date else None) or info["file_date"]
    )
    items = [i for i in _read_json(ITEMS, []) if i.get("key") != info["key"] and i.get("receipt_id") != receipt_id]
    for it in stage_.items:
        items.append(
            {
                **it.model_dump(),
                "purchased": purchased,
                "key": info["key"],
                "receipt_id": receipt_id,
                "store": stage_.store,
            }
        )
    state.write_atomic(ITEMS, json.dumps(items, indent=1, ensure_ascii=False))
    index = _read_json(INDEX, {})
    index = {rid: v for rid, v in index.items() if v.get("key") != info["key"]}  # older versions of this folder
    index[receipt_id] = {
        "key": info["key"],
        "status": "done",
        "is_receipt": stage_.is_receipt,
        "images": len(info["paths"]),
        "items": len(stage_.items),
        "purchased": purchased,
        "processed": date.today().isoformat(),
    }
    state.write_atomic(INDEX, json.dumps(index, indent=1))
    return {"ok": True, "receipt_id": receipt_id, "items_saved": len(stage_.items), "purchase_date": purchased}


# WHAT: Which staged purchases are saved and which are missing.
# WHY:  Used by the receipts_status tool (the agent's self-check) and by main to report retries.
#       "Saved" means "done" in the persistent index, so it reflects what was really stored.
# WHO CALLS: mcp_server.receipts_status (receipt-reader) and main.cmd_run (after the reader finishes).
def pending_status(run_dir: Path) -> dict:
    pending = _read_json(run_dir / "receipts_pending.json", [])
    index = _read_json(INDEX, {})
    done = [p["receipt_id"] for p in pending if index.get(p["receipt_id"], {}).get("status") == "done"]
    return {
        "pending": [{"receipt_id": p["receipt_id"], "folder": p["key"], "images": p["paths"]} for p in pending],
        "saved": done,
        "missing": [p["receipt_id"] for p in pending if p["receipt_id"] not in done],
    }


# WHAT: How many days after purchase an item is checked: food 183, health 730, everything else forever.
# WHY:  Food is eaten within months, while medicines and durable goods stay in the house; expiring old
#       items keeps the candidate list (and the usage) small.
#       The day counts are tunable in pipeline.toml [receipts].
# WHO CALLS: _expired, _check_until.
# REVIEW(M8): consumables (household, cosmetic, other) never expire, so the item list grows forever.
def keep_days(category: str) -> int | None:
    cfg = config.settings().get("receipts", {})
    if category == "food":
        return cfg.get("keep_days_food", 183)
    if category in HEALTH:
        return cfg.get("keep_days_health", 730)
    return None  # household, baby products, appliances…: indefinitely


# WHAT: The stored purchase date, or None if the stored value isn't a valid date.
# WHY:  One bad row (from older data, or a file edited by hand) must not crash every run.
# WHO CALLS: _expired, _check_until.
def _purchased(raw: dict) -> date | None:
    try:
        return date.fromisoformat(raw.get("purchased") or "")
    except ValueError:
        return None


# WHAT: Has the item passed its keep period? An item with an unreadable date is kept (never expired).
# WHY:  When unsure, keep checking: a false "still checked" costs little, a dropped item could miss a recall.
# WHO CALLS: active_items (drop expired rows), by_date (show the status).
def _expired(raw: dict, today: date) -> bool:
    days, bought = keep_days(raw["category"]), _purchased(raw)
    return days is not None and bought is not None and bought < today - timedelta(days=days)


# WHAT: Text for "checked until": a date, "always", or "always (purchase date unreadable)".
# WHY:  `recallwatch list` tells the user how long each receipt item keeps being checked.
# WHO CALLS: by_date.
def _check_until(raw: dict) -> str:
    days, bought = keep_days(raw["category"]), _purchased(raw)
    if days is None:
        return "always"
    return (bought + timedelta(days=days)).isoformat() if bought else "always (purchase date unreadable)"


# WHAT: A stored receipt row as a watchlist Item (source="receipt").
# WHY:  Receipt items go through exactly the same matcher and agents as watchlist items.
#       Store and receipt ids are left out: they don't help matching and stay in receipt_items.json only.
# WHO CALLS: active_items (items to check), by_date (to compute the same item_id `promote` uses).
def _to_item(raw: dict) -> Item:
    return Item(
        category=raw["category"],
        brand=raw["brand"],
        product=raw["product"],
        size=raw.get("size", ""),
        source="receipt",
        purchased=raw["purchased"],
    )


# WHAT: Unexpired receipt items, one per (category, brand, product), keeping the latest purchase; plus
#       the number of expired rows.
# WHY:  Merged into each run's watchlist. Dedup means a weekly milk purchase is one item, not 26, and the
#       latest date keeps it from expiring.
# WHO CALLS: main.cmd_run (step 2, merged via watchlist.merge_receipt_items), promote.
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


# WHAT: Every purchase (newest first) with its items, ids, and checked-until / expired status.
# WHY:  Data for `recallwatch list`, and the ids that `promote` accepts.
# WHO CALLS: show.
def by_date(today: date | None = None) -> list[dict]:
    """Every purchase, newest first: {date, store, folder, items: [{item_id, label, category, until, expired}]}."""
    today = today or date.today()
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for raw in _read_json(ITEMS, []):
        groups[(raw["purchased"], raw.get("key", ""))].append(raw)
    out = []
    for (day, key), rows in sorted(groups.items(), reverse=True):
        stores = sorted({str(r["store"]) for r in rows if r.get("store")})
        items = []
        for r in sorted(rows, key=lambda r: (r["category"], r["brand"], r["product"])):
            it = _to_item(r)
            items.append(
                {
                    "item_id": _item_id(it),
                    "category": r["category"],
                    "label": " ".join(x for x in (r["brand"], r["product"], r.get("size", "")) if x),
                    "until": _check_until(r),
                    "expired": _expired(r, today),
                }
            )
        out.append({"date": day, "store": ", ".join(stores), "folder": key, "items": items})
    return out


# WHAT: The receipts part of `recallwatch list`: the folder, warnings (undated folders, purchases not yet read)
#       and items grouped by purchase date.
# WHY:  Shows the user exactly what was taken from their receipts and how long each item is checked.
#       Plain code, no agent, so checking your receipts never uses Claude.
# WHO CALLS: main.main for `recallwatch list`.
def show(today: date | None = None) -> str:
    groups = by_date(today)
    lines = [f"Receipt folder: {folder()}  (one folder per purchase date, e.g. receipts/2026-11-20/)"]
    if bad := undated_folders():
        lines.append(f"⚠️  Folders without a YYYY-MM-DD date in the name (date taken from the receipt instead): {bad}")
    waiting = scan()
    if waiting:
        lines.append(
            f"🕓 {len(waiting)} purchase folder(s) not read yet: {[p['key'] for p in waiting]} (read on the next run)"
        )
    if not groups:
        lines.append("No receipt items yet.")
    active = 0
    for g in groups:
        lines.append(f"\n{g['date']}  {g['store'] or ''}  [{g['folder']}]".rstrip())
        for i in g["items"]:
            status = "expired" if i["expired"] else f"checked until {i['until']}"
            active += not i["expired"]
            lines.append(f"  {i['item_id']}  [{i['category']}] {i['label']}  · {status}")
    lines.append(f"\n{len(groups)} purchase(s) · {active} active item(s)")
    return "\n".join(lines)


# WHAT: `recallwatch promote <item_id>`: copy an active receipt item into watchlist.yaml (never expires).
# WHY:  For things you'll keep (a car seat bought on Instacart) that shouldn't drop off when receipt items
#       expire. watchlist.append_item keeps the file's comments and won't add a duplicate. Only the purchase
#       year is carried over (as `bought`), since the watchlist has no purchase-date field.
# WHO CALLS: main.main for `recallwatch promote ITEM_ID`.
def promote(item_id: str) -> str:
    items, _ = active_items()
    match = [i for i in items if _item_id(i) == item_id]
    if not match:
        return f"No active receipt item {item_id}. See `recallwatch list`."
    it = match[0]
    entry: dict[str, str | int] = {"category": it.category, "brand": it.brand, "product": it.product}
    if it.purchased:
        entry["bought"] = int(it.purchased[:4])
    return append_item({k: v for k, v in entry.items() if v}) + " (kept forever)."
