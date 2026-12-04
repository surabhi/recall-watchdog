import json
from datetime import date

import pytest

from recallwatch import receipts, watchlist
from recallwatch.schemas import Household, Item, Watchlist

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8cfc0f01f0005000201a5d5a1a40000000049454e44ae426082"
)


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


def _stage(inbox, run_dir):
    staged = receipts.stage(run_dir, receipts.scan())
    return {r["key"]: r for r in staged}


PNG2 = PNG + b"x"  # different bytes, same image type


def test_date_folder_is_one_purchase_with_folder_date(env):
    inbox, run_dir = env
    day = inbox / "2026-11-20 superstore"
    day.mkdir()
    (day / "a.png").write_bytes(PNG)
    (day / "b.png").write_bytes(PNG2)
    (day / "notes.txt").write_text("ignored")
    (inbox / "loose.png").write_bytes(PNG2 + b"y")
    staged = _stage(inbox, run_dir)
    assert set(staged) == {"2026-11-20 superstore", "loose.png"}
    folder_p = staged["2026-11-20 superstore"]
    assert folder_p["folder_date"] == "2026-11-20" and len(folder_p["paths"]) == 2
    assert staged["loose.png"]["folder_date"] is None
    # folder date wins over the date the agent read
    res = receipts.save(
        run_dir,
        folder_p["receipt_id"],
        {
            "is_receipt": True,
            "purchase_date": "2026-11-19",
            "items": [{"category": "food", "brand": "PC", "product": "Graham Cookies"}],
        },
    )
    assert res["ok"] and res["purchase_date"] == "2026-11-20"
    # loose file: date from the receipt
    res2 = receipts.save(
        run_dir,
        staged["loose.png"]["receipt_id"],
        {
            "is_receipt": True,
            "purchase_date": "2026-10-02",
            "items": [{"category": "medicine", "brand": "JAMP", "product": "Senna"}],
        },
    )
    assert res2["purchase_date"] == "2026-10-02"
    assert receipts.scan() == []  # nothing re-read


def test_adding_a_screenshot_rereads_and_replaces_folder_items(env, tmp_path):
    inbox, run_dir = env
    day = inbox / "2026-11-20"
    day.mkdir()
    (day / "a.png").write_bytes(PNG)
    first = _stage(inbox, run_dir)["2026-11-20"]
    receipts.save(
        run_dir,
        first["receipt_id"],
        {"is_receipt": True, "items": [{"category": "food", "brand": "PC", "product": "Cookies"}]},
    )
    (day / "b.png").write_bytes(PNG2)  # second screenshot added later
    waiting = receipts.scan()
    assert [p["key"] for p in waiting] == ["2026-11-20"]
    run2 = tmp_path / "run2"
    run2.mkdir()
    second = {r["key"]: r for r in receipts.stage(run2, waiting)}["2026-11-20"]
    receipts.save(
        run2,
        second["receipt_id"],
        {
            "is_receipt": True,
            "items": [
                {"category": "food", "brand": "PC", "product": "Cookies"},
                {"category": "food", "brand": "Kraft", "product": "Peanut Butter"},
            ],
        },
    )
    rows = json.loads(receipts.ITEMS.read_text())
    assert sorted(r["product"] for r in rows) == ["Cookies", "Peanut Butter"]  # replaced, not duplicated
    groups = receipts.by_date(date(2026, 12, 3))
    assert groups[0]["date"] == "2026-11-20" and len(groups[0]["items"]) == 2


def test_personal_fields_are_rejected(env):
    inbox, run_dir = env
    (inbox / "x.png").write_bytes(PNG)
    rid = _stage(inbox, run_dir)["x.png"]["receipt_id"]
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        receipts.save(
            run_dir,
            rid,
            {
                "is_receipt": True,
                "customer_name": "X",
                "address": "1 Main St",
                "items": [{"category": "food", "product": "Milk"}],
            },
        )
    with pytest.raises(ValidationError):
        receipts.save(
            run_dir, rid, {"is_receipt": True, "items": [{"category": "food", "product": "Milk", "price": "4.99"}]}
        )


