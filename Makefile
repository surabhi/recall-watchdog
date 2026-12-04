# Common tasks. Uses a local .venv (created by `make install`); no global installs.
PY      ?= python3.12
VENV    ?= .venv
BIN     := $(VENV)/bin
MODEL   ?= sonnet
RUNS    ?= 1

.PHONY: help install test lint format typecheck check run dry-run eval eval-summary

help:            ## list the targets
	@grep -E "^[a-z-]+:.*## " $(MAKEFILE_LIST) | sed "s/:.*## /\t/"

install:         ## create .venv and install the package with dev tools
	test -d $(VENV) || $(PY) -m venv $(VENV)
	$(BIN)/pip install -q -e ".[dev]"

test:            ## offline tests (no Claude usage)
	$(BIN)/pytest -q

lint:            ## ruff lint + format check
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:          ## auto-format and fix lint where safe
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

typecheck:       ## mypy on src/
	$(BIN)/mypy

check: lint typecheck test   ## everything CI runs

run:             ## a real recall check (uses Claude only when something is new)
	$(BIN)/recallwatch

dry-run:         ## download and build the recall list only; no agents
	$(BIN)/recallwatch --dry-run

eval:            ## live matching eval, e.g. make eval MODEL=haiku RUNS=2 (uses Claude)
	$(BIN)/python evals/run_matching_eval.py --model $(MODEL) --runs $(RUNS)

eval-summary:    ## rebuild evals/RESULTS.md from saved results (no Claude usage)
	$(BIN)/python evals/run_matching_eval.py --summary
