"""Hardening: near misses shown, receipt image handling and log redaction, the trace hook, the MCP run
cache, atomic state and the run lock, agent tool lists and models, and `clean`."""

import io
import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from conftest import FOOD_QUOTE

from recallwatch import config, mcp_server, pipeline, receipts, render, run, stages, state, trace_hook

ROOT = Path(__file__).parents[1]
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8cfc0f01f0005000201a5d5a1a40000000049454e44ae426082"
)


# ---------- near misses are validated and shown ----------


def test_ruled_out_near_misses_are_validated_and_shown_collapsed(run_dir):
    r = stages.Run(run_dir)
    match = {
        "item_id": "item-0",
        "recall_id": "HC-83033",
        "verdict": "likely",
        "evidence_quote": FOOD_QUOTE,
        "reason": "same",
    }
    bad = stages.save_stage(
        r,
        "matches",
        {
            "matches": [match],
            "ruled_out": [
                {"item_id": "item-0", "recall_id": "HC-83033", "reason": "also a match?"},  # in both lists
                {"item_id": "item-9", "recall_id": "HC-1", "reason": "unknown item"},
            ],
        },
    )
    errs = " ".join(bad["errors"])
    assert "keep it in one list" in errs and "unknown item_id or recall_id" in errs
    ok = stages.save_stage(
        r,
        "matches",
        {
            "matches": [match],
            "ruled_out": [{"item_id": "item-1", "recall_id": "HC-1", "reason": "A crib, not senna tablets."}],
        },
    )
    assert ok["ok"] and ok["ruled_out"] == 1
    pipeline.finish_matching(run_dir)
    md = render.render(run_dir)
    assert "Looked at and ruled out (1)" in md and "A crib, not senna tablets." in md


# ---------- receipt images: conversion failures, redaction, trace privacy ----------


def test_failed_heic_conversion_is_logged_and_nothing_is_staged(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox" / "2026-11-20"
    inbox.mkdir(parents=True)
    (inbox / "a.heic").write_bytes(b"not really heic")
    monkeypatch.setattr(receipts, "folder", lambda: tmp_path / "inbox")
    monkeypatch.setattr(
        receipts.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "unsupported format")
    )
    lines: list[str] = []
    staged = receipts.stage(tmp_path / "run", receipts.scan(), log=lines.append)
    assert staged == []
    assert any("couldn't convert a.heic" in line for line in lines)
    assert any("tried again next run" in line for line in lines)


def test_stream_log_redacts_images_and_receipt_payloads():
    event = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "content": [{"type": "image", "source": {"type": "base64", "data": "iVBORw0KGgo" * 1000}}],
                }
            ]
        },
    }
    call = {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "name": "mcp__recallwatch__save_receipt",
                    "input": {"receipt_id": "abc", "data": '{"items": []}'},
                }
            ]
        },
    }
    out = json.dumps(run._redact(event)) + json.dumps(run._redact(call))
    assert "iVBORw0KGgo" not in out and "[removed]" in out
    assert '"receipt_id": "abc"' in out and "items" not in out


def test_trace_hook_does_not_log_receipt_payloads(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALLWATCH_RUN_DIR", str(tmp_path))
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "hook_event_name": "SubagentStop",
                    "tool_name": "mcp__recallwatch__save_receipt",
                    "tool_input": {"receipt_id": "abc", "data": '{"customer_name": "X"}'},
                }
            )
        ),
    )
    trace_hook.main()
    line = (tmp_path / "trace.jsonl").read_text()
    assert "customer_name" not in line and "not logged" in line


