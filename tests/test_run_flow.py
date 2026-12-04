"""End-to-end `recallwatch run` with the two claude -p calls replaced by fakes that save stages
directly (no Claude usage). Covers what the user sees across runs: always a report and a
summary line, matches that stay visible until dismissed, and failures that never look like
"no recalls"."""

import argparse
import itertools
import json
from datetime import date, datetime
from pathlib import Path

import pytest
from conftest import DRUG_QUOTE, FOOD_QUOTE, write_prepared_run

from recallwatch import config, main, pipeline, receipts, render, run, stages, state, watchlist

MATCHES = [
    {"item_id": "item-0", "recall_id": "HC-83033", "verdict": "likely", "evidence_quote": FOOD_QUOTE, "reason": "same"},
    {
        "item_id": "item-1",
        "recall_id": "HC-83023",
        "verdict": "check_label",
        "evidence_quote": DRUG_QUOTE,
        "reason": "lot",
    },
    {
        "item_id": "item-2",
        "recall_id": "HC-1",
        "verdict": "confirmed",
        "evidence_quote": "Dreamy brand baby crib",
        "reason": "same",
    },
]


def risk_for(r: stages.Run) -> dict:
    by_recall = {m.recall_id: m.id for m in r.matches.values()}
    sev = {"HC-83033": "medium", "HC-83023": "medium", "HC-1": "urgent"}
    return {
        "entries": [
            {"entry_id": f"e{n}", "match_ids": [mid], "severity": sev[rid], "severity_reason": "x"}
            for n, (rid, mid) in enumerate(sorted(by_recall.items()), 1)
        ],
        "worth_knowing": [],
    }


def report_for(risk: dict) -> dict:
    entries = []
    for e in risk["entries"]:
        entries.append(
            {
                "entry_id": e["entry_id"],
                "headline": f"Agent headline {e['entry_id']}",
                "whats_wrong": "x",
                "is_mine_affected": "Check the label.",
                "what_to_do_now": [config.MEDICINE_STEP, "Check the lot."],
                "remedy": "Not stated in the notice",
                "contact_phone": None,
                "contact_url": None,
            }
        )
    return {"entries": entries}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """Patches downloads and both claude -p calls, and records each run's summary line and report.
    Returns a dict of knobs and records."""
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    wl = write_prepared_run(tmp_path / "template")
    monkeypatch.setattr(watchlist, "watchlist_path", lambda: (tmp_path / "wl.yaml", True))
    monkeypatch.setattr(watchlist, "load", lambda path=None: wl.model_copy(deep=True))
    ticks = itertools.count()
    # A fixed "today" for the whole run, so date-based logic (pruning, windows, receipt expiry) gives the same
    # result whenever the tests run.
    monkeypatch.setattr(main, "date", type("FakeDate", (date,), {"today": classmethod(lambda cls: date(2026, 12, 3))}))
    monkeypatch.setattr(
        main, "datetime", type("FakeNow", (), {"now": staticmethod(lambda: datetime(2026, 12, 3, 9, 0, next(ticks)))})
    )  # a distinct run folder per run

    h = {
        "matches": MATCHES,
        "matcher_fails": False,
        "director": "ok",
        "notes": [],
        "nothing_new": False,
        "matcher_calls": 0,
    }

    def fake_prepare(run_dir, wl_, since, today, is_example, log=print):
        write_prepared_run(run_dir)
        meta = json.loads((run_dir / "meta.json").read_text())
        meta["sources_ok"] = {state.SOURCE: True}
        if h["nothing_new"]:
            meta["recalls_to_match"] = 0
        (run_dir / "meta.json").write_text(json.dumps(meta))
        return meta

    def fake_matcher(run_dir, log=print):
        h["matcher_calls"] += 1
        if h["matcher_fails"]:
            raise RuntimeError("agent run exceeded 25 minutes and was stopped")
        assert stages.save_stage(stages.Run(run_dir), "matches", {"matches": h["matches"]})["ok"]
        return {"total_cost_usd": 0.5, "num_turns": 3, "duration_ms": 1000}

    def fake_director(run_dir, meta, log=print):
        if h["director"] == "raise":
            raise RuntimeError("claude exited with code 1")
        r = stages.Run(run_dir)
        risk = risk_for(r)
        assert stages.save_stage(r, "risk", risk)["ok"]
        if h["director"] == "ok":
            assert stages.save_stage(r, "report", report_for(risk))["ok"], stages.save_stage(
                r, "report", report_for(risk)
            )
        return {"total_cost_usd": 0.1, "num_turns": 2, "duration_ms": 500}

    monkeypatch.setattr(pipeline, "prepare", fake_prepare)
    monkeypatch.setattr(run, "run_matcher", fake_matcher)
    monkeypatch.setattr(run, "run_agents", fake_director)
    real_headline = render.headline

    def recording_headline(run_dir, ctx=None):
        # Called right after the report is written, so the run's report is output/<run folder name>.md.
        message = real_headline(run_dir, ctx)
        h["notes"].append((message, config.OUTPUT_DIR / f"{run_dir.name}.md"))
        return message

    monkeypatch.setattr(render, "headline", recording_headline)
    return h


