"""Load, validate, list and add watchlist items (plain code, no agents)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from . import config
from .schemas import Item, Watchlist


def _item_id(item: Item) -> str:
    key = "|".join(
        s.strip().lower()
        for s in (item.category, item.brand, item.product, item.model, item.make, str(item.year or ""))
    )
    return "item-" + hashlib.sha1(key.encode()).hexdigest()[:8]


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


def watchlist_path() -> tuple[Path, bool]:
    """Return (path, is_example)."""
    if config.WATCHLIST.exists():
        return config.WATCHLIST, False
    return config.WATCHLIST_EXAMPLE, True


def load(path: Path | None = None) -> Watchlist:
    path = path or watchlist_path()[0]
    data = yaml.safe_load(path.read_text()) or {}
    wl = Watchlist.model_validate(data)
    for item in wl.items:
        item.item_id = _item_id(item)
        if item.category == "vehicle" and not (item.make and item.model and item.year):
            raise ValueError(f"vehicle items need make, model and year: {item.label()!r}")
        if item.category != "vehicle" and not (item.brand or item.product):
            raise ValueError(f"items need a brand or product: {item!r}")
    return wl


def show(wl: Watchlist, is_example: bool) -> str:
    lines = []
    if is_example:
        lines.append("(Using config/watchlist.example.yaml — create config/watchlist.yaml with your own items.)")
    hh = wl.household
    lines.append(f"Province: {hh.province or '—'} · kids under 3: {'yes' if hh.kids_under_3 else 'no'}")
    lines.append(f"Watched categories: {', '.join(wl.watch_categories) or '—'}")
    for item in wl.items:
        lines.append(f"  [{item.category}] {item.label()}")
    lines.append(f"{len(wl.items)} items (receipt items: `recallwatch receipts`)")
    return "\n".join(lines)


CATEGORIES = list(Item.model_fields["category"].annotation.__args__)  # type: ignore[union-attr]


def add_interactive() -> None:
    path = config.WATCHLIST
    if not path.exists():
        path.write_text("household:\n  province: \"\"\n  kids_under_3: false\nwatch_categories: []\nitems: []\n")
    data = yaml.safe_load(path.read_text()) or {}
    print("Categories:", ", ".join(CATEGORIES))
    cat = input("Category: ").strip()
    if cat not in CATEGORIES:
        raise SystemExit(f"Unknown category {cat!r}")
    item: dict = {"category": cat}
    if cat == "vehicle":
        item["make"] = input("Make (e.g. Honda): ").strip()
        item["model"] = input("Model (e.g. CR-V): ").strip()
        item["year"] = int(input("Year: ").strip())
    else:
        item["brand"] = input("Brand: ").strip()
        item["product"] = input("Product: ").strip()
        for key, prompt in (("model", "Model number (optional): "), ("upc", "UPC (optional): "),
                            ("lot", "Lot code (optional): ")):
            value = input(prompt).strip()
            if value:
                item[key] = value
        bought = input("Year bought (optional): ").strip()
        if bought:
            item["bought"] = int(bought)
    Item.model_validate(item)
    data.setdefault("items", []).append(item)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    print(f"Added to {path}")