def test_trace_hook_command_skips_python_outside_a_run():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    assert list(settings["hooks"]) == ["SubagentStop"]  # review I5: no Python start-up per tool call
    commands = [h["command"] for hooks in settings["hooks"].values() for entry in hooks for h in entry["hooks"]]
    assert commands and all(c.startswith('[ -z "$RECALLWATCH_RUN_DIR" ] ||') for c in commands)
    env = {k: v for k, v in os.environ.items() if k != "RECALLWATCH_RUN_DIR"}
    done = subprocess.run(
        ["sh", "-c", commands[0]], env={**env, "CLAUDE_PROJECT_DIR": "/nonexistent"}, capture_output=True
    )
    assert done.returncode == 0  # nothing started, no error, even without a .venv


# ---------- MCP server caches the run ----------


def test_mcp_server_loads_the_run_once(run_dir, monkeypatch):
    monkeypatch.setenv("RECALLWATCH_RUN_DIR", str(run_dir))
    monkeypatch.setattr(mcp_server, "_RUN", None)
    first = mcp_server._run()
    assert mcp_server._run() is first and first.dir == run_dir


# ---------- atomic writes and the run lock ----------


def test_write_atomic_leaves_no_temp_file(tmp_path):
    target = tmp_path / "x" / "state.json"
    state.write_atomic(target, "{}")
    assert target.read_text() == "{}" and [p.name for p in target.parent.iterdir()] == ["state.json"]


def test_run_lock_blocks_a_second_run_and_survives_crashed_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "LOCK", tmp_path / "run.lock")
    with state.RunLock():
        assert (tmp_path / "run.lock").read_text() == str(os.getpid())
        with pytest.raises(SystemExit, match="in progress"):
            state.RunLock().__enter__()
        with pytest.raises(SystemExit, match="in progress"):
            state.dismiss("HC-1")  # dismiss waits for the run (review L3)
    for leftover in ("99999999", ""):  # a dead pid, or a crash before writing it (B4)
        (tmp_path / "run.lock").write_text(leftover)
        with state.RunLock():
            assert (tmp_path / "run.lock").read_text() == str(os.getpid())


# ---------- agent permissions and models, cleanup ----------


def test_director_session_allows_exactly_its_agents_tools():
    tools = set()
    for name in ("recall-director", "risk-analyst", "action-writer"):
        text = (ROOT / ".claude" / "agents" / f"{name}.md").read_text()
        tools |= {
            t.strip() for t in next(line for line in text.splitlines() if line.startswith("tools:"))[6:].split(",")
        }
    assert set(run.ALLOWED) == tools
    assert not any("*" in t for t in run.ALLOWED)


def test_model_comes_from_agent_frontmatter():
    for name in ("recall-matcher", "recall-director", "receipt-reader"):
        cmd = run.build_command("hi", Path("mcp.json"), agent=name)
        assert cmd[cmd.index("--model") + 1] == run.agent_model(name) == "sonnet"
    assert "model" not in config.settings()["agents"]


