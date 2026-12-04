"""Load, validate, list and add watchlist items (plain code, no agents, so managing items never uses Claude).

config/watchlist.yaml (gitignored; falls back to the committed example) holds the household, the watched
categories and the items. This module gives each item a stable id, merges unexpired receipt items in for a
run, and backs `recallwatch list` / `add` / `promote`. Edits keep the user's YAML comments and layout.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml
from pydantic import ValidationError

from . import config, state
from .schemas import Item, Watchlist


# WHAT: Stable item id from the item's identifying fields (category, brand, product, model, make, year).
# WHY:  The watchlist YAML has no ids. Hashing the fields gives the same id across runs (needed for
#       seen.json and new-item detection), and the same product from a receipt and the watchlist
#       collapses into one item. Editing an item's fields makes it a "new" item (full 90-day check).
# WHO CALLS: load, merge_receipt_items, append_item (duplicate check), receipts.by_date and
#       receipts.promote (the ids shown by `recallwatch receipts`).
# REVIEW(L9): upc/lot aren't in the id, so adding a UPC doesn't re-check recalls already seen.
def _item_id(item: Item) -> str:
    key = "|".join(
        s.strip().lower()
        for s in (item.category, item.brand, item.product, item.model, item.make, str(item.year or ""))
    )
    return "item-" + hashlib.sha1(key.encode()).hexdigest()[:8]


# WHAT: Add receipt items to the watchlist, skipping any whose id is already on it.
# WHY:  Receipt items are checked alongside the watchlist, without duplicate pairs for the same product.
#       Returns a copy; the YAML file is never changed by receipts (only `promote` writes to it).
# WHO CALLS: main.cmd_run (step 2), with receipts.active_items.
def merge_receipt_items(wl: Watchlist, items: list[Item]) -> Watchlist:
    """Add receipt items that aren't already on the watchlist (same item id)."""
    have = {i.item_id for i in wl.items}
    extra = []
    for it in items:
        it.item_id = _item_id(it)
        if it.item_id not in have:
            have.add(it.item_id)
            extra.append(it)
    return wl.model_copy(update={"items": wl.items + extra})


# WHAT: Use config/watchlist.yaml if it exists, otherwise the committed example (and say which).
# WHY:  A fresh clone runs end-to-end, and the report shows a banner when it used the example.
# WHO CALLS: main.cmd_run, main.main (`list`), load (default path).
def watchlist_path() -> tuple[Path, bool]:
    """Return (path, is_example)."""
    if config.WATCHLIST.exists():
        return config.WATCHLIST, False
    return config.WATCHLIST_EXAMPLE, True


# WHAT: Parse and validate the watchlist YAML, assign item ids, and enforce minimum fields per item.
# WHY:  The matcher needs make+model+year for vehicles and a brand or product for everything else;
#       an item without them could never match, so it's rejected up front instead of silently ignored.
#       Raises (YAMLError, ValidationError, ValueError); load_or_exit turns those into a readable message.
# WHO CALLS: load_or_exit.
def load(path: Path | None = None) -> Watchlist:
    path = path or watchlist_path()[0]
    data = yaml.safe_load(path.read_text()) or {}
    wl = Watchlist.model_validate(data)
    # REVIEW(L10): duplicate items (same id) aren't rejected.
    for item in wl.items:
        item.item_id = _item_id(item)
        if item.category == "vehicle" and not (item.make and item.model and item.year):
            raise ValueError(f"vehicle items need make, model and year: {item.label()!r}")
        if item.category != "vehicle" and not (item.brand or item.product):
            raise ValueError(f"items need a brand or product: {item!r}")
    return wl


