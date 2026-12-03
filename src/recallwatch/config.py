"""Paths and settings shared by the CLI, the MCP server and the tests."""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

ROOT = Path(os.environ.get("RECALLWATCH_ROOT", Path(__file__).resolve().parents[2]))
CONFIG_DIR = ROOT / "config"
DATA_DIR = Path(os.environ.get("RECALLWATCH_DATA_DIR", ROOT / "data"))  # tests point this at a temp folder
CACHE_DIR = DATA_DIR / "cache"
RUNS_DIR = ROOT / "runs"
OUTPUT_DIR = ROOT / "output"
TEMPLATES_DIR = ROOT / "templates"
PROMPTS_DIR = ROOT / "prompts"

WATCHLIST = CONFIG_DIR / "watchlist.yaml"
WATCHLIST_EXAMPLE = CONFIG_DIR / "watchlist.example.yaml"

# Generic: never put a personal email address here.
USER_AGENT = "recall-watchdog/0.1 (open-source household recall checker)"

HC_INDEX_URL = (
    "https://recalls-rappels.canada.ca/sites/default/files/"
    "opendata-donneesouvertes/HCRSAMOpenData.json"
)
TC_60DAY_URL = "https://opendatatc.tc.canada.ca/vrdb_60days_daily.csv"
TC_FULL_URL = "https://opendatatc.tc.canada.ca/vrdb_full_monthly.csv"
TC_RECALL_PAGE = "https://recalls-rappels.canada.ca/en/alert-recall/transport-canada-recall-{number}"

MEDICINE_STEP = "Talk to your pharmacist or doctor before you stop taking it."


@lru_cache
def settings() -> dict:
    with open(CONFIG_DIR / "pipeline.toml", "rb") as f:
        return tomllib.load(f)


def run_dir_from_env() -> Path:
    value = os.environ.get("RECALLWATCH_RUN_DIR")
    if not value:
        raise RuntimeError("RECALLWATCH_RUN_DIR is not set")
    return Path(value)
