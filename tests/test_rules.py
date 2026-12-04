from pathlib import Path

from recallwatch import config, facts, match, severity
from recallwatch.schemas import Item, Recall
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


# ---------- province flag (code fact, not matching) ----------

def test_outside_province_flag():
    r = food_recall()  # Ontario, Quebec
    assert match.outside_province(r, "BC") is True
    assert match.outside_province(r, "ON") is False
    # Review B3: online-only or "possibly other provinces" distribution can reach any household.
    for where in (["Online"], ["Ontario", "Possibly other provinces and territories"], ["National"]):
        assert match.outside_province(r.model_copy(update={"provinces": where}), "BC") is False, where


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
    state.record_success(date(2026, 12, 3), ["item-a"], {"HC": True, "TC": True})
    args = argparse.Namespace(since=None)
    assert main._since(args, date(2026, 12, 10), ["item-a"]) == date(2026, 11, 26)          # last run − 7 days
    assert main._since(args, date(2026, 12, 10), ["item-a", "item-b"]) == date(2026, 9, 11)  # new item → 90 days


def test_fact_check_compares_whole_values_not_substrings():
    r = Recall(recall_id="x", publisher="HC", group="consumer", title="Britax car seat",
               url="https://recalls-rappels.canada.ca/en/a",
               raw_text="Call 1-888-427-4829. Visit britax.com. UPC 0 60383 02484 0, lot 2027 AL 25 26210BE 67M1. "
                        "Refund of $40. Recall date 2026-12-01.")
    it = item(category="toy", brand="B", product="p")
    rejected = ["lot 2484",                   # part of the UPC
                "code 4840",                  # spans two digit groups
                "see https://x.com/refund",   # tail of britax.com
                "Refund of $25",              # 2-digit amount
                "call 888-427-4828"]
    accepted = ["Refund of $40", "Call (888) 427-4829", "UPC 0 60383 02484 0", "UPC 060383024840",
                "code 2027 AL 25 26210BE 67M1", "www.britax.com/help", "support.britax.com",
                "recalled December 1, 2026", "https://recalls-rappels.canada.ca/en/other"]
    for text in rejected:
        assert facts.check(text, [r], it), text
    for text in accepted:
        assert facts.check(text, [r], it) == [], text


def test_province_accepts_codes_and_names_and_rejects_typos():
    import pytest
    from recallwatch.schemas import Household
    for value, code in (("on", "ON"), ("Ontario", "ON"), ("british columbia", "BC"), ("PEI", "PE"),
                        ("Québec", "QC"), (True, "ON"), ("", "")):
        assert Household(province=value).province == code
    for bad in ("OM", "Ontari", "USA"):
        with pytest.raises(ValueError):
            Household(province=bad)


def test_booster_seats_are_treated_like_car_seats():
    # Review H1: the vehicle severity floor must catch booster seats. (Whether a recall belongs to a
    # watched category like "car seats" is now the matcher's judgment, not a keyword filter.)
    base = dict(publisher="TC", group="vehicles", url="u", last_updated="2026-12-01")
    booster = severity.apply(Recall(recall_id="HC-1", title="Transport Canada Recall - 2026600 - GRACO",
                                    category="Booster Seat", **base))
    combined = severity.apply(Recall(recall_id="HC-2", title="Transport Canada Recall - 2026601 - EVENFLO",
                                     category="Booster Seat - Child Car Seat", **base))
    titled = severity.apply(Recall(recall_id="HC-3", title="Graco TurboBooster booster seats recalled",
                                   category="", **base))
    truck = severity.apply(Recall(recall_id="TC-4", title="Transport Canada recall 4 - FORD (Seats)",
                                  category="Truck", system="Seats", **base))
    for r in (booster, combined, titled):
        assert r.severity_floor == "urgent", r.recall_id
    assert truck.severity_floor != "urgent"           # a vehicle's own seats aren't a child seat


def test_last_success_is_per_source_and_waits_for_a_failed_one(tmp_path, monkeypatch):
    # Review B1: one failing source must not stop the other from moving forward, and the shared window
    # must reach back to the source that is furthest behind.
    from datetime import date
    from recallwatch import state
    monkeypatch.setattr(state, "STATE", tmp_path / "state.json")
    state.record_success(date(2026, 11, 1), ["a"], {"HC": True, "TC": True})
    state.record_success(date(2026, 12, 1), ["a", "b"], {"HC": True, "TC": False})
    assert state.last_success() == date(2026, 11, 1)            # TC still at its last good date
    assert state.known_items() == {"a", "b"}
    state.record_success(date(2026, 12, 8), [], {"HC": True, "TC": True})
    assert state.last_success() == date(2026, 12, 8)
    state.record_success(date(2026, 12, 9), [], {"HC": True, "New source": False})
    assert state.last_success() is None                         # a source that never succeeded: full window
    (tmp_path / "state.json").write_text('{"last_success": "2026-10-01", "items": []}')   # old file format
    assert state.last_success() == date(2026, 10, 1)
