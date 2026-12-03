"""LIVE test: runs the real receipt-reader agent (claude -p, uses your subscription) on the
fixture screenshots and scores it against tests/fixtures/receipts/expected.json.

    RECALLWATCH_LIVE=1 .venv/bin/python -m pytest tests/test_live_receipts.py -s
"""

import json
import os
import re
from pathlib import Path

import pytest
from rapidfuzz import fuzz

FX = Path(__file__).parent / "fixtures" / "receipts"
pytestmark = pytest.mark.skipif(os.environ.get("RECALLWATCH_LIVE") != "1",
                                reason="live agent test; set RECALLWATCH_LIVE=1 (uses your Claude subscription)")


def _norm(brand: str, product: str) -> str:
    s = f"{brand} {product}".lower().replace("’", "'")
    return re.sub(r"[^a-z0-9%. ]+", " ", s)


def test_receipt_reader_on_fixture_screenshots(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("RECALLWATCH_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RECALLWATCH_RECEIPTS_DIR", str(FX))
    import importlib
    from recallwatch import config, receipts, run
    importlib.reload(config)
    importlib.reload(receipts)
    importlib.reload(run)

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    staged = receipts.stage(run_dir, receipts.scan())
    assert len(staged) == 2
    result = run.read_receipts(run_dir, staged, log=lambda *_: None)
    assert receipts.pending_status(run_dir)["missing"] == []

    rows = json.loads((data_dir / "receipt_items.json").read_text())
    expected = json.loads((FX / "expected.json").read_text())
    report = []
    for day, exp in expected.items():
        if day.startswith("_"):
            continue
        got = [r for r in rows if r["purchased"] == day]
        got_names = [_norm(r["brand"], r["product"]) for r in got]
        hits = sum(any(fuzz.token_set_ratio(_norm(b, p), g) >= 85 for g in got_names) for b, p in exp["items"])
        recall = hits / len(exp["items"])
        report.append(f"{day}: {hits}/{len(exp['items'])} expected items, {len(got)} extracted, store={got[0]['store'] if got else None}")
        assert recall >= 0.9, report[-1]
        assert len(got) <= len(exp["items"]) + 2, report[-1]
        assert all(r["store"] and exp["store"].lower() in r["store"].lower() for r in got)
        for bad in exp["must_not_include"]:   # substituted-out originals
            # strict full-string similarity: "Go Bio Organic Chicken Bouillon Cubes" (the delivered
            # replacement) must not count as "Go Bio Organic Low Sodium Chicken Bouillon Cubes"
            assert not any(fuzz.ratio(_norm("", bad), g) >= 95 for g in got_names), bad
        for r in got:                         # no prices or other numbers that look like payment data
            assert "$" not in json.dumps(r)
    print("\n".join(report), f"\ncost ${result.get('total_cost_usd')}")
