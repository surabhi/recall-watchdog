"""The code-side rules agents can't bypass: grounded matches, pair bookkeeping, severity floors,
fact checks and the medicine rule."""

import json
from datetime import date

from recallwatch import catalog, config, pipeline, render, stages, state
from recallwatch.schemas import Item, Recall, Watchlist

from conftest import DRUG_QUOTE, FOOD_QUOTE


def m(item, recall, verdict="likely", quote=FOOD_QUOTE, reason="same product"):
    return {"item_id": item, "recall_id": recall, "verdict": verdict, "evidence_quote": quote, "reason": reason}


ALL_MATCHES = [m("item-0", "HC-83033"), m("item-1", "HC-83023", quote=DRUG_QUOTE),
               m("item-2", "HC-1", "confirmed", quote="Dreamy brand baby crib")]


CRIB_TAG = {"recall_id": "HC-1", "category": "infant products", "reason": "A baby crib."}


def save_and_finish(run_dir, matches=ALL_MATCHES, worth=()):
    res = stages.save_stage(stages.Run(run_dir), "matches", {"matches": matches, "worth_knowing": list(worth)})
    assert res["ok"], res
    return pipeline.finish_matching(run_dir)


# ---------- matcher output is grounded in real data ----------

def test_matches_must_point_at_real_items_recalls_and_quotes(run_dir):
    r = stages.Run(run_dir)
    res = stages.save_stage(r, "matches", {"matches": [
        m("item-9", "HC-83033"),                                  # unknown item
        m("item-0", "HC-999"),                                    # recall not in this run's catalog
        m("item-0", "HC-83033", quote="made up words"),           # not word for word
        m("item-1", "HC-83023", quote=DRUG_QUOTE), m("item-1", "HC-83023", quote=DRUG_QUOTE),  # listed twice
    ]})
    errs = " ".join(res["errors"])
    assert not res["ok"]
    assert "unknown item_id" in errs and "not in this run's recall list" in errs
    assert "word-for-word" in errs and "listed twice" in errs
    assert not (run_dir / "matches_agent.json").exists()


def test_matcher_schema_rejects_no_match_verdicts_and_extra_fields(run_dir):
    r = stages.Run(run_dir)
    assert not stages.save_stage(r, "matches", {"matches": [m("item-0", "HC-83033", "no_match")]})["ok"]
    assert not stages.save_stage(r, "matches", {"matches": [{**m("item-0", "HC-83033"), "score": 0.9}]})["ok"]


def test_curly_quotes_and_spacing_still_count_as_word_for_word(run_dir):
    r = stages.Run(run_dir)
    res = stages.save_stage(r, "matches", {"matches": [m("item-0", "HC-83033", quote="President’s  Choice")]})
    assert res["ok"], res


def test_empty_match_list_is_valid(run_dir):
    meta = save_and_finish(run_dir, [], worth=[CRIB_TAG])
    assert meta["matches_found"] == 0 and sum(meta["pairs_by_group"].values()) == 0
    assert json.loads((run_dir / "worth_candidates.json").read_text()) == ["HC-1"]


# ---------- code bookkeeping after the matcher ----------

def test_finish_matching_numbers_pairs_flags_province_and_trims_worth(run_dir):
    meta = save_and_finish(run_dir, worth=[CRIB_TAG])
    pairs = {p["pair_id"]: p for pl in json.loads((run_dir / "pairs.json").read_text()).values() for p in pl}
    assert set(pairs) == {"food-1", "health-1", "consumer-1"}
    assert pairs["food-1"]["outside_province"] is True           # sold in ON/QC, household in BC
    assert pairs["health-1"]["outside_province"] is False        # province rule is food-only
    assert meta["pairs_by_group"] == {"consumer": 1, "food": 1, "health": 1, "vehicles": 0}
    assert json.loads((run_dir / "worth_candidates.json").read_text()) == []   # HC-1 is a match now
    verdicts = json.loads((run_dir / "matches.json").read_text())["verdicts"]
    assert {v["pair_id"] for v in verdicts} == set(pairs)


def test_already_reported_match_is_skipped_but_updated_recall_is_shown(run_dir):
    state.save_seen({"matched": {"item-0|HC-83033": "2026-12-01",       # same version: already reported
                                 "item-1|HC-83023": "2026-11-01"}})     # older version: recall was updated
    meta = save_and_finish(run_dir)
    pairs = [p for pl in json.loads((run_dir / "pairs.json").read_text()).values() for p in pl]
    assert meta["already_checked_pairs_skipped"] == 1
    assert {p["recall_id"] for p in pairs} == {"HC-83023", "HC-1"}
    assert next(p for p in pairs if p["recall_id"] == "HC-83023")["updated"] is True