# WHAT: Text listing for `recallwatch list`.
# WHY:  Lets the user check what's being watched without opening YAML (no agents involved).
# WHO CALLS: main.main for `recallwatch list`.
def show(wl: Watchlist, is_example: bool) -> str:
    lines = []
    if is_example:
        lines.append("(Using config/watchlist.example.yaml — create config/watchlist.yaml with your own items.)")
    hh = wl.household
    lines.append(f"Province: {hh.province or '—'} · kids under 3: {'yes' if hh.kids_under_3 else 'no'}")
    lines.append(f"Watched categories: {', '.join(wl.watch_categories) or '—'}")
    for item in wl.items:
        lines.append(f"  [{item.category}] {item.label()}")
    lines.append(f"{len(wl.items)} watchlist items")
    return "\n".join(lines)


# WHAT: The allowed item categories, read from the schema's Literal type.
# WHY:  One source of truth for `recallwatch add`'s prompt and validation.
CATEGORIES = list(Item.model_fields["category"].annotation.__args__)  # type: ignore[union-attr]


# WHAT: Append one item to watchlist.yaml by inserting YAML text at the end of the `items:` list (creating
#       the file if needed), keeping the item list's indentation. Returns a message; an item already on the
#       watchlist (same item id) isn't added twice. The result is re-parsed and checked before it's saved.
# WHY:  Used by `add` and `promote`. Inserting text instead of re-dumping the whole file keeps the user's
#       comments and layout, and the check means a file in an unexpected shape is never damaged.
# WHO CALLS: add_interactive (`recallwatch add`) and receipts.promote (`recallwatch promote`).
# REVIEW(U5): ruamel.yaml's round-trip mode would replace the hand-rolled text insertion below.
def append_item(item: dict, path: Path | None = None) -> str:
    path = path or config.WATCHLIST
    if not path.exists():
        path.write_text(NEW_WATCHLIST)
    text = path.read_text()
    before = Watchlist.model_validate(yaml.safe_load(text) or {})
    new_id = _item_id(Item.model_validate(item))
    if any(_item_id(i) == new_id for i in before.items):
        return f"Already on the watchlist: {Item.model_validate(item).label()}"

    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = next((n for n, line in enumerate(lines) if re.match(r"^items:\s*(\[\s*\])?\s*(#.*)?$", line)), None)
    indent, at = "  ", len(lines)
    if start is None:
        lines.append("items:\n")
    else:
        if "[" in lines[start]:
            lines[start] = "items:\n"              # `items: []` -> block list
        at = start + 1
        for n in range(start + 1, len(lines)):
            line = lines[n]
            if line.strip() and not line[0].isspace() and not line.startswith(("-", "#")):
                break                              # the next top-level key ends the list
            if line.strip() and not line.lstrip().startswith("#"):
                at = n + 1                         # insert after the last item line, before trailing comments
        first = next((lines[n] for n in range(start + 1, at) if lines[n].lstrip().startswith("- ")), None)
        if first is not None:
            indent = first[: len(first) - len(first.lstrip())]
    block = yaml.safe_dump([item], sort_keys=False, allow_unicode=True)
    lines[at:at] = [indent + line + "\n" for line in block.splitlines()]
    new_text = "".join(lines)

    after = Watchlist.model_validate(yaml.safe_load(new_text) or {})
    if [i.model_dump() for i in after.items] != [i.model_dump() for i in before.items] + [Item.model_validate(item).model_dump()] \
            or after.household != before.household or after.watch_categories != before.watch_categories:
        raise SystemExit(f"Couldn't safely add the item to {path}; please add it by hand:\n{block}")
    state.write_atomic(path, new_text)
    return f"Added {Item.model_validate(item).label()} to {path}"


# WHAT: The starting watchlist file for `add` / `promote` when none exists.
# WHY:  Gives a new user a valid file with the household fields to fill in.
NEW_WATCHLIST = (
    "# Your household's items (gitignored). See config/watchlist.example.yaml for all fields.\n"
    "household:\n  province: \"\"        # 2-letter code in quotes, e.g. \"ON\"\n  kids_under_3: false\n"
    "watch_categories: []   # free text, e.g. [car seats, toys, e-bikes]\nitems: []\n"
)


