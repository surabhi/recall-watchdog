import json
from datetime import date

import pytest

from recallwatch import config, receipts, watchlist
from recallwatch.schemas import Household, Item, Watchlist

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8cfc0f01f0005000201a5d5a1a40000000049454e44ae426082")


@pytest.fixture
def env(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    monkeypatch.setattr(receipts, "INDEX", tmp_path / "index.json")
    monkeypatch.setattr(receipts, "ITEMS", tmp_path / "items.json")
    monkeypatch.setattr(receipts, "folder", lambda: inbox)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return inbox, run_dir


def _stage_one(inbox, run_dir, name="order.png"):
    (inbox / name).write_bytes(PNG)
    new = receipts.scan()
    staged = receipts.stage(run_dir, new)
    return staged[0]["receipt_id"]


def test_scan_stage_save_and_not_rescanned(env):
    inbox, run_dir = env
    (inbox / "notes.txt").write_text("ignored")
    rid = _stage_one(inbox, run_dir)
    assert (run_dir / "receipts" / f"{rid}.png").exists()
    res = receipts.save(run_dir, rid, {"is_receipt": True, "purchase_date": "2026-11-20", "store": "Superstore",
                                       "items": [{"category": "food", "brand": "President's Choice",
                                                  "product": "Graham Cookies", "size": "210 g"}]})
    assert res["ok"] and res["items_saved"] == 1
    assert receipts.scan() == []                      # same image isn't read twice
    assert receipts.pending_status(run_dir)["missing"] == []


def test_personal_fields_are_rejected(env):
    inbox, run_dir = env
    rid = _stage_one(inbox, run_dir)
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        receipts.save(run_dir, rid, {"is_receipt": True, "customer_name": "X", "address": "1 Main St",
                                     "items": [{"category": "food", "product": "Milk"}]})
    with pytest.raises(ValidationError):
        receipts.save(run_dir, rid, {"is_receipt": True, "items": [{"category": "food", "product": "Milk",
                                                                    "price": "4.99"}]})


def test_unknown_receipt_and_empty_receipt(env):
    inbox, run_dir = env
    rid = _stage_one(inbox, run_dir)
    assert not receipts.save(run_dir, "nope", {"is_receipt": False})["ok"]
    assert not receipts.save(run_dir, rid, {"is_receipt": True, "items": []})["ok"]
    assert receipts.save(run_dir, rid, {"is_receipt": False, "items": []})["ok"]


def test_expiry_by_category_and_dedupe(env):
    _, _ = env
    rows = [
        {"category": "food", "brand": "PC", "product": "Cookies", "size": "", "purchased": "2026-01-01", "receipt_id": "a"},
        {"category": "food", "brand": "PC", "product": "Crackers", "size": "", "purchased": "2026-10-01", "receipt_id": "a"},
        {"category": "food", "brand": "PC", "product": "Crackers", "size": "", "purchased": "2026-11-15", "receipt_id": "b"},
        {"category": "medicine", "brand": "JAMP", "product": "Senna", "size": "", "purchased": "2025-06-01", "receipt_id": "a"},
        {"category": "infant_product", "brand": "Dr. Brown's", "product": "Bottles", "size": "", "purchased": "2020-01-01", "receipt_id": "a"},
    ]
    receipts.ITEMS.write_text(json.dumps(rows))
    items, expired = receipts.active_items(date(2026, 12, 3))
    names = {(i.product, i.purchased) for i in items}
    assert ("Cookies", "2026-01-01") not in names              # food > 6 months: expired
    assert ("Crackers", "2026-11-15") in names and ("Crackers", "2026-10-01") not in names  # latest wins
    assert ("Senna", "2025-06-01") in names                    # health: 2 years
    assert ("Bottles", "2020-01-01") in names                  # other: forever
    assert expired == 1
    assert all(i.source == "receipt" for i in items)


def test_merge_skips_items_already_on_watchlist():
    wl = Watchlist(household=Household(), items=[Item(category="food", brand="PC", product="Cookies")])
    wl.items[0].item_id = watchlist._item_id(wl.items[0])
    merged = watchlist.merge_receipt_items(wl, [Item(category="food", brand="PC", product="Cookies", source="receipt"),
                                                Item(category="food", brand="PC", product="Crackers", source="receipt")])
    assert [i.product for i in merged.items] == ["Cookies", "Crackers"]
    assert "receipt" in merged.items[1].label()