def go(no_receipts: bool = True, since=None) -> int:
    return main.cmd_run(argparse.Namespace(since=since, dry_run=False, no_receipts=no_receipts))


def test_success_writes_per_run_report_and_latest_records_state_and_summarizes(harness):
    assert go() == 0
    message, report = harness["notes"][-1]
    assert "Urgent recall" in message
    assert report.name == "2026-12-03_090000.md" and (report.parent / "latest.md").read_text() == report.read_text()
    assert "Agent headline" in report.read_text()
    assert state.last_success() is not None
    assert len(state.open_matches()) == 3


def test_reported_match_stays_visible_until_dismissed_and_reports_never_overwrite(harness):
    assert go() == 0
    first = harness["notes"][-1][1]
    assert go() == 0  # same matches again: already reported, not new
    second_msg, second = harness["notes"][-1]
    assert first != second and first.exists()  # the earlier report is kept
    text = second.read_text()
    assert "Still open (reported earlier)" in text and "No new recalls matched" in text
    assert "recallwatch dismiss HC-1 item-2" in text
    assert "3 still open" in second_msg and "Urgent" not in second_msg

    assert main.main(["dismiss", "HC-1"]) == 0
    assert go() == 0
    text = harness["notes"][-1][1].read_text()
    assert "HC-1" not in text.split("Still open")[1] and "2 still open" in harness["notes"][-1][0]
    assert main.main(["dismiss", "HC-nope"]) == 1


def test_matcher_failure_still_reports_but_records_nothing(harness):
    harness["matcher_fails"] = True
    assert go() == 1
    message, report = harness["notes"][-1]
    text = report.read_text()
    assert "couldn't finish this time" in text and "does NOT mean" in text
    assert "No new recalls matched" not in text
    assert "couldn't finish" in message
    assert state.last_success() is None and state.load()["checked"] == {}


def test_director_failure_shows_every_match_then_only_the_write_up_is_redone(harness):
    harness["director"] = "raise"
    assert go() == 1
    message, report = harness["notes"][-1]
    text = report.read_text()
    assert text.count("Written by code from the recall text") == 3
    assert "Dreamy brand baby crib" in text  # headline = recall title
    assert config.MEDICINE_STEP in text  # medicine rule holds in fallbacks too
    assert "Urgent recall" in message  # severity from the code floor (crib)
    # Review I2: the matcher's work is kept: recalls are checked, the matches wait for a write-up.
    st = state.load()
    assert state.open_matches() == {} and [v["written"] for v in st["reported"].values()] == [False] * 3
    assert "HC-83033" in st["checked"]

    harness.update(director="ok", nothing_new=True)  # next run: no new recalls at all
    assert go() == 0
    assert harness["matcher_calls"] == 1  # matching was not repeated
    text = harness["notes"][-1][1].read_text()
    assert text.count("Agent headline") == 3 and "Written by code" not in text
    assert [v["written"] for v in state.load()["reported"].values()] == [True] * 3
    assert len(state.open_matches()) == 3