def test_record_seen_then_select_skips_checked_recalls_unless_items_are_new(run_dir):
    save_and_finish(run_dir)
    pipeline.record_seen(run_dir)
    seen = state.load_seen()
    assert seen["recalls"]["HC-83033"] == "2026-12-01" and "item-0|HC-83033" in seen["matched"]
    run = stages.Run(run_dir)
    recalls = run.recalls
    newer = recalls["HC-1"].model_copy(update={"last_updated": "2026-12-02"})
    batch = [recalls["HC-83033"], recalls["HC-83023"], newer]
    items = list(run.items.values())
    ids = {i.item_id for i in items}
    today = date(2026, 12, 3)
    got = pipeline.select_to_match(batch, items, seen, ids, today)
    assert [(r.recall_id, new) for r, new in got] == [("HC-1", True)]            # only the updated one
    watch = Item(category="toy", brand="New", product="thing", item_id="item-new")
    got = pipeline.select_to_match(batch, items + [watch], seen, ids, today)       # new watchlist item → everything
    assert [(r.recall_id, new) for r, new in got] == [("HC-83033", False), ("HC-83023", False), ("HC-1", True)]


def test_new_receipt_item_only_reaches_back_30_days_before_its_purchase(run_dir):
    # Review I1: a first-time grocery product is compared with recalls from 30 days before it was bought,
    # not the whole 90-day window, and already-checked recalls are marked so known items skip them.
    seen = {"recalls": {"HC-old": "2026-09-20", "HC-mid": "2026-11-10"}}
    base = dict(publisher="HC", group="food", title="t", url="u")
    batch = [Recall(recall_id="HC-old", last_updated="2026-09-20", **base),
             Recall(recall_id="HC-mid", last_updated="2026-11-10", **base),
             Recall(recall_id="HC-new", last_updated="2026-12-02", **base)]
    known = Item(category="food", brand="PC", product="cookies", item_id="item-k")
    bought = Item(category="food", brand="PC", product="milk", source="receipt", purchased="2026-11-27", item_id="item-r")
    got = pipeline.select_to_match(batch, [known, bought], seen, {"item-k"}, date(2026, 12, 3))
    assert [(r.recall_id, new) for r, new in got] == [("HC-mid", False), ("HC-new", True)]
    text = catalog.build_catalog([r for r, _ in got], {"HC-new"})
    assert '"new": true' in text.splitlines()[1] and '"new"' not in text.splitlines()[0]
    prompt = catalog.build_prompt(Watchlist(items=[known, bought]), text, 2, ["item-r"])
    assert "## Known items (1): compare ONLY with recalls marked" in prompt
    assert prompt.index("item-k") < prompt.index("## New items (1)") < prompt.index("item-r")


def test_summary_only_recall_counts_as_checked_after_three_tries(run_dir):
    # Review B2: a page that never loads must not send its recall to the matcher forever; once the page
    # loads (a new version), it is matched again with full details.
    recalls = json.loads((run_dir / "recalls.json").read_text())
    recalls[2]["details_available"] = False                       # HC-1: summary only
    (run_dir / "recalls.json").write_text(json.dumps(recalls))
    save_and_finish(run_dir, [])
    for n in (1, 2):
        pipeline.record_seen(run_dir)
        assert "HC-1" not in state.load_seen()["recalls"] and state.load_seen()["summary_tries"]["HC-1"] == n
    pipeline.record_seen(run_dir)
    seen = state.load_seen()
    assert seen["recalls"]["HC-1"] == "2026-11-30|summary" and "HC-1" not in seen["summary_tries"]
    summary = Recall.model_validate(recalls[2])
    assert pipeline.select_to_match([summary], [], seen, set(), date(2026, 12, 3)) == []
    full = summary.model_copy(update={"details_available": True})
    assert [r.recall_id for r, _ in pipeline.select_to_match([full], [], seen, set(), date(2026, 12, 3))] == ["HC-1"]


def test_old_seen_file_format_is_ignored(run_dir):
    state.SEEN.write_text(json.dumps({"pairs": {"item-0|HC-83033": "2026-12-01"}, "worth": {}}))
    meta = save_and_finish(run_dir)
    assert meta["already_checked_pairs_skipped"] == 0     # old candidate pairs don't hide new matches


# ---------- severity floor and coverage ----------

def test_risk_rejects_severity_below_floor_and_requires_every_match(run_dir):
    save_and_finish(run_dir)
    r = stages.Run(run_dir)
    below = stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "Class 3"},
        {"entry_id": "e2", "pair_ids": ["health-1"], "severity": "medium", "severity_reason": "Type III"},
        {"entry_id": "e3", "pair_ids": ["consumer-1"], "severity": "high", "severity_reason": "too low"}]})
    assert not below["ok"] and "below the code floor 'urgent'" in " ".join(below["errors"])
    missing = stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "x"}]})
    assert not missing["ok"] and "not in any entry" in " ".join(missing["errors"])