def test_unknown_receipt_and_empty_receipt(env):
    inbox, run_dir = env
    (inbox / "x.png").write_bytes(PNG)
    rid = _stage(inbox, run_dir)["x.png"]["receipt_id"]
    assert not receipts.save(run_dir, "nope", {"is_receipt": False})["ok"]
    assert not receipts.save(run_dir, rid, {"is_receipt": True, "items": []})["ok"]
    assert receipts.save(run_dir, rid, {"is_receipt": False, "items": []})["ok"]


def test_undated_folder_is_flagged(env):
    inbox, _ = env
    d = inbox / "groceries"
    d.mkdir()
    (d / "a.png").write_bytes(PNG)
    assert receipts.undated_folders() == ["groceries"]


def test_expiry_by_category_and_dedupe(env):
    _, _ = env
    rows = [
        {
            "category": "food",
            "brand": "PC",
            "product": "Cookies",
            "size": "",
            "purchased": "2026-01-01",
            "receipt_id": "a",
        },
        {
            "category": "food",
            "brand": "PC",
            "product": "Crackers",
            "size": "",
            "purchased": "2026-10-01",
            "receipt_id": "a",
        },
        {
            "category": "food",
            "brand": "PC",
            "product": "Crackers",
            "size": "",
            "purchased": "2026-11-15",
            "receipt_id": "b",
        },
        {
            "category": "medicine",
            "brand": "JAMP",
            "product": "Senna",
            "size": "",
            "purchased": "2025-06-01",
            "receipt_id": "a",
        },
        {
            "category": "infant_product",
            "brand": "Dr. Brown's",
            "product": "Bottles",
            "size": "",
            "purchased": "2020-01-01",
            "receipt_id": "a",
        },
    ]
    receipts.ITEMS.write_text(json.dumps(rows))
    items, expired = receipts.active_items(date(2026, 12, 3))
    names = {(i.product, i.purchased) for i in items}
    assert ("Cookies", "2026-01-01") not in names  # food > 6 months: expired
    assert ("Crackers", "2026-11-15") in names and ("Crackers", "2026-10-01") not in names  # latest wins
    assert ("Senna", "2025-06-01") in names  # health: 2 years
    assert ("Bottles", "2020-01-01") in names  # other: forever
    assert expired == 1
    assert all(i.source == "receipt" for i in items)


def test_merge_skips_items_already_on_watchlist():
    wl = Watchlist(household=Household(), items=[Item(category="food", brand="PC", product="Cookies")])
    wl.items[0].item_id = watchlist._item_id(wl.items[0])
    merged = watchlist.merge_receipt_items(
        wl,
        [
            Item(category="food", brand="PC", product="Cookies", source="receipt"),
            Item(category="food", brand="PC", product="Crackers", source="receipt"),
        ],
    )
    assert [i.product for i in merged.items] == ["Cookies", "Crackers"]
    assert "receipt" in merged.items[1].label()


def test_impossible_or_future_purchase_dates_are_rejected(env):
    inbox, run_dir = env
    (inbox / "x.png").write_bytes(PNG)
    rid = _stage(inbox, run_dir)["x.png"]["receipt_id"]
    from pydantic import ValidationError

    for bad in ("2026-13-45", "2999-01-01", "1999-12-31"):
        with pytest.raises(ValidationError):
            receipts.save(
                run_dir,
                rid,
                {"is_receipt": True, "purchase_date": bad, "items": [{"category": "food", "product": "Milk"}]},
            )
    assert (
        receipts.save(
            run_dir,
            rid,
            {"is_receipt": True, "purchase_date": "2026-10-02", "items": [{"category": "food", "product": "Milk"}]},
        )["purchase_date"]
        == "2026-10-02"
    )


def test_a_bad_stored_date_does_not_crash_and_keeps_the_item(env):
    receipts.ITEMS.write_text(
        json.dumps(
            [
                {
                    "category": "food",
                    "brand": "PC",
                    "product": "Cookies",
                    "size": "",
                    "purchased": "2026-13-45",
                    "receipt_id": "a",
                },
                {
                    "category": "food",
                    "brand": "PC",
                    "product": "Crackers",
                    "size": "",
                    "purchased": "2026-11-15",
                    "receipt_id": "a",
                },
            ]
        )
    )
    items, expired = receipts.active_items(date(2026, 12, 3))
    assert {i.product for i in items} == {"Cookies", "Crackers"} and expired == 0
    assert "unreadable" in receipts.show(date(2026, 12, 3))
