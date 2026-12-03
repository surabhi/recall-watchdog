from pathlib import Path

from recallwatch import config, facts, match, severity
from recallwatch.schemas import Household, Item, Product, Recall, VehicleRow, Watchlist
from recallwatch.sources import hc

FX = Path(__file__).parent / "fixtures"


def food_recall():
    e = {"NID": "83033", "Title": "President's Choice brand Honey Crunchy Cubs Graham Cookies Lunch Box Packs recalled due to rancidity",
         "URL": "https://recalls-rappels.canada.ca/en/alert-recall/x", "Organization": "CFIA", "Category": "Food",
         "Recall class": "Class 3", "Last updated": "2026-12-01"}
    return severity.apply(hc.parse_detail((FX / "hc_food_83033.html").read_text(encoding="utf-8"), e))


def item(**kw):
    i = Item(**kw)
    i.item_id = "item-test"
    return i


# ---------- prefilter ----------

def test_brand_alias_and_product_words_make_a_candidate():
    r = food_recall()
    it = item(category="food", brand="PC", product="graham cookies")
    reasons, code = match.candidate_reasons(it, r)
    assert reasons and code is None


def test_exact_upc_is_found_digits_only():
    r = food_recall()
    it = item(category="food", brand="Other", product="snack", upc="060383024840")
    reasons, code = match.candidate_reasons(it, r)
    assert code == "UPC 060383024840"


def test_different_brand_and_product_is_not_a_candidate():
    r = food_recall()
    it = item(category="food", brand="Kraft", product="peanut butter")
    assert match.candidate_reasons(it, r) == ([], None)


def test_vehicle_make_model_year():
    r = Recall(recall_id="TC-1", publisher="TC", group="vehicles", title="t", url="u",
               vehicles=[VehicleRow(make="HONDA", model="CR-V", year=2021), VehicleRow(make="HONDA", model="CIVIC", year=2020)])
    assert match.candidate_reasons(item(category="vehicle", make="Honda", model="CR-V", year=2021), r)[0]
    assert not match.candidate_reasons(item(category="vehicle", make="Honda", model="CR-V", year=2019), r)[0]
    assert not match.candidate_reasons(item(category="vehicle", make="Toyota", model="CR-V", year=2021), r)[0]


def test_outside_province_flag():
    r = food_recall()  # Ontario, Quebec
    assert match.outside_province(r, "BC") is True
    assert match.outside_province(r, "ON") is False


def test_build_pairs_uses_item_groups():
    r = food_recall()
    wl = Watchlist(household=Household(province="ON"), items=[
        item(category="food", brand="President's Choice", product="graham cookies"),
        item(category="toy", brand="President's Choice", product="graham cookies"),  # consumer group: no food recalls
    ])
    pairs = match.build_pairs(wl, [r])
    assert len(pairs["food"]) == 1 and not pairs["consumer"]


# ---------- severity floors ----------

def test_floors():
    base = dict(recall_id="x", publisher="HC", title="t", url="u")
    assert severity.floor(Recall(group="food", official_class="Class 1", **base))[0] == "urgent"
    assert severity.floor(Recall(group="health", official_class="Type II", **base))[0] == "high"
    assert severity.floor(Recall(group="health", official_class="Type III", **base))[0] == "medium"
    assert severity.floor(Recall(group="consumer", **{**base, "title": "Baby crib recalled"}))[0] == "urgent"
    assert severity.floor(Recall(group="consumer", **{**base, "title": "Lamp recalled due to fire hazard"}))[0] == "urgent"
    assert severity.floor(Recall(group="consumer", **{**base, "title": "Mug recalled; handle may lead to cuts"}))[0] == "high"
    v = dict(base, publisher="TC")
    assert severity.floor(Recall(group="vehicles", category="Child Car Seat", **v))[0] == "urgent"
    assert severity.floor(Recall(group="vehicles", system="Brakes", **v))[0] == "high"
    assert severity.floor(Recall(group="vehicles", issue="Owners should park outside until repaired", **v))[0] == "urgent"
    assert severity.floor(Recall(group="vehicles", system="Labels", **v))[0] == "medium"


# ---------- fact checks ----------

def test_fact_check_accepts_copied_values_and_rejects_invented_ones():
    r = food_recall()
    it = item(category="food", brand="PC", product="graham cookies")
    ok = "Compare UPC 0 60383 02484 0 and code 2027 AL 25. See https://recalls-rappels.canada.ca/en/x"
    assert facts.check(ok, [r], it) == []
    bad = "Call 1-800-555-0199 or visit https://pc-refunds.example.com, lot 99999."
    errs = facts.check(bad, [r], it)
    assert any("phone" in e for e in errs)
    assert any("link" in e for e in errs)
    assert any("99999" in e for e in errs)


def test_medicine_detection():
    r = Recall(recall_id="x", publisher="HC", group="health", title="t", url="u",
               category="Health products - Natural health products")
    assert facts.is_medicine([r], None)
    d = Recall(recall_id="y", publisher="HC", group="health", title="t", url="u", category="Medical devices")
    assert not facts.is_medicine([d], None)
    assert config.MEDICINE_STEP.startswith("Talk to your pharmacist")


def test_unquoted_ontario_in_yaml():
    import yaml
    from recallwatch.schemas import Watchlist
    wl = Watchlist.model_validate(yaml.safe_load("household:\n  province: ON\nitems: []\n"))
    assert wl.household.province == "ON"


def test_new_watchlist_items_get_full_window(tmp_path, monkeypatch):
    import argparse
    from datetime import date
    from recallwatch import main, state
    monkeypatch.setattr(state, "STATE", tmp_path / "state.json")
    state.record_success(date(2026, 12, 3), ["item-a"])
    args = argparse.Namespace(since=None)
    assert main._since(args, date(2026, 12, 10), ["item-a"]) == date(2026, 11, 26)          # last run − 7 days
    assert main._since(args, date(2026, 12, 10), ["item-a", "item-b"]) == date(2026, 9, 11)  # new item → 90 days
