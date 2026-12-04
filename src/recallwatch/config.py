"""Paths, URLs, safety constants and settings shared by the CLI, the MCP server process and the tests.

Every folder the agent touches (config/, data/, runs/, output/, templates/, prompts/) is derived from ROOT,
and RECALLWATCH_ROOT / RECALLWATCH_HOME / RECALLWATCH_DATA_DIR / RECALLWATCH_RUN_DIR let the separate MCP server process
and the tests point at the same (or a temporary) tree. Tunables live in config/pipeline.toml (settings()).
"""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

# WHAT: Project root, overridable with RECALLWATCH_ROOT.
# WHY:  The MCP server runs as a separate process started by `claude -p`; run.write_mcp_config passes
#       the root through the environment so the server finds the same config/, templates/ and prompts/.
# REVIEW(L12): parents[2] is the repo only for an editable install (pip install -e).
ROOT = Path(os.environ.get("RECALLWATCH_ROOT", Path(__file__).resolve().parents[2]))
CONFIG_DIR = ROOT / "config"      # pipeline.toml, url_allowlist.txt, the watchlist files
# WHAT: Where everything a run writes lives: data/ (state, receipt items, download cache), runs/ and
#       output/. RECALLWATCH_HOME moves all three together (default: the project root).
# WHY:  A test or experiment pointed at another home can't touch the user's real state, run folders or
#       output/latest.md (review B5: moving only data/ left experiments writing the real reports).
#       RECALLWATCH_DATA_DIR still overrides data/ alone (the MCP server receives it from run.py).
HOME = Path(os.environ.get("RECALLWATCH_HOME", ROOT))
DATA_DIR = Path(os.environ.get("RECALLWATCH_DATA_DIR", HOME / "data"))
CACHE_DIR = DATA_DIR / "cache"
RUNS_DIR = HOME / "runs"          # one folder per run: inputs, every agent stage, traces (auditable/replayable)
OUTPUT_DIR = HOME / "output"      # the Markdown reports the user reads
TEMPLATES_DIR = ROOT / "templates"   # report.md.j2 (rendered by code, not an agent)
PROMPTS_DIR = ROOT / "prompts"       # the director's runbook

# WHAT: The user's private watchlist, and the committed example used when it doesn't exist yet.
# WHY:  The real watchlist is gitignored (privacy); the example lets a fresh clone run end-to-end.
WATCHLIST = CONFIG_DIR / "watchlist.yaml"
WATCHLIST_EXAMPLE = CONFIG_DIR / "watchlist.example.yaml"

# WHAT: HTTP User-Agent for government downloads.
# WHY:  Polite identification without leaking anything about the user (privacy-by-design goal).
# Generic: never put a personal email address here.
USER_AGENT = "recall-watchdog/0.1 (open-source household recall checker)"

# WHAT: The three free open-data sources (Health Canada/CFIA JSON index, Transport Canada CSVs).
# WHY:  Bulk downloads, not per-item searches, so agencies never learn what the household owns.
HC_INDEX_URL = (
    "https://recalls-rappels.canada.ca/sites/default/files/"
    "opendata-donneesouvertes/HCRSAMOpenData.json"
)
# TC: a small daily file (last 60 days) and a ~200 MB monthly full file (only for older windows).
TC_60DAY_URL = "https://opendatatc.tc.canada.ca/vrdb_60days_daily.csv"
TC_FULL_URL = "https://opendatatc.tc.canada.ca/vrdb_full_monthly.csv"
# WHAT: Fallback link for a CSV-sourced vehicle recall: its page in Transport Canada's recall database.
# WHY:  The CSV has no URL column. The real recalls-rappels page address includes a make slug
#       ("...-recall-2026440-toyota"), so it's taken from the Health Canada index when listed there
#       (sources/hc.tc_recall_urls); this database page (checked: it shows the recall) covers the rest.
TC_RECALL_PAGE = "https://wwwapps.tc.gc.ca/Saf-Sec-Sur/7/VRDB-BDRV/search-recherche/detail.aspx?lang=eng&rn={number}"

# WHAT: The mandatory first action step for medicine / natural health product recalls.
# WHY:  Hard safety rule: the report must never tell someone to stop a medicine on its own.
#       stages._save_report rejects a report whose first step isn't exactly this sentence, or whose other
#       text adds "stop taking", "discontinue", "throw away"... when the recall itself doesn't say so.
MEDICINE_STEP = "Talk to your pharmacist or doctor before you stop taking it."


# WHAT: Parse config/pipeline.toml once and return it as a dict: look-back windows, fetch pacing, per-agent
#       budgets and timeouts, report limits, receipt expiry days.
# WHY:  One place for every tunable so nothing is hard-coded in the pipeline. lru_cache because it's read in
#       hot paths (every MCP tool call, every fetch); the price is that edits need a new process to apply.
# WHO CALLS: main._since, sources.hc.fetch_index / load_recalls, run.build_command / _run_claude,
#       stages.get_matches / _save_risk, receipts.folder / keep_days.
@lru_cache
def settings() -> dict:
    with open(CONFIG_DIR / "pipeline.toml", "rb") as f:
        return tomllib.load(f)


# WHAT: The current run folder (runs/<stamp>/), read from RECALLWATCH_RUN_DIR; raises if it's unset.
# WHY:  The MCP server is a separate process started by `claude -p`, so the env var (set by
#       run.write_mcp_config) is its only link to the run the CLI prepared. Every tool must read and write
#       that same folder; failing loudly beats silently writing stage files somewhere else.
# WHO CALLS: mcp_server._run (every run-scoped tool), mcp_server.save_receipt / receipts_status.
def run_dir_from_env() -> Path:
    value = os.environ.get("RECALLWATCH_RUN_DIR")
    if not value:
        raise RuntimeError("RECALLWATCH_RUN_DIR is not set")
    return Path(value)
