"""Recall Watchdog: checks Canadian government recalls against a household's items, weekly.

Code fetches recalls, applies severity floors and validates every agent save; headless Claude Code agents
(receipt-reader, recall-matcher, recall-director with risk-analyst and action-writer) do the judgment.
Entry point: main.main (the `recallwatch` CLI). The package is empty on purpose: import the modules.
"""
