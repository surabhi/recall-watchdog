"""Offline tests on real Instacart screenshots (tests/fixtures/receipts) and real CFIA recalls."""

import json
from pathlib import Path

import pytest

from recallwatch import match, receipts, severity, stages, watchlist
from recallwatch.schemas import Household, Item, Recall, Watchlist

FX = Path(__file__).parent / "fixtures"
EXPECTED = json.loads((FX / "receipts" / "expected.json").read_text())
RECALLS = [severity.apply(Recall.model_validate(r))
           for r in json.loads((FX / "recalls_food_2026-09-04_to_12-03.json").read_text())]


def expected_items(day: str) -> list[Item]:
    out = []
    for brand, product in EXPECTED[day]["items"]:
        it = Item(category="food", brand=brand, product=product, source="receipt", purchased=day)
        it.item_id = watchlist._item_id(it)
        out.append(it)
    return out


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
        res = receipts.save(env, staged[day]["receipt_id"], {
            "is_receipt": True, "store": exp["store"],
            "items": [{"category": "food", "brand": b, "product": p} for b, p in exp["items"]]})
        assert res["ok"] and res["purchase_date"] == day
    groups = receipts.by_date()
    assert [g["date"] for g in groups] == ["2026-11-29", "2026-11-22"]
    assert [len(g["items"]) for g in groups] == [18, 16]
    items, _ = receipts.active_items()
    assert len(items) == 33          # Dairyland Skim Milk bought on both dates → checked once (latest)
    milk = [i for i in items if i.product == "Skim Milk"][0]
    assert milk.purchased == "2026-11-29"


def _pairs(items):
    wl = Watchlist(household=Household(province="ON"), items=items)
    return match.build_pairs(wl, RECALLS)["food"]


def titles(pairs):
    by_id = {r.recall_id: r for r in RECALLS}
    return {(p.item_id, by_id[p.recall_id].title[:40]) for p in pairs}


def test_prefilter_is_loose_but_not_flooded():
    items = expected_items("2026-11-22") + expected_items("2026-11-29")
    pairs = _pairs(items)
    # Brand-only matches are kept on purpose (a brand-wide recall may share no words with the item):
    # 6 President's Choice items × 3 PC-related recalls = 18 of these. Generic words must not add more.
    assert len(pairs) <= 25, f"too many candidates: {len(pairs)}"
    by_id = {r.recall_id: r for r in RECALLS}
    label = {i.item_id: f"{i.brand} {i.product}" for i in items}
    got = {(label[p.item_id], by_id[p.recall_id].title) for p in pairs}
    # brand hits that a judge must look at
    assert any(i.startswith("Seaquest") and "SeaQuest" in t for i, t in got)
    # cheddar cheese sticks vs the organic cheese Listeria recall (different brands, but worth a look)
    assert any(i.startswith("Organic Meadow") and "organic cheeses" in t for i, t in got)
    # generic words ("organic", "whole", "free") and store names (Walmart, Loblaw) no longer create candidates
    assert not any(i.startswith("Great Value") for i, _ in got)
    assert not any(i.startswith(("Your Fresh Market", "Dairyland", "Sitara")) for i, _ in got)
    assert not any("walnuts" in t.lower() for _, t in got)


def test_candidate_pages_fit_tool_output_limit(tmp_path):
    items = expected_items("2026-11-22") + expected_items("2026-11-29")
    # worst case: every item paired with every recall that mentions any of its words
    wl = Watchlist(household=Household(province="ON"), items=items)
    pairs = [match.Pair(pair_id=f"food-{n}", group="food", item_id=i.item_id, recall_id=r.recall_id,
                        why_candidate=["test"])
             for n, (i, r) in enumerate(((i, r) for i in items[:12] for r in RECALLS[:12]), 1)]
    (tmp_path / "recalls.json").write_text(json.dumps([r.model_dump() for r in RECALLS]))
    (tmp_path / "pairs.json").write_text(json.dumps({"food": [p.model_dump() for p in pairs]}))
    (tmp_path / "worth_candidates.json").write_text("[]")
    (tmp_path / "watchlist.json").write_text(wl.model_dump_json())
    run = stages.Run(tmp_path)
    first = stages.find_candidates(run, "food")
    assert first["total_pairs"] == 144 and first["pages"] > 1
    seen = []
    for page in range(1, first["pages"] + 1):
        out = stages.find_candidates(run, "food", page)
        assert len(json.dumps(out)) < 30_000
        seen += [p["pair_id"] for p in out["pairs"]]
        assert set(out["recalls"]) == {p["recall_id"] for p in out["pairs"]}
    assert sorted(seen) == sorted(p.pair_id for p in pairs)