def test_report_fact_checks_and_medicine_rule_then_renders(run_dir):
    save_and_finish(run_dir)
    r = stages.Run(run_dir)
    assert stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "Class 3"},
        {"entry_id": "e2", "pair_ids": ["health-1"], "severity": "medium", "severity_reason": "Type III"},
        {"entry_id": "e3", "pair_ids": ["consumer-1"], "severity": "urgent", "severity_reason": "crib"}]})["ok"]
    food = {"entry_id": "e1", "headline": "PC graham cookies recalled", "whats_wrong": "Rancid.",
            "is_mine_affected": "Check UPC 0 60383 02484 0.", "what_to_do_now": ["Don't eat it."],
            "remedy": "Return to store.", "contact_phone": "1-800-555-0100", "contact_url": None}
    drug = {"entry_id": "e2", "headline": "JAMP Senna lot recalled", "whats_wrong": "Foreign matter.",
            "is_mine_affected": "Check lot 2A02B6006.", "what_to_do_now": ["Stop taking it."],
            "remedy": "Not stated in the notice", "contact_phone": None, "contact_url": None}
    crib = {"entry_id": "e3", "headline": "Dreamy crib: entrapment", "whats_wrong": "Entrapment hazard.",
            "is_mine_affected": "Check the label.", "what_to_do_now": ["Stop using it."],
            "remedy": "Not stated in the notice", "contact_phone": None, "contact_url": None}
    res = stages.save_stage(r, "report", {"entries": [food, drug, crib]})
    errs = " ".join(res["errors"])
    assert not res["ok"] and "phone" in errs and "pharmacist" in errs
    food["contact_phone"] = None
    drug["what_to_do_now"] = [config.MEDICINE_STEP, "Check the lot number."]
    assert stages.save_stage(r, "report", {"entries": [food, drug, crib]})["ok"]
    md = render.render(run_dir)
    assert md.index("Dreamy crib") < md.index("PC graham cookies")      # urgent first
    assert "distribution outside your province" in md
    assert "Transport Canada couldn't be checked" in md
    assert "Example watchlist" in md


def test_no_match_report_says_no_new_matches(run_dir):
    save_and_finish(run_dir, [])
    md = render.render(run_dir)
    assert "No new recalls matched your 3 items" in md and "3 new or updated ones were checked" in md


# ---------- recall_details tool ----------

def test_recall_details_respects_budget_and_reports_unknown_ids(run_dir, monkeypatch):
    r = stages.Run(run_dir)
    out = stages.recall_details(r, ["HC-83033", "HC-nope"])
    assert set(out["recalls"]) == {"HC-83033"} and out["unknown_ids"] == ["HC-nope"]
    assert "issue" in out["recalls"]["HC-83033"] and "what_to_do" in out["recalls"]["HC-83033"]
    monkeypatch.setattr(stages, "DETAILS_CHAR_BUDGET", 10)
    small = stages.recall_details(r, ["HC-83033", "HC-83023"])
    assert list(small["recalls"]) == ["HC-83033"] and small["not_included"] == ["HC-83023"]   # first always fits


def test_medicine_entry_cannot_add_a_stop_instruction_the_recall_doesnt_give(run_dir):
    # Review M6: step 1 alone used to be checked, so "Stop taking it." as step 2 passed.
    save_and_finish(run_dir)
    r = stages.Run(run_dir)
    assert stages.save_stage(r, "risk", {"entries": [
        {"entry_id": "e1", "pair_ids": ["food-1"], "severity": "medium", "severity_reason": "Class 3"},
        {"entry_id": "e2", "pair_ids": ["health-1"], "severity": "medium", "severity_reason": "Type III"},
        {"entry_id": "e3", "pair_ids": ["consumer-1"], "severity": "urgent", "severity_reason": "crib"}]})["ok"]

    def entries(drug_steps, food_steps=("Don't eat it.",), drug_wrong="Foreign matter."):
        return {"entries": [
            {"entry_id": "e1", "headline": "PC graham cookies recalled", "whats_wrong": "Rancid.",
             "is_mine_affected": "Check the label.", "what_to_do_now": list(food_steps), "remedy": "Return it."},
            {"entry_id": "e2", "headline": "JAMP Senna lot recalled", "whats_wrong": drug_wrong,
             "is_mine_affected": "Check lot 2A02B6006.", "what_to_do_now": [config.MEDICINE_STEP, *drug_steps],
             "remedy": "Not stated in the notice"},
            {"entry_id": "e3", "headline": "Dreamy crib", "whats_wrong": "Entrapment.",
             "is_mine_affected": "Check the label.", "what_to_do_now": ["Stop using it now."],
             "remedy": "Not stated in the notice"}]}

    for bad in (["Stop taking it."], ["Throw it away."], ["Discontinue use and call the company."]):
        res = stages.save_stage(r, "report", entries(bad))
        assert not res["ok"] and "e2: this is a medicine" in " ".join(res["errors"]), bad
    res = stages.save_stage(r, "report", entries(["Check the lot."], drug_wrong="Don’t take it: foreign matter."))
    assert not res["ok"]                                               # caught outside the steps too
    # Non-medicine entries (the crib, the cookies) may still say "stop using" / "throw away".
    assert stages.save_stage(r, "report", entries(["Check the lot number."], food_steps=["Throw it away."]))["ok"]