def test_missing_report_stage_falls_back_with_agent_severity(harness):
    harness["director"] = "risk_only"
    assert go() == 1
    text = harness["notes"][-1][1].read_text()
    assert text.count("Written by code from the recall text") == 3
    assert "assistant couldn't finish writing some entries" in text


def test_stale_report_is_detected(run_dir):
    r = stages.Run(run_dir)
    assert stages.save_stage(r, "matches", {"matches": MATCHES})["ok"]
    pipeline.finish_matching(run_dir)
    r = stages.Run(run_dir)
    risk = risk_for(r)
    assert stages.save_stage(r, "risk", risk)["ok"]
    assert stages.save_stage(r, "report", report_for(risk))["ok"]
    assert stages.validate_stage(r, "report")["ok"]
    risk["entries"][0]["entry_id"] = "e9"  # e.g. the director re-ran the risk step
    (run_dir / "risk.json").write_text(json.dumps(risk))  # risk saved again after the report
    assert not stages.validate_stage(r, "report")["ok"]


def test_failed_source_still_saves_what_was_checked_but_holds_its_window(harness, monkeypatch):
    # Review B1: what was checked is recorded (not reported as new on every run); only the window waits.
    real = pipeline.prepare

    def source_down(run_dir, *a, **kw):
        meta = real(run_dir, *a, **kw)
        meta["sources_ok"][state.SOURCE] = False
        (run_dir / "meta.json").write_text(json.dumps(meta))  # prepare writes meta.json; later steps re-read it
        return meta

    monkeypatch.setattr(pipeline, "prepare", source_down)
    assert go() == 0
    assert "Transport Canada couldn't be checked" in harness["notes"][-1][1].read_text()
    assert state.last_success() is None  # never fully succeeded: full window next run
    assert len(state.open_matches()) == 3 and len(state.load()["checked"]) == 3
    assert go() == 0
    assert "No new recalls matched" in harness["notes"][-1][1].read_text()  # not re-reported as new


def test_old_run_folders_are_pruned_after_a_run(harness):
    # Review I7: pruning runs automatically.
    old = config.RUNS_DIR / "2020-01-01_120000"
    (old / "receipts").mkdir(parents=True)
    assert go() == 0
    assert not old.exists() and (config.RUNS_DIR / "2026-12-03_090000").exists()


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8cfc0f01f0005000201a5d5a1a40000000049454e44ae426082"
)


def test_receipt_images_are_deleted_after_reading_and_reader_skipped_when_nothing_staged(
    harness, tmp_path, monkeypatch
):
    inbox = tmp_path / "inbox"
    (inbox / "2026-11-20").mkdir(parents=True)
    (inbox / "2026-11-20" / "a.png").write_bytes(PNG)
    monkeypatch.setattr(receipts, "folder", lambda: inbox)
    seen_during_read = []

    def fake_reader(run_dir, staged, log=print):
        seen_during_read.append(all(Path(p).exists() for s in staged for p in s["paths"]))
        receipts.save(
            run_dir,
            staged[0]["receipt_id"],
            {"is_receipt": True, "items": [{"category": "food", "brand": "PC", "product": "Graham Cookies"}]},
        )
        return {}

    monkeypatch.setattr(run, "read_receipts", fake_reader)
    assert go(no_receipts=False) == 0
    run_dir = config.RUNS_DIR / "2026-12-03_090000"
    assert seen_during_read == [True] and not (run_dir / "receipts").exists()

    (inbox / "2026-11-27").mkdir()
    (inbox / "2026-11-27" / "b.heic").write_bytes(b"x")  # conversion will fail
    monkeypatch.setattr(
        receipts.subprocess, "run", lambda *a, **k: __import__("subprocess").CompletedProcess(a, 1, "", "bad")
    )
    assert go(no_receipts=False) == 0
    assert seen_during_read == [True]  # reader not started for nothing


def test_since_run_records_nothing(harness):
    # Review L2/O1: --since is a debugging run; recording it could skip days it never downloaded.
    from datetime import date

    assert go(since=date(2026, 12, 1)) == 0
    assert state.load()["checked"] == {} and state.last_success() is None and state.open_matches() == {}
