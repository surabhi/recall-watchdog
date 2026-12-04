"""The recall-matcher's input (compact catalog + prompt) and its locked-down `claude -p` command."""

import json
from pathlib import Path

from recallwatch import catalog, run, severity, stages, watchlist
from recallwatch.schemas import Household, Item, Product, Recall, VehicleRow, Watchlist

FX = Path(__file__).parent / "fixtures"
REAL_FOOD = [
    severity.apply(Recall.model_validate(r))
    for r in json.loads((FX / "recalls_food_2026-09-04_to_12-03.json").read_text())
]
EXPECTED = json.loads((FX / "receipts" / "expected.json").read_text())


def receipt_items() -> list[Item]:
    out = []
    for day, exp in EXPECTED.items():
        if day.startswith("_"):
            continue
        for brand, product in exp["items"]:
            it = Item(category="food", brand=brand, product=product, source="receipt", purchased=day)
            it.item_id = watchlist._item_id(it)
            out.append(it)
    return out


def test_real_90_day_food_catalog_is_small_and_keeps_codes():
    text = catalog.build_catalog(REAL_FOOD)
    lines = [json.loads(line) for line in text.splitlines()]
    assert len(lines) == len(REAL_FOOD) == 65
    assert len(text) < 60_000  # ~15k tokens for 65 food recalls
    pc = next(d for d in lines if d["recall_id"] == "HC-83033")
    assert pc["products"][0]["upcs"] == ["0 60383 02484 0"] and pc["products"][0]["codes"]


def test_every_catalog_value_passes_the_word_for_word_quote_check(tmp_path):
    # A quote the matcher copies from its catalog must never be rejected by _save_matches.
    (tmp_path / "recalls.json").write_text(json.dumps([r.model_dump() for r in REAL_FOOD]))
    (tmp_path / "watchlist.json").write_text(Watchlist().model_dump_json())
    r = stages.Run(tmp_path)
    for rec in REAL_FOOD:
        d = catalog.compact_recall(rec)
        values = [d["title"], *d.get("brands", [])]
        for p in d.get("products", []):
            values += [v for v in p.values() if isinstance(v, str)] + [
                x for v in p.values() if isinstance(v, list) for x in v
            ]
        src = r.quote_source(rec)
        for v in values:
            assert stages._norm_ws(v).strip(" .\"'") in src, (rec.recall_id, v)


def test_compact_recall_caps_long_product_lists_and_groups_vehicle_years():
    r = Recall(
        recall_id="HC-1",
        publisher="HC",
        group="consumer",
        title="t",
        url="u",
        products=[Product(name=f"p{n}") for n in range(40)],
    )
    d = catalog.compact_recall(r)
    assert len(d["products"]) == catalog.MAX_PRODUCTS and d["more_products"] == 40 - catalog.MAX_PRODUCTS
    # A Transport Canada page gives the same rows as products, vehicles and affected text: sent once.
    v = Recall(
        recall_id="HC-2",
        publisher="TC",
        group="vehicles",
        title="t",
        url="u",
        products=[Product(brand="HONDA", name="CR-V", models=["CR-V"], codes=["2020", "2021"])],
        affected_text="2021 | HONDA | CR-V, 2020 | HONDA | CR-V",
        vehicles=[VehicleRow(make="HONDA", model="CR-V", year=y) for y in (2021, 2020, 2021)],
    )
    d = catalog.compact_recall(v)
    assert d["vehicles"] == {"HONDA CR-V": [2020, 2021]} and "products" not in d and "affected_text" not in d


def test_index_only_recall_is_marked_and_keeps_affected_text():
    r = Recall(
        recall_id="HC-9",
        publisher="CFIA",
        group="food",
        title="X cheese",
        url="u",
        affected_text="a" * 1000,
        details_available=False,
    )
    d = catalog.compact_recall(r)
    assert d["details_available"] is False and len(d["affected_text"]) == catalog.AFFECTED_EXCERPT


def test_prompt_has_every_item_and_recall():
    items = receipt_items()
    wl = Watchlist(household=Household(province="ON"), items=items)
    text = catalog.build_catalog(REAL_FOOD)
    prompt = catalog.build_prompt(wl, text, len(REAL_FOOD))
    assert all(i.item_id in prompt for i in items)
    assert all(r.recall_id in prompt for r in REAL_FOOD)
    assert "province: ON" in prompt and f"## Recalls ({len(REAL_FOOD)}" in prompt


def test_matcher_command_is_locked_down(tmp_path):
    cmd = run.build_command(
        None,
        tmp_path / "mcp.json",
        agent="recall-matcher",
        allowed=run.MATCHER_ALLOWED,
        denied=run.DENIED + ["Agent", "Task"],
    )
    assert cmd[:3] == ["claude", "-p", "--agent"]  # prompt comes from stdin
    allowed = cmd[cmd.index("--allowedTools") + 1 : cmd.index("--disallowedTools")]
    denied = cmd[cmd.index("--disallowedTools") + 1 : cmd.index("--max-budget-usd")]
    assert allowed == ["mcp__recallwatch__recall_details", "mcp__recallwatch__save_stage"]
    assert {"Bash", "Write", "Edit", "Read", "WebFetch", "WebSearch", "Agent", "Task"} <= set(denied)
    assert "--strict-mcp-config" in cmd and "dontAsk" in cmd


def test_matcher_agent_definition_has_only_its_two_tools():
    text = (Path(__file__).parents[1] / ".claude" / "agents" / "recall-matcher.md").read_text()
    tools_line = next(line for line in text.splitlines() if line.startswith("tools:"))
    assert tools_line == "tools: mcp__recallwatch__recall_details, mcp__recallwatch__save_stage"


def test_oversized_catalog_is_refused_before_calling_claude(tmp_path, monkeypatch):
    (tmp_path / "catalog.jsonl").write_text("x" * 50)
    monkeypatch.setattr(catalog, "MAX_CATALOG_CHARS", 10)
    try:
        run.run_matcher(tmp_path)
    except RuntimeError as exc:
        assert "first_run_days" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


def test_prompt_lists_watched_categories_and_catalog_has_floor_and_category():
    wl = Watchlist(watch_categories=["car seats", "toys"], items=receipt_items()[:1])
    prompt = catalog.build_prompt(wl, "", 0)
    assert '## Watched categories\n"car seats", "toys"' in prompt
    assert "none (save an empty worth_knowing list)" in catalog.build_prompt(Watchlist(), "", 0)
    d = catalog.compact_recall(REAL_FOOD[0])
    assert d["floor"] in ("urgent", "high", "medium") and d["category"]
