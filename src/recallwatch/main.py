"""CLI: `recallwatch [run] [--since YYYY-MM-DD] [--dry-run] [--no-open]`, `recallwatch add`, `recallwatch list`,
`recallwatch open`, `recallwatch dismiss RECALL_ID [ITEM_ID]`.

The `recallwatch` entry point (pyproject [project.scripts] -> main) and the run orchestrator: receipts ->
watchlist -> prepare (code) -> recall-matcher -> recall-director -> report, state and notification.
Every other command is plain code with no agents.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date, datetime, timedelta

from . import config, notify, pipeline, receipts, render, run, stages, state, watchlist


# WHAT: Pick the start of the recall window: --since if given; otherwise the full first-run window
#       (90 days) on the first run or when new items were added; otherwise last success minus 7 days.
# WHY:  Downloads only what's new, while the overlap catches notices published/updated late, and a
#       newly added item still gets checked against the past 90 days of recalls.
#       Items count as new against state.json, so adding an item widens just the next run.
# WHO CALLS: cmd_run, after the watchlist (with receipt items) is loaded.
# REVIEW(L2): a --since later than the last success still advances last_success, skipping the gap.
# REVIEW(L14): an invalid --since prints a traceback (use type=date.fromisoformat in argparse).
def _since(args, today: date, item_ids: list[str]) -> date:
    if args.since:
        return date.fromisoformat(args.since)
    last = state.last_success()
    w = config.settings()["window"]
    new_items = set(item_ids) - state.known_items()
    if last and new_items:
        print(f"{len(new_items)} new watchlist item(s): checking the full {w['first_run_days']}-day window.")
        return today - timedelta(days=w["first_run_days"])
    if last:
        return last - timedelta(days=w["overlap_days"])
    return today - timedelta(days=w["first_run_days"])


# WHAT: The main run: read new receipts -> load + merge the watchlist -> download and build the catalog
#       (code) -> ONE matching call (recall-matcher) -> director call for severity and action steps (only
#       if something matched) -> _finish (report, state, notification).
# WHY:  Orchestrates the "code does facts, agents do judgment" pipeline, and protects its safety
#       properties: no Claude usage when there is nothing new, and state is advanced only after a complete
#       run with every source OK, so a failed window is checked again next time. Each agent step is
#       followed by a code check of what it saved (stages.validate_stage), not by trusting its exit code.
#       Returns the process exit code (0 only for a complete run).
# WHO CALLS: main, for `recallwatch` / `recallwatch run`, inside state.RunLock.
def cmd_run(args) -> int:
    today = date.today()
    wl_path, is_example = watchlist.watchlist_path()
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S") + ("_dry" if args.dry_run else "")
    run_dir = config.RUNS_DIR / stamp  # every run keeps its own files; downloads are cached separately
    run_dir.mkdir(parents=True, exist_ok=True)

    # Step 1, receipts: new or changed purchase folders are read by the receipt-reader agent first,
    # so their items are included in this run's check.
    new_receipts = [] if args.no_receipts else receipts.scan()
    if new_receipts and args.dry_run:
        print(f"{len(new_receipts)} new purchase folder(s) waiting; they're read on a normal run.")
    elif new_receipts:
        n_img = sum(len(p["files"]) for p in new_receipts)
        print(f"Reading {len(new_receipts)} new purchase(s) ({n_img} image(s)) with the receipt-reader agent…")
        staged = receipts.stage(run_dir, new_receipts)
        if staged:
            try:
                run.read_receipts(run_dir, staged)
            except RuntimeError as exc:
                print(f"  Receipt reading failed ({exc}); those receipts will be tried again next run.", file=sys.stderr)
            finally:
                # The images were only needed by the reader; don't keep extra copies of purchase history.
                shutil.rmtree(run_dir / "receipts", ignore_errors=True)
            status = receipts.pending_status(run_dir)
            print(f"  saved {len(status['saved'])}/{len(staged)} purchases"
                  + (f"; will retry: {status['missing']}" if status["missing"] else ""))

    # Step 2, watchlist: the user's items plus receipt items that haven't expired yet.
    wl = watchlist.load_or_exit(wl_path)
    if not args.no_receipts:
        r_items, expired = receipts.active_items(today)
        wl = watchlist.merge_receipt_items(wl, r_items)
        if r_items:
            print(f"Including {len(r_items)} receipt item(s) ({expired} expired)")
    since = _since(args, today, [i.item_id for i in wl.items])
    print(f"Recall Watchdog · {len(wl.items)} items{' (EXAMPLE watchlist)' if is_example else ''} · window {since} → {today}")

    # Step 3, code only: download, severity floors, compact catalog; writes the run folder the agents read.
    meta = pipeline.prepare(run_dir, wl, since, today, is_example)
    print(f"{meta['recall_count']} recalls in the window · {meta['recalls_to_match']} to match "
          f"({meta['already_checked_recalls_skipped']} already checked) · "
          f"catalog ≈ {meta['catalog_chars'] // 4:,} tokens")

    if args.dry_run:
        print("Dry run: stopping before the agents. The matcher's recall list is in", run_dir / "catalog.jsonl")
        return 0

    # Step 4a, matching: ONE claude -p call; the recall-matcher compares the items with the recalls.
    # Skipped (no Claude usage) when there are no new or updated recalls and no new items to check.
    cost = {"total_cost_usd": 0.0, "num_turns": 0, "duration_ms": 0}
    if meta["recalls_to_match"]:
        print(f"Matching {len(wl.items)} items against {meta['recalls_to_match']} recalls (one claude -p call)…")
        try:
            _add_cost(cost, run.run_matcher(run_dir))
            saved = stages.validate_stage(stages.Run(run_dir), "matches")["ok"]
        except RuntimeError as exc:
            print(f"Matching failed: {exc}", file=sys.stderr)
            saved = False
        if not saved:
            print(f"Matching didn't finish; nothing was marked as checked. Details: {run_dir / 'matcher_stream.jsonl'}",
                  file=sys.stderr)
            return _finish(args, run_dir, {**meta, "matching_failed": True}, wl, cost, ok=False)
    else:
        print("No new or updated recalls to match: skipping the matcher (no Claude usage).")
    # Pairs from the matcher's save plus any earlier match whose write-up failed (redone below).
    meta = pipeline.finish_matching(run_dir)
    if meta["matches_found"]:
        print(f"  {meta['matches_found']} match(es)"
              + (f", {meta['already_checked_pairs_skipped']} already reported" if meta["already_checked_pairs_skipped"] else ""))

    # Step 4b, risk + action steps: the director runs the risk-analyst and action-writer, only when
    # there are new matches or worth-knowing candidates. If it fails, the report still shows every match
    # (code-written fallback cards); the matches are kept as pending, so the next run redoes only this step.
    written = True
    has_matches = any(meta["pairs_by_group"].values())
    if has_matches or meta["worth_candidates"]:
        print("Rating severity and writing action steps (claude -p)…")
        try:
            _add_cost(cost, run.run_agents(run_dir, meta))
            r = stages.Run(run_dir)
            missing = [s for s in ("risk", "report") if not stages.validate_stage(r, s)["ok"]]
        except RuntimeError as exc:
            print(f"Agent run failed: {exc}", file=sys.stderr)
            missing = ["risk", "report"]
        if missing:
            written = False
            print(f"Agent run incomplete ({', '.join(missing)}); the report uses code-written entries, and the "
                  f"write-up is redone next run. Details: {run_dir / 'stream.jsonl'}", file=sys.stderr)
            meta = {**meta, "agents_failed": True}   # for metrics.json (the template uses the fallback cards)

    return _finish(args, run_dir, meta, wl, cost, ok=True, written=written)


# WHAT: Sum cost, turns and duration across the matcher and director calls.
# WHY:  metrics.json reports what a whole run used (on the subscription the dollar figure is notional,
#       but turns and duration still show regressions). Missing fields count as 0.
# WHO CALLS: cmd_run, after run.run_matcher and after run.run_agents.
def _add_cost(total: dict, result: dict) -> None:
    for k in total:
        total[k] += result.get(k) or 0


# WHAT: The end of every run, successful or not: snapshot still-open matches, write the report
#       (output/<run stamp>.md plus output/latest.md) and metrics, record state if matching finished (ok),
#       notify, then prune old run folders. Returns the exit code (0 only when matching and the write-up
#       both finished).
# WHY:  The user always gets a report and a notification, even when an agent step failed. A failed run
#       says so instead of looking like "no recalls". State is saved whenever matching finished, even if a
#       source or the write-up failed (reviews B1, I2): checked recalls stay checked, unwritten matches are
#       kept as pending, and only a failed source's window waits. One file per run means a second run on
#       the same day can't overwrite an earlier report.
# WHO CALLS: cmd_run, on every exit path after the run folder exists (success, matching failed,
#       director failed); not on --dry-run.
def _finish(args, run_dir, meta: dict, wl, cost: dict, ok: bool, written: bool = True) -> int:
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    pipeline.snapshot_open(run_dir)
    report_text = render.render(run_dir)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = config.OUTPUT_DIR / f"{run_dir.name}.md"
    out.write_text(report_text)
    (config.OUTPUT_DIR / "latest.md").write_text(report_text)
    metrics = {**meta, "agent_cost_usd": round(cost["total_cost_usd"], 4) or None,
               "agent_turns": cost["num_turns"] or None, "agent_duration_ms": cost["duration_ms"] or None}
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=1))

    if ok:
        pipeline.record_seen(run_dir, written)
        if written:
            pipeline.record_open(run_dir)
        state.record_success(date.fromisoformat(meta["today"]), [i.item_id for i in wl.items], meta["sources_ok"])
        if not all(meta["sources_ok"].values()):
            print("Some sources failed: their recalls will be downloaded and checked again next run.")

    message, urgent = render.headline(run_dir)
    print(f"{message}\nReport: {out}")
    if not args.no_open:
        notify.notify(message, out, urgent)
    try:
        pipeline.clean(config.settings().get("runs", {}).get("keep_days", 90))
    except OSError as exc:            # pruning is housekeeping; it must never fail a run
        print(f"Couldn't delete old run folders: {exc}", file=sys.stderr)
    return 0 if ok and written else 1


# WHAT: argparse entry point (`recallwatch` script): run (default), add, list, receipts, promote, open,
#       dismiss, clean.
# WHY:  The watchlist and receipt commands are plain code with no agents, so managing your items
#       never uses Claude. The run flags are also accepted without the "run" subcommand. Only `run` takes
#       the run lock, since it's the only command that writes seen/state/open_matches mid-flight.
# WHO CALLS: the `recallwatch` console script (pyproject.toml) and `python -m recallwatch.main`.
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recallwatch", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="check for recalls (default)")
    for p in (parser, p_run):
        p.add_argument("--since", help="start date YYYY-MM-DD (default: last run − 7 days, or 90 days)")
        p.add_argument("--dry-run", action="store_true", help="download and build the recall list only; no agents")
        p.add_argument("--no-open", action="store_true", help="don't send a notification")
        p.add_argument("--no-receipts", action="store_true", help="ignore the receipts folder this run")
    sub.add_parser("add", help="add an item to config/watchlist.yaml")
    sub.add_parser("list", help="show the watchlist")
    sub.add_parser("receipts", help="show items found in receipts and how long they're checked")
    p_promote = sub.add_parser("promote", help="copy a receipt item into watchlist.yaml (checked forever)")
    p_promote.add_argument("item_id")
    sub.add_parser("open", help="show matches reported earlier that haven't been dismissed")
    p_dismiss = sub.add_parser("dismiss", help="stop showing a reported match under 'Still open'")
    p_dismiss.add_argument("recall_id")
    p_dismiss.add_argument("item_id", nargs="?", help="only for this item (default: every item matched to the recall)")
    p_clean = sub.add_parser("clean", help="delete run folders and cached recall pages older than N days")
    p_clean.add_argument("--days", type=int, default=180, help="keep the last N days (default 180)")
    args = parser.parse_args(argv)

    if args.cmd == "add":
        watchlist.add_interactive()
        return 0
    if args.cmd == "list":
        path, is_example = watchlist.watchlist_path()
        print(watchlist.show(watchlist.load_or_exit(path), is_example))
        print("\nFrom receipts, by purchase date:")
        print(receipts.show())
        return 0
    if args.cmd == "receipts":
        print(receipts.show())
        return 0
    if args.cmd == "promote":
        print(receipts.promote(args.item_id))
        return 0
    if args.cmd == "open":
        rows = sorted(state.load_open().values(), key=lambda o: o["first_reported"])
        for o in rows:
            print(f"{o['first_reported']}  [{o['severity']}] {o['headline']}\n    {o['item_label']} · {o['url']}\n"
                  f"    recallwatch dismiss {o['recall_id']} {o['item_id']}")
        print(f"{len(rows)} open match(es)")
        return 0
    if args.cmd == "clean":
        runs, pages = pipeline.clean(args.days)   # also runs automatically after each run
        print(f"Deleted {runs} run folder(s) and {pages} cached recall page(s) older than {args.days} days.")
        return 0
    # REVIEW(L3): runs outside RunLock; a dismiss during a run is overwritten by record_open.
    if args.cmd == "dismiss":
        n = state.dismiss(args.recall_id, args.item_id)
        print(f"Dismissed {n} open match(es)." if n else "No open match for that recall (see `recallwatch open`).")
        return 0 if n else 1
    # Only a check run takes the lock: it is the one that writes seen/state/open_matches.
    with state.RunLock():
        return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
