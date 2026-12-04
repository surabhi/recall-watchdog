"""Offline tests on real Instacart screenshots (tests/fixtures/receipts). The real CFIA recalls are
used by test_catalog.py."""

import json
from datetime import date
from pathlib import Path

import pytest

from recallwatch import receipts

FX = Path(__file__).parent / "fixtures"
EXPECTED = json.loads((FX / "receipts" / "expected.json").read_text())


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(receipts, "INDEX", tmp_path / "index.json")
    monkeypatch.setattr(receipts, "ITEMS", tmp_path / "items.json")
    monkeypatch.setattr(receipts, "folder", lambda: FX / "receipts")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return run_dir


def test_fixture_folders_are_two_dated_purchases(env):
    found = {p["key"]: p for p in receipts.purchases()}
    assert set(found) == {"2026-11-22", "2026-11-29"}
    assert all(p["folder_date"] == p["key"] and len(p["files"]) == 2 for p in found.values())
    staged = receipts.stage(env, receipts.scan())
    assert sorted(len(s["paths"]) for s in staged) == [2, 2]


def test_expected_items_save_and_group_by_date(env):
    staged = {s["key"]: s for s in receipts.stage(env, receipts.scan())}
    for day, exp in EXPECTED.items():
        if day.startswith("_"):
            continue
        res = receipts.save(
            env,
            staged[day]["receipt_id"],
            {
                "is_receipt": True,
                "store": exp["store"],
                "items": [{"category": "food", "brand": b, "product": p} for b, p in exp["items"]],
            },
        )
        assert res["ok"] and res["purchase_date"] == day
    today = date(2026, 12, 3)  # fixed date: the food items expire 183 days after purchase
    groups = receipts.by_date(today)
    assert [g["date"] for g in groups] == ["2026-11-29", "2026-11-22"]
    assert [len(g["items"]) for g in groups] == [18, 16]
    items, _ = receipts.active_items(today)
    assert len(items) == 33  # Dairyland Skim Milk bought on both dates → checked once (latest)
    milk = [i for i in items if i.product == "Skim Milk"][0]
    assert milk.purchased == "2026-11-29"
