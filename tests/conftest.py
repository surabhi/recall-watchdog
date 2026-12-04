"""Shared fixtures. Every test gets its own temp folder for state, so no test can read or change the
user's real data/ (seen.json, state.json, open matches, receipt items)."""

import json
from pathlib import Path

import pytest

from recallwatch import receipts, severity, state
from recallwatch.schemas import Household, Item, Recall, Watchlist
from recallwatch.sources import hc

FX = Path(__file__).parent / "fixtures"
FOOD_QUOTE = "Honey Crunchy Cubs Graham Cookies"   # from the recall's product name
DRUG_QUOTE = "JAMP Senna"                          # from the recall's title


# WHAT: Point every state/receipt file at a per-test temp folder.
# WHY:  Tests must never read or change the user's real history.
# REVIEW(M5): config.CACHE_DIR, RUNS_DIR, OUTPUT_DIR and state.LOCK are NOT isolated, and the network
#       isn't blocked: test_sources' prepare test calls the real hc.fetch_index (real cache / 16 MB download).
@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    for name, path in (("STATE", "state.json"), ("SEEN", "seen.json"), ("OPEN", "open_matches.json")):
        monkeypatch.setattr(state, name, data / path)
    monkeypatch.setattr(receipts, "INDEX", data / "receipts_index.json")
    monkeypatch.setattr(receipts, "ITEMS", data / "receipt_items.json")
    monkeypatch.setattr(receipts, "HASHES", data / "receipt_hashes.json")
    return data


def write_prepared_run(path: Path) -> Watchlist:
    """Write a run folder as pipeline.prepare leaves it: 3 recalls in the catalog, no pairs yet.
    Returns the watchlist (province BC, so the ON/QC food recall is 'outside your province')."""
    path.mkdir(parents=True, exist_ok=True)
    food = severity.apply(hc.parse_detail((FX / "hc_food_83033.html").read_text(encoding="utf-8"), {
        "NID": "83033", "Title": "President's Choice brand Honey Crunchy Cubs Graham Cookies Lunch Box Packs recalled due to rancidity",
        "URL": "https://recalls-rappels.canada.ca/en/alert-recall/x", "Organization": "CFIA", "Category": "Food",
        "Recall class": "Class 3", "Last updated": "2026-12-01"}))
    drug = severity.apply(hc.parse_detail((FX / "hc_drug_83023.html").read_text(encoding="utf-8"), {
        "NID": "83023", "Title": "JAMP Senna: Affected lot may contain foreign matter (silica-based)",
        "URL": "https://recalls-rappels.canada.ca/en/alert-recall/y", "Organization": "Drugs and health products",
        "Category": "Natural health products", "Recall class": "Type III", "Last updated": "2026-12-01"}))
    crib = severity.apply(Recall(recall_id="HC-1", publisher="HC", group="consumer", url="https://recalls-rappels.canada.ca/en/z",
                                 title="Dreamy brand baby crib recalled due to entrapment hazard",
                                 last_updated="2026-11-30"))
    assert crib.severity_floor == "urgent"
    items = [Item(category="food", brand="President's Choice", product="graham cookies", upc="060383024840"),
             Item(category="medicine", brand="JAMP", product="senna tablets"),
             Item(category="crib", brand="Dreamy", product="crib")]
    for n, i in enumerate(items):
        i.item_id = f"item-{n}"
    wl = Watchlist(household=Household(province="BC"), items=items,    # BC: the food recall is ON/QC only
                   watch_categories=["infant products"])
    recalls = [food, drug, crib]
    (path / "recalls.json").write_text(json.dumps([r.model_dump() for r in recalls]))
    (path / "catalog_ids.json").write_text(json.dumps([r.recall_id for r in recalls]))
    (path / "pairs.json").write_text(json.dumps({g: [] for g in ("consumer", "food", "health", "vehicles")}))
    (path / "worth_candidates.json").write_text("[]")   # filled by finish_matching from the matcher's tags
    (path / "watchlist.json").write_text(wl.model_dump_json())
    (path / "meta.json").write_text(json.dumps({
        "today": "2026-12-03", "since": "2026-09-04", "is_example": True,
        "sources_ok": {"Health Canada / CFIA": True, "Transport Canada": False},
        "recall_count": 3, "items_checked": 3, "recalls_to_match": 3, "already_checked_recalls_skipped": 0,
        "catalog_chars": 1500,
        "pairs_by_group": {}, "matches_found": 0, "already_checked_pairs_skipped": 0,
        "worth_candidates": 0, "details_unavailable": 0}))
    return wl


# WHAT: A fresh prepared run folder (3 recalls, 3 items, no pairs yet).
# WHY:  The starting point for stage-validation and rendering tests.
@pytest.fixture
def run_dir(tmp_path):
    write_prepared_run(tmp_path / "run")
    return tmp_path / "run"


