from datetime import date
from pathlib import Path

from recallwatch.sources import hc, tc

FX = Path(__file__).parent / "fixtures"


def entry(nid, org, cat="", cls="", url="https://recalls-rappels.canada.ca/en/alert-recall/x", title="t"):
    return {"NID": nid, "Title": title, "URL": url, "Organization": org, "Product": "", "Issue": "",
            "What you should do": "", "Category": cat, "Recall class": cls, "Last updated": "2026-12-01",
            "Archived": "0"}


def page(name):
    return (FX / name).read_text(encoding="utf-8")


def test_food_page_parses_table_upc_codes_provinces():
    r = hc.parse_detail(page("hc_food_83033.html"), entry("83033", "CFIA", cls="Class 3"))
    assert r.group == "food" and r.publisher == "CFIA"
    assert r.official_class == "Class 3"
    p = r.products[0]
    assert p.brand == "President's Choice"
    assert "0 60383 02484 0" in p.upcs
    assert any("67M1" in c for c in p.codes)
    assert "Ontario" in r.provinces and "Quebec" in r.provinces
    assert r.published == "2026-12-01"
    assert "Do not use" in r.what_to_do


def test_drug_page_lot_and_type():
    r = hc.parse_detail(page("hc_drug_83023.html"), entry("83023", "Drugs and health products", cls="Type III"))
    assert r.group == "health"
    assert r.official_class == "Type III"
    assert any("2A02B6006" in c for p in r.products for c in p.codes)
    assert "healthcare provider" in r.what_to_do


def test_consumer_page_phone_and_upcs_in_text():
    r = hc.parse_detail(page("hc_consumer_83015.html"), entry("83015", "Consumer product safety"))
    assert r.group == "consumer"
    assert any("833-425-2377" in p for p in r.phones)
    assert "056438910008" in r.affected_text.replace(" ", "")


def test_car_seat_page_becomes_vehicle_rows():
    r = hc.parse_detail(page("hc_carseat_82565.html"), entry("82565", "TC", cat="Child Car Seat",
                                                            title="Transport Canada Recall - 2026399 - BRITAX"))
    assert r.group == "vehicles"
    names = {p.name for p in r.products}
    assert "B-SAFE GEN2" in names
    assert any(v.model == "B-SAFE GEN2" and v.year == 2022 for v in r.vehicles)
    assert any("888-427-4829" in p for p in r.phones)


def test_index_window_skips_old_and_tc_vehicles():
    idx = [entry("1", "CFIA"), entry("2", "TC", cat="SUV"), entry("3", "TC", cat="Child Car Seat"),
           {**entry("4", "CFIA"), "Last updated": "2020-01-01"}]
    got = [e["NID"] for e in hc.select_window(idx, date(2026, 11, 1))]
    assert got == ["1", "3"]


def test_index_only_fallback_keeps_recall():
    r = hc.from_index_only(entry("9", "CFIA", cls="Class 1", title="X brand cheese recalled"))
    assert r.details_available is False and r.official_class == "Class 1"


def test_tc_csv_groups_rows_into_recalls():
    rows = tc.rows_from_csv_text((FX / "tc_sample.csv").read_text(encoding="utf-8"), date(2000, 1, 1))
    recalls = tc.to_recalls(rows)
    assert len(recalls) == 2
    r = recalls[0]
    assert r.group == "vehicles" and r.recall_id.startswith("TC-")
    assert r.vehicles and all(v.make for v in r.vehicles)
    assert "Issue" in r.issue
