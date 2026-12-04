from datetime import date
from pathlib import Path

from recallwatch import severity
from recallwatch.sources import hc

FX = Path(__file__).parent / "fixtures"


def entry(nid, org, cat="", cls="", url="https://recalls-rappels.canada.ca/en/alert-recall/x", title="t"):
    return {
        "NID": nid,
        "Title": title,
        "URL": url,
        "Organization": org,
        "Product": "",
        "Issue": "",
        "What you should do": "",
        "Category": cat,
        "Recall class": cls,
        "Last updated": "2026-12-01",
        "Archived": "0",
    }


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
    r = hc.parse_detail(
        page("hc_carseat_82565.html"),
        entry("82565", "TC", cat="Child Car Seat", title="Transport Canada Recall - 2026399 - BRITAX"),
    )
    assert r.group == "vehicles"
    names = {p.name for p in r.products}
    assert "B-SAFE GEN2" in names
    assert any(v.model == "B-SAFE GEN2" and v.year == 2022 for v in r.vehicles)
    assert any("888-427-4829" in p for p in r.phones)


def test_index_window_keeps_every_agency_including_transport_canada_vehicles():
    # Review O11: vehicles come from the index too (no Transport Canada CSV).
    idx = [
        entry("1", "CFIA"),
        entry("2", "TC", cat="SUV"),
        entry("3", "TC", cat="Booster Seat - Child Car Seat"),
        {**entry("4", "CFIA"), "Last updated": "2020-01-01"},
        {**entry("5", "TC"), "Last updated": ""},
    ]
    got = [e["NID"] for e in hc.select_window(idx, date(2026, 11, 1))]
    assert got == ["1", "2", "3"]


def test_vehicle_page_becomes_make_model_year_rows():
    # Real page (2026-12-03). The same 23 rows came from the Transport Canada CSV.
    r = severity.apply(
        hc.parse_detail(
            page("hc_vehicle_83027.html"),
            entry(
                "83027", "TC", cat="SUV - Light Truck & Van - Car", title="Transport Canada Recall - 2026556 - TOYOTA"
            ),
        )
    )
    assert r.group == "vehicles" and r.publisher == "TC" and len(r.vehicles) == 23
    assert any(v.make == "TOYOTA" and v.model == "COROLLA" and v.year == 2003 for v in r.vehicles)
    assert "airbag" in r.issue and r.severity_floor == "high"


def test_pipe_list_keeps_a_model_name_with_a_comma():
    # Review L16: split only where the next "YEAR |" starts.
    prods = hc._parse_pipe_list(
        "2020 | BRITAX | B-SAFE 35, ELITE, 2021.0 | BRITAX | B-SAFE 35, ELITE, 2021 | GRACO | 4EVER"
    )
    assert [(p.name, p.codes) for p in prods] == [("B-SAFE 35, ELITE", ["2020", "2021"]), ("4EVER", ["2021"])]


def test_index_only_fallback_keeps_recall():
    r = hc.from_index_only(entry("9", "CFIA", cls="Class 1", title="X brand cheese recalled"))
    assert r.details_available is False and r.official_class == "Class 1"


# ---------- many unreadable detail pages = failed source; summary-only recalls re-checked ----------


def test_many_unreadable_pages_mark_the_source_failed(tmp_path, monkeypatch):
    from recallwatch import pipeline, state
    from recallwatch.schemas import Recall, Watchlist

    def fake_hc(client, since, log, index=None):
        return [
            Recall(
                recall_id=f"HC-{n}",
                publisher="HC",
                group="consumer",
                title="t",
                url="u",
                last_updated="2026-12-01",
                details_available=n >= 6,
            )
            for n in range(10)
        ]

    monkeypatch.setattr(hc, "fetch_index", lambda client: [])  # no network, no real cache (M5)
    monkeypatch.setattr(hc, "load_recalls", fake_hc)
    meta = pipeline.prepare(tmp_path, Watchlist(), date(2026, 11, 1), date(2026, 12, 3), True, log=lambda *_: None)
    assert meta["sources_ok"][state.SOURCE] is False and meta["details_unavailable"] == 6

    def few_failures(client, since, log, index=None):
        return [r.model_copy(update={"details_available": r.recall_id != "HC-0"}) for r in fake_hc(client, since, log)]

    monkeypatch.setattr(hc, "load_recalls", few_failures)
    meta = pipeline.prepare(tmp_path, Watchlist(), date(2026, 11, 1), date(2026, 12, 3), True, log=lambda *_: None)
    assert meta["sources_ok"][state.SOURCE] is True
    pipeline.record(tmp_path, True, {"entries": []})
    st = state.load()
    assert "HC-0" not in st["checked"] and "HC-1" in st["checked"]  # summary-only recall will be matched again
    assert st["summary_tries"] == {"HC-0": 1}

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
        return httpx.Response(
            200, json=[{"NID": "1"}], headers={"etag": '"v1"', "last-modified": "Wed, 02 Dec 2026 02:26:57 GMT"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert hc.fetch_index(client) == [{"NID": "1"}]
        assert hc.fetch_index(client) == [{"NID": "1"}]  # 304: served from the cache
    assert "if-none-match" not in seen_headers[0] and seen_headers[1]["if-none-match"] == '"v1"'
