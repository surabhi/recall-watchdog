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


def test_index_window_keeps_booster_seats_and_combined_seat_tire_categories():
    # Booster seats aren't in the Transport Canada CSVs; the index is their only source (review H1).
    cats = ["Booster Seat", "Booster Seat - Child Car Seat", "Child Car Seat", "Tire", "Car - Tire",
            "Chassis Cab - Light Truck & Van - Tire", "SUV", "Car - SUV", "Motorhome - RV Trailer", "Bus"]
    idx = [entry(str(n), "TC", cat=c) for n, c in enumerate(cats)]
    got = {e["Category"] for e in hc.select_window(idx, date(2026, 11, 1))}
    assert got == set(cats[:6])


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


# ---------- Transport Canada full-file cache (once per month) ----------

def _tc_transport(calls):
    import httpx
    csv_text = (FX / "tc_sample.csv").read_text(encoding="utf-8")

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=csv_text)
    return httpx.MockTransport(handler)


def test_full_tc_file_is_downloaded_once_per_month(tmp_path, monkeypatch):
    import httpx
    from recallwatch import config
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    (tmp_path / "tc_full_since_2026-09-04.json").write_text("[]")          # old-style cache file
    calls: list[str] = []
    with httpx.Client(transport=_tc_transport(calls)) as client:
        a = tc.fetch_rows(client, date(2026, 9, 4), date(2026, 12, 3), log=lambda *_: None)
        b = tc.fetch_rows(client, date(2026, 9, 10), date(2026, 12, 10), log=lambda *_: None)   # new item, another day
    full = [c for c in calls if c.endswith("vrdb_full_monthly.csv")]
    assert len(full) == 1                                                   # second window served from cache
    assert [p.name for p in tmp_path.glob("tc_full_*.json")] == ["tc_full_2026-12.json"]   # old file removed
    assert a and b


# ---------- many unreadable detail pages = failed source; summary-only recalls re-checked ----------

def test_many_unreadable_pages_mark_the_source_failed(tmp_path, monkeypatch):
    from recallwatch import pipeline, state
    from recallwatch.schemas import Recall, Watchlist

    def fake_hc(client, since, log, index=None):
        return [Recall(recall_id=f"HC-{n}", publisher="HC", group="consumer", title="t", url="u",
                       last_updated="2026-12-01", details_available=n >= 6) for n in range(10)]
    monkeypatch.setattr(hc, "fetch_index", lambda client: [])           # no network, no real cache (M5)
    monkeypatch.setattr(hc, "load_recalls", fake_hc)
    monkeypatch.setattr(tc, "load_recalls", lambda client, since, today, log, urls: [])
    meta = pipeline.prepare(tmp_path, Watchlist(), date(2026, 11, 1), date(2026, 12, 3), True, log=lambda *_: None)
    assert meta["sources_ok"]["Health Canada / CFIA"] is False and meta["details_unavailable"] == 6

    def few_failures(client, since, log, index=None):
        return [r.model_copy(update={"details_available": r.recall_id != "HC-0"}) for r in fake_hc(client, since, log)]
    monkeypatch.setattr(hc, "load_recalls", few_failures)
    meta = pipeline.prepare(tmp_path, Watchlist(), date(2026, 11, 1), date(2026, 12, 3), True, log=lambda *_: None)
    assert meta["sources_ok"]["Health Canada / CFIA"] is True
    pipeline.record_seen(tmp_path)
    seen = state.load_seen()
    assert "HC-0" not in seen["recalls"] and "HC-1" in seen["recalls"]   # summary-only recall will be matched again
    assert seen["summary_tries"] == {"HC-0": 1}

    # Review I3: the run folder keeps only the recalls this run can use (here: the one not yet checked).
    meta = pipeline.prepare(tmp_path, Watchlist(), date(2026, 11, 1), date(2026, 12, 3), True, log=lambda *_: None)
    import json
    assert meta["recall_count"] == 10 and meta["recalls_to_match"] == 1
    assert [r["recall_id"] for r in json.loads((tmp_path / "recalls.json").read_text())] == ["HC-0"]


def test_index_is_only_downloaded_again_when_it_changed(tmp_path, monkeypatch):
    # Review I4: a conditional GET returns 304 when the agency hasn't published a new index.
    import httpx
    from recallwatch import config
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    monkeypatch.setitem(config.settings()["fetch"], "index_max_age_hours", 0)
    seen_headers = []

    def handler(request):
        seen_headers.append(dict(request.headers))
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, json=[{"NID": "1"}], headers={"etag": '"v1"', "last-modified": "Wed, 02 Dec 2026 02:26:57 GMT"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert hc.fetch_index(client) == [{"NID": "1"}]
        assert hc.fetch_index(client) == [{"NID": "1"}]          # 304: served from the cache
    assert "if-none-match" not in seen_headers[0] and seen_headers[1]["if-none-match"] == '"v1"'