def test_medicine_stop_phrase_is_allowed_when_the_recall_itself_says_it():
    from recallwatch import facts
    from recallwatch.schemas import Recall
    rec = Recall(recall_id="HC-9", publisher="HC", group="health", title="t", url="u",
                 what_to_do="Stop using the product and consult a health care professional.")
    assert facts.unsupported_stop_phrases("Stop  using the product.", [rec]) == []
    assert facts.unsupported_stop_phrases("Stop taking it and throw it away.", [rec]) == ["stop taking", "throw it away"]



# ---------- watched categories: the matcher categorizes, code checks the facts (review M9) ----------

def test_watched_category_tags_are_validated(run_dir):
    r = stages.Run(run_dir)
    res = stages.save_stage(r, "matches", {"matches": [], "worth_knowing": [
        {"recall_id": "HC-1", "category": "toys", "reason": "not watched"},
        {"recall_id": "HC-999", "category": "infant products", "reason": "not in catalog"},
        {"recall_id": "HC-83023", "category": "infant products", "reason": "senna"},
        {"recall_id": "HC-83023", "category": "infant products", "reason": "twice"}]})
    errs = " ".join(res["errors"])
    assert not res["ok"]
    assert "'toys' is not one of the watched categories" in errs
    assert "not in this run's recall list" in errs and "listed twice" in errs
    ok = stages.save_stage(r, "matches", {"matches": [], "worth_knowing": [
        {"recall_id": "HC-1", "category": "Infant_Products", "reason": "A crib."}]})   # case and "_" ignored
    assert ok["ok"] and ok["worth_knowing"] == 1
    assert json.loads((run_dir / "matches_agent.json").read_text())["worth_knowing"][0]["category"] == "infant products"


def test_tags_are_refused_when_nothing_is_watched(run_dir):
    wl = json.loads((run_dir / "watchlist.json").read_text())
    wl["watch_categories"] = []
    (run_dir / "watchlist.json").write_text(json.dumps(wl))
    res = stages.save_stage(stages.Run(run_dir), "matches", {"matches": [], "worth_knowing": [CRIB_TAG]})
    assert not res["ok"] and "watches no categories" in " ".join(res["errors"])


def test_worth_candidates_keep_only_serious_unshown_unmatched_tags(run_dir):
    # HC-83033 is a Class 3 (medium) recall: a tag can't promote it. HC-1 is urgent.
    food_tag = {"recall_id": "HC-83033", "category": "infant products", "reason": "lunch box packs"}
    save_and_finish(run_dir, [], worth=[food_tag, CRIB_TAG])
    assert json.loads((run_dir / "worth_candidates.json").read_text()) == ["HC-1"]
    state.save_seen({"worth": {"HC-1": "2026-11-30"}})                  # this version was already shown
    save_and_finish(run_dir, [], worth=[CRIB_TAG])
    assert json.loads((run_dir / "worth_candidates.json").read_text()) == []
    state.save_seen({"worth": {"HC-1": "2026-10-01"}})                  # an older version was shown
    save_and_finish(run_dir, [], worth=[CRIB_TAG])
    assert json.loads((run_dir / "worth_candidates.json").read_text()) == ["HC-1"]


def test_watched_category_reaches_the_analyst_and_the_report(run_dir):
    save_and_finish(run_dir, [], worth=[CRIB_TAG])
    r = stages.Run(run_dir)
    cand = stages.get_matches(r)["worth_knowing_candidates"]
    assert cand[0]["watched_category"] == "infant products" and cand[0]["why_in_category"] == "A baby crib."
    assert stages.save_stage(r, "risk", {"entries": [], "worth_knowing": [
        {"recall_id": "HC-1", "severity": "urgent", "reason": "crib entrapment"}]})["ok"]
    assert stages.save_stage(r, "report", {"entries": [], "worth_knowing": [
        {"recall_id": "HC-1", "headline": "Dreamy cribs: entrapment hazard", "summary": "Stop using it."}]})["ok"]
    md = render.render(run_dir)
    assert "**Dreamy cribs: entrapment hazard** _(infant products)_" in md