# WHAT: Ask until the answer passes `check` (which returns the value or raises ValueError with a hint).
# WHY:  A typo in `recallwatch add` re-asks the question instead of crashing with a traceback.
# WHO CALLS: add_interactive, with _category, _required or _year(...) as the check.
def _ask(prompt: str, check):
    while True:
        try:
            return check(input(prompt).strip())
        except ValueError as exc:
            print(f"  {exc}")


# WHAT: Validate a category answer against CATEGORIES (the schema's list); return it or raise with the list.
# WHY:  Used with _ask so a bad answer re-asks instead of writing an invalid item.
# WHO CALLS: add_interactive, through _ask.
def _category(v: str) -> str:
    if v not in CATEGORIES:
        raise ValueError(f"choose one of: {', '.join(CATEGORIES)}")
    return v


# WHAT: Build a year validator (1950-2100); with optional=True an empty answer gives None.
# WHY:  The same check serves a vehicle's required year and an item's optional "year bought".
# WHO CALLS: add_interactive, through _ask.
def _year(optional: bool):
    # WHAT: The validator _year returns (closes over `optional`).
    # WHY:  _ask takes a one-argument check, so the option is baked in here.
    # WHO CALLS: _ask, with each answer typed in `recallwatch add`.
    def check(v: str):
        if not v and optional:
            return None
        if not (v.isdigit() and 1950 <= int(v) <= 2100):
            raise ValueError("enter a 4-digit year, e.g. 2021" + (" (or leave it empty)" if optional else ""))
        return int(v)
    return check


# WHAT: Reject an empty answer.
# WHY:  Vehicles need make and model, and an item with no brand needs a product, or it can never match.
# WHO CALLS: add_interactive, through _ask.
def _required(v: str) -> str:
    if not v:
        raise ValueError("this one is required")
    return v


# WHAT: `recallwatch add`: ask a few questions (re-asking on invalid answers) and append one item.
# WHY:  An easy way to build the watchlist without editing YAML; append_item keeps the file's comments.
#       Asks only the fields that matter for the category (vehicles: make/model/year).
# WHO CALLS: main.main for `recallwatch add`.
def add_interactive() -> None:
    print("Categories:", ", ".join(CATEGORIES))
    cat = _ask("Category: ", _category)
    item: dict = {"category": cat}
    if cat == "vehicle":
        item["make"] = _ask("Make (e.g. Honda): ", _required)
        item["model"] = _ask("Model (e.g. CR-V): ", _required)
        item["year"] = _ask("Year: ", _year(optional=False))
    else:
        item["brand"] = input("Brand: ").strip()
        item["product"] = _ask("Product: ", _required) if not item["brand"] else input("Product: ").strip()
        for key, prompt in (("model", "Model number (optional): "), ("upc", "UPC (optional): "),
                            ("lot", "Lot code (optional): ")):
            value = input(prompt).strip()
            if value:
                item[key] = value
        bought = _ask("Year bought (optional): ", _year(optional=True))
        if bought:
            item["bought"] = bought
    item = {k: v for k, v in item.items() if v not in ("", None)}
    print(append_item(item))


# WHAT: Load the watchlist, or exit with a one-line explanation of what's wrong (bad YAML, unknown
#       category or province, vehicle without a year...).
# WHY:  A mistake in a hand-edited file should say which item and field to fix, not print a traceback.
#       Stopping is safer than running with part of the watchlist missing.
# WHO CALLS: main.cmd_run (start of step 2) and main.main (`recallwatch list`).
def load_or_exit(path: Path) -> Watchlist:
    try:
        return load(path)
    except yaml.YAMLError as exc:
        raise SystemExit(f"{path} isn't valid YAML: {exc}")
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise SystemExit(f"Problem in {path}: {problems}")
    except ValueError as exc:
        raise SystemExit(f"Problem in {path}: {exc}")
