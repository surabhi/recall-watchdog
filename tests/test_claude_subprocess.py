"""run._run_claude against a fake `claude` program on PATH (no Claude usage): prompt through stdin,
timeout on a silent hang, no deadlock on a flood of stderr, and error results."""

import copy
import json
import os
import stat
import sys
import time

import pytest

from recallwatch import config, run

RESULT = json.dumps({"type": "result", "total_cost_usd": 0.01, "num_turns": 1, "duration_ms": 5})


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """Install a fake `claude` whose body is the given Python code; returns the run folder."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = copy.deepcopy(config.settings())
    settings["agents"]["timeout_minutes"] = 2 / 60          # 2 seconds
    monkeypatch.setattr(config, "settings", lambda: settings)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def install(body: str):
        script = bin_dir / "claude"
        script.write_text(f"#!{sys.executable}\nimport sys, time, json\n{body}\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return run_dir
    return install


def test_prompt_goes_through_stdin_and_result_is_returned(fake_claude):
    run_dir = fake_claude(f"data = sys.stdin.read()\nopen(sys.argv[0] + '.got', 'w').write(data)\nprint({RESULT!r})")
    big = "x" * 300_000                                     # bigger than a pipe buffer
    result = run._run_claude(run_dir, ["claude", "-p"], "s.jsonl", lambda *_: None, stdin_text=big)
    assert result["total_cost_usd"] == 0.01
    got = (run_dir.parent / "bin" / "claude.got").read_text()
    assert got == big
    assert not (run_dir / "s.jsonl.stderr.txt").exists()   # empty stderr file is removed


def test_silent_hang_is_killed_by_the_watchdog(fake_claude):
    run_dir = fake_claude("time.sleep(60)")
    start = time.time()
    with pytest.raises(RuntimeError, match="was stopped"):
        run._run_claude(run_dir, ["claude", "-p", "hi"], "s.jsonl", lambda *_: None)
    assert time.time() - start < 15


def test_large_stderr_does_not_deadlock(fake_claude):
    run_dir = fake_claude(f"sys.stderr.write('e' * 500_000)\nsys.stderr.flush()\nprint({RESULT!r})")
    result = run._run_claude(run_dir, ["claude", "-p", "hi"], "s.jsonl", lambda *_: None)
    assert result["num_turns"] == 1
    assert len((run_dir / "s.jsonl.stderr.txt").read_text()) == 500_000


def test_exit_without_result_raises_with_stderr(fake_claude):
    run_dir = fake_claude("sys.stderr.write('not logged in')\nsys.exit(2)")
    with pytest.raises(RuntimeError, match="code 2: not logged in"):
        run._run_claude(run_dir, ["claude", "-p", "hi"], "s.jsonl", lambda *_: None)


def test_error_result_is_logged_not_raised(fake_claude):
    err = json.dumps({"type": "result", "is_error": True, "subtype": "error_max_budget_usd"})
    run_dir = fake_claude(f"print({err!r})\nsys.exit(1)")
    lines: list[str] = []
    result = run._run_claude(run_dir, ["claude", "-p", "hi"], "s.jsonl", lines.append)
    assert result["is_error"] and any("error_max_budget_usd" in line for line in lines)
