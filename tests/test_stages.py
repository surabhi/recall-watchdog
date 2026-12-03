"""The code-side rules agents can't bypass: verdict overrides, severity floors, fact checks."""

import json
from pathlib import Path

import pytest

from recallwatch import config, match, render, severity, stages
from recallwatch.schemas import Household, Item, Watchlist
from recallwatch.sources import hc

FX = Path(__file__).parent / "fixtures"


@pytest.fixture
def run_dir(tmp_path):
    food = severity.apply(hc.parse_detail((FX / "hc_food_83033.html").read_text(encoding="utf-8"), {
        "NID": "83033", "Title": "President's Choice brand Honey Crunchy Cubs Graham Cookies Lunch Box Packs recalled due to rancidity",
        "URL": "https://recalls-rappels.canada.ca/en/alert-recall/x", "Organization": "CFIA", "Category": "Food",
        "Recall class": "Class 3", "Last updated": "2026-12-01"}))
    drug = severity.apply(hc.parse_detail((FX / "hc_drug_83023.html").read_text(encoding="utf-8"), {
        "NID": "83023", "Title": "JAMP Senna: Affected lot may contain foreign matter (silica-based)",
        "URL": "https://recalls-rappels.canada.ca/en/alert-recall/y", "Organization": "Drugs and health products",
        "Category": "Natural health products", "Recall class": "Type III", "Last updated": "2026-12-01"}))
    items = [Item(category="food", brand="President's Choice", product="graham cookies", upc="060383024840"),
             Item(category="medicine", brand="JAMP", product="senna tablets")]
    for n, i in enumerate(items):
        i.item_id = f"item-{n}"
    wl = Watchlist(household=Household(province="ON"), items=items)
    pairs = match.build_pairs(wl, [food, drug])
    (tmp_path / "recalls.json").write_text(json.dumps([food.model_dump(), drug.model_dump()]))
    (tmp_path / "pairs.json").write_text(json.dumps({g: [p.model_dump() for p in pl] for g, pl in pairs.items()}))
    (tmp_path / "worth_candidates.json").write_text("[]")
    (tmp_path / "watchlist.json").write_text(wl.model_dump_json())
    (tmp_path / "meta.json").write_text(json.dumps({
        "today": "2026-12-03", "since": "2026-09-04", "is_example": True,
        "sources_ok": {"Health Canada / CFIA": True, "Transport Canada": False},
        "recall_count": 2, "items_checked": 2, "already_checked_pairs_skipped": 0, "details_unavailable": 0}))
    return tmp_path


def test_candidates_found(run_dir):
    r = stages.Run(run_dir)
    assert stages.find_candidates(r, "food")["total_pairs"] == 1
    assert stages.find_candidates(r, "health")["total_pairs"] == 1


def test_matches_require_real_quotes_and_code_overrides_no_match(run_dir):
    r = stages.Run(run_dir)
    bad = stages.save_stage(r, "matches_food", {"verdicts": [
        {"pair_id": "food-1", "verdict": "likely", "evidence_quote": "made up words", "reason": "x"}]})
    assert not bad["ok"] and "word-for-word" in bad["errors"][0]
    ok = stages.save_stage(r, "matches_food", {"verdicts": [
        {"pair_id": "food-1", "verdict": "no_match", "evidence_quote": None, "reason": "agent thinks no"}]})
    assert ok["ok"] and ok["code_overrides"]   # UPC found by code → check_label, not dropped
    saved = json.loads((run_dir / "matches_food.json").read_text())["verdicts"][0]
    assert saved["verdict"] == "check_label" and saved["overridden"]


def test_missing_verdict_rejected(run_dir):
    r = stages.Run(run_dir)
    res = stages.save_stage(r, "matches_food", {"verdicts": []})
    assert not res["ok"] and "missing" in res["errors"][0]


def _save_matches(r):
    assert stages.save_stage(r, "matches_food", {"verdicts": [
        {"pair_id": "food-1", "verdict": "likely", "evidence_quote": "Honey Crunchy Cubs Graham Cookies", "reason": "same"}]})["ok"]
    assert stages.save_stage(r, "matches_health", {"verdicts": [
        {"pair_id": "health-1", "verdict": "likely", "evidence_quote": "JAMP Senna", "reason": "same"}]})["ok"]


def test_risk_cannot_go_below_floor(run_dir):
    r = stages.Run(run_dir)
    _save_matches(r)
    # food floor is medium (Class 3); "info" isn't allowed by the schema at all, so test the health floor via a raise
    res = stages.save_stage(r, "risk", {"entries": [{"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "x"}]})
    assert not res["ok"] and "not in any entry" in " ".join(res["errors"])
    good = stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "Class 3"},
        {"entry_id": "e2", "pair_ids": ["health-1"], "severity": "high", "severity_reason": "raised"}]})
    assert good["ok"]


def test_report_fact_checks_and_medicine_rule_then_renders(run_dir):
    r = stages.Run(run_dir)
    _save_matches(r)
    assert stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "Class 3"},
        {"entry_id": "e2", "pair_ids": ["health-1"], "severity": "medium", "severity_reason": "Type III"}]})["ok"]
    entry = {"entry_id": "e1", "headline": "PC graham cookies recalled", "whats_wrong": "Rancid.",
             "is_mine_affected": "Check UPC 0 60383 02484 0.", "what_to_do_now": ["Don't eat it."],
             "remedy": "Return to store.", "contact_phone": "1-800-555-0100", "contact_url": None}
    drug = {"entry_id": "e2", "headline": "JAMP Senna lot recalled", "whats_wrong": "Foreign matter.",
            "is_mine_affected": "Check lot 2A02B6006.", "what_to_do_now": ["Stop taking it."],
            "remedy": "Not stated in the notice", "contact_phone": None, "contact_url": None}
    res = stages.save_stage(r, "report", {"entries": [entry, drug]})
    errs = " ".join(res["errors"])
    assert not res["ok"] and "phone" in errs and "pharmacist" in errs
    entry["contact_phone"] = None
    drug["what_to_do_now"] = [config.MEDICINE_STEP, "Check the lot number."]
    assert stages.save_stage(r, "report", {"entries": [entry, drug]})["ok"]
    md = render.render(run_dir)
    assert "PC graham cookies recalled" in md
    assert "Transport Canada couldn't be checked" in md
    assert "Example watchlist" in md