def test_clean_removes_old_runs_and_pages_only(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    for name in ("2026-01-01_120000", "2026-11-30_120000", "notes"):
        (tmp_path / "runs" / name).mkdir(parents=True)
    pages = tmp_path / "cache" / "hc_pages"
    pages.mkdir(parents=True)
    (pages / "old.html").write_text("x")
    os.utime(pages / "old.html", (0, 0))
    (pages / "new.html").write_text("x")
    assert pipeline.clean(180, today=date(2026, 12, 3)) == (1, 1)
    assert sorted(p.name for p in (tmp_path / "runs").iterdir()) == ["2026-11-30_120000", "notes"]
    assert [p.name for p in pages.iterdir()] == ["new.html"]


def test_receipt_hashes_are_cached_by_size_and_mtime(tmp_path, monkeypatch):
    # Review I6: an unchanged screenshot isn't read and hashed again.
    inbox = tmp_path / "inbox" / "2026-11-20"
    inbox.mkdir(parents=True)
    (inbox / "a.png").write_bytes(PNG)
    monkeypatch.setattr(receipts, "folder", lambda: tmp_path / "inbox")
    monkeypatch.setattr(receipts, "HASHES", tmp_path / "hashes.json")
    first = receipts.purchases()[0]["receipt_id"]
    cache = json.loads((tmp_path / "hashes.json").read_text())
    ((key, (size, mtime, _)),) = cache.items()
    (tmp_path / "hashes.json").write_text(json.dumps({key: [size, mtime, "0" * 40]}))
    assert receipts.purchases()[0]["receipt_id"] != first  # the cached hash was used, not the file
    os.utime(inbox / "a.png", ns=(1, 1))  # touched: hashed again
    assert receipts.purchases()[0]["receipt_id"] == first


def test_recallwatch_home_moves_data_runs_and_output_together(tmp_path):
    # Review B5: an experiment pointed at another home can't write the real runs/ or output/latest.md.
    code = "from recallwatch import config; print(config.DATA_DIR, config.RUNS_DIR, config.OUTPUT_DIR)"
    env = {k: v for k, v in os.environ.items() if not k.startswith("RECALLWATCH_")}
    out = subprocess.run(
        [sys.executable, "-c", code],
        env={**env, "RECALLWATCH_HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out == [str(tmp_path / "data"), str(tmp_path / "runs"), str(tmp_path / "output")]


def test_tests_cannot_reach_the_network_or_the_real_folders():
    # Review M5: the shared fixture blocks real HTTP and redirects every folder a run writes.
    import httpx

    with pytest.raises(RuntimeError, match="must not use the network"):
        httpx.get("https://recalls-rappels.canada.ca/")
    for folder in (config.CACHE_DIR, config.RUNS_DIR, config.OUTPUT_DIR, state.STATE):
        assert not str(folder).startswith(str(ROOT / "data")) and "pytest" in str(folder), folder


def test_a_partly_unreadable_purchase_is_not_staged_so_it_is_retried(tmp_path, monkeypatch):
    # Review M2: one failed HEIC conversion used to let the rest be saved and the folder marked done.
    inbox = tmp_path / "inbox" / "2026-11-20"
    inbox.mkdir(parents=True)
    (inbox / "a.png").write_bytes(PNG)
    (inbox / "b.heic").write_bytes(b"not really heic")
    monkeypatch.setattr(receipts, "folder", lambda: tmp_path / "inbox")
    monkeypatch.setattr(
        receipts.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "unsupported format")
    )
    lines: list[str] = []
    assert receipts.stage(tmp_path / "run", receipts.scan(), log=lines.append) == []
    assert not (tmp_path / "run" / "receipts").exists() or not any((tmp_path / "run" / "receipts").iterdir())
    assert receipts.scan() and any("tried again next run" in line for line in lines)


def test_agents_load_only_project_settings():
    # Review M7: the user's own hooks, permissions and instructions must not reach the headless agents.
    for agent in ("recall-matcher", "recall-director", "receipt-reader"):
        cmd = run.build_command("hi", Path("mcp.json"), agent=agent)
        assert cmd[cmd.index("--setting-sources") + 1] == "project"


# ---------- nothing personal can be committed ----------

PERSONAL = [
    "config/watchlist.yaml",
    "receipts/2026-11-20/IMG_0001.PNG",
    "data/state.json",
    "data/receipt_items.json",
    "runs/2026-12-03_120000/stream.jsonl",
    "output/latest.md",
    ".env",
    ".claude/settings.local.json",
]
SHARED = ["config/watchlist.example.yaml", "tests/fixtures/receipts/2026-11-22/1.png", ".claude/settings.json"]


def test_personal_files_are_git_ignored_and_shared_ones_are_not():
    # A broken .gitignore (e.g. a comment on the same line as a pattern) would let household data be committed.
    if not (ROOT / ".git").exists() or shutil.which("git") is None:
        pytest.skip("not a git checkout")
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", *PERSONAL, *SHARED], cwd=ROOT, capture_output=True, text=True
    ).stdout.split()
    assert sorted(ignored) == sorted(PERSONAL)
