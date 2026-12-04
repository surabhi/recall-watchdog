"""CLI: `recallwatch [run] [--since YYYY-MM-DD] [--dry-run] [--no-open] [--no-receipts]`, `recallwatch add`,
`recallwatch list`, `recallwatch promote ITEM_ID`, `recallwatch dismiss RECALL_ID [ITEM_ID]`.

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


# WHAT: Pick the start of the download window: --since if given; otherwise the first-run window (90 days),
#       reaching further back only if the source's last complete download is older than that.
# WHY:  Review O1: which recalls the matcher sees is decided by version (pipeline.select_to_match), and the
#       index, pages and TC records are cached, so a fixed 90-day download costs almost nothing. That replaced
#       a second "what's new" mechanism (last success minus an overlap, widened for new items). A failed
#       source keeps its old date, so its missed days are downloaded again.
# WHO CALLS: cmd_run, after the watchlist (with receipt items) is loaded.
def _since(args, today: date) -> date:
    if args.since:
        return args.since
    full = today - timedelta(days=config.settings()["window"]["first_run_days"])
    last = state.last_success()
    return min(full, last) if last else full


# WHAT: The main run: read new receipts -> load + merge the watchlist -> download and build the catalog
#       (code) -> ONE matching call (recall-matcher, skipped when nothing is new) -> finish_matching (adds
#       earlier matches still waiting for a write-up) -> director call for severity and action steps (only
#       if there is something to write up) -> _finish (report, state, notification).
# WHY:  Orchestrates the "code does facts, agents do judgment" pipeline, and protects its safety
#       properties: no Claude usage when there is nothing new; nothing is recorded if matching failed, so
#       it is redone next time; a failed download or write-up keeps what was checked and redoes only the
#       rest. Each agent step is followed by a code check of what it saved (stages.validate_stage), not by
#       trusting its exit code. Returns the process exit code (0 only when matching and write-up finished).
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
                print(
                    f"  Receipt reading failed ({exc}); those receipts will be tried again next run.", file=sys.stderr
                )
            finally:
                # The images were only needed by the reader; don't keep extra copies of purchase history.
                shutil.rmtree(run_dir / "receipts", ignore_errors=True)
            status = receipts.pending_status(run_dir)
            print(
                f"  saved {len(status['saved'])}/{len(staged)} purchases"
                + (f"; will retry: {status['missing']}" if status["missing"] else "")
            )

    # Step 2, watchlist: the user's items plus receipt items that haven't expired yet.
    wl = watchlist.load_or_exit(wl_path)
    if not args.no_receipts:
        r_items, expired = receipts.active_items(today)
        wl = watchlist.merge_receipt_items(wl, r_items)
        if r_items:
            print(f"Including {len(r_items)} receipt item(s) ({expired} expired)")
    since = _since(args, today)
    print(
        f"Recall Watchdog · {len(wl.items)} items{' (EXAMPLE watchlist)' if is_example else ''} · "
        f"window {since} → {today}"
    )

    # Step 3, code only: download, severity floors, compact catalog; writes the run folder the agents read.
    meta = pipeline.prepare(run_dir, wl, since, today, is_example)
    print(
        f"{meta['recall_count']} recalls in the window · {meta['recalls_to_match']} to match "
        f"({meta['already_checked_recalls_skipped']} already checked) · "
        f"catalog ≈ {meta['catalog_chars'] // 4:,} tokens"
    )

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
            print(
                f"Matching didn't finish; nothing was marked as checked. Details: {run_dir / 'matcher_stream.jsonl'}",
                file=sys.stderr,
            )
            return _finish(args, run_dir, {**meta, "matching_failed": True}, wl, cost, ok=False)
    else:
        print("No new or updated recalls to match: skipping the matcher (no Claude usage).")
    # Pairs from the matcher's save plus any earlier match whose write-up failed (redone below).
    meta = pipeline.finish_matching(run_dir)
    if meta["matches_found"]:
        print(
            f"  {meta['matches_found']} match(es)"
            + (
                f", {meta['already_checked_pairs_skipped']} already reported"
                if meta["already_checked_pairs_skipped"]
                else ""
            )
        )

    # Step 4b, risk + action steps: the director runs the risk-analyst and action-writer, only when
    # there are new matches or worth-knowing candidates. If it fails, the report still shows every match
    # (code-written fallback cards); the matches are kept as pending, so the next run redoes only this step.
    written = True
    has_matches = meta["matches"] > 0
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
            print(
                f"Agent run incomplete ({', '.join(missing)}); the report uses code-written entries, and the "
                f"write-up is redone next run. Details: {run_dir / 'stream.jsonl'}",
                file=sys.stderr,
            )
            meta = {**meta, "agents_failed": True}  # for meta.json (the template uses the fallback cards)

    return _finish(args, run_dir, meta, wl, cost, ok=True, written=written)


# WHAT: Sum cost, turns and duration across the matcher and director calls.
# WHY:  meta.json records what a whole run used (on the subscription the dollar figure is notional,
#       but turns and duration still show regressions). Missing fields count as 0.
# WHO CALLS: cmd_run, after run.run_matcher and after run.run_agents.
def _add_cost(total: dict, result: dict) -> None:
    for k in total:
        total[k] += result.get(k) or 0


# WHAT: The end of every run, successful or not: snapshot still-open matches, write the report
#       (output/<run stamp>.md plus output/latest.md), record state if matching finished (ok), notify, then
#       prune old run folders. Costs go into meta.json (review O3: no separate metrics file). Returns the exit
#       code (0 only when matching and the write-up both finished).
# WHY:  The user always gets a report and a notification, even when an agent step failed. A failed run
#       says so instead of looking like "no recalls". State is saved whenever matching finished, even if a
#       source or the write-up failed (reviews B1, I2): checked recalls stay checked, unwritten matches are
#       kept as pending, and only a failed source's window waits. One file per run means a second run on
#       the same day can't overwrite an earlier report. A --since run is a debugging run: recording it could
#       mark a later start as covering days it never downloaded (review L2), so it records nothing.
# WHO CALLS: cmd_run, on every exit path after the run folder exists (success, matching failed,
#       director failed); not on --dry-run.
def _finish(args, run_dir, meta: dict, wl, cost: dict, ok: bool, written: bool = True) -> int:
    meta = {
        **meta,
        "agent_cost_usd": round(cost["total_cost_usd"], 4) or None,
        "agent_turns": cost["num_turns"] or None,
        "agent_duration_ms": cost["duration_ms"] or None,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    pipeline.snapshot_open(run_dir)
    ctx = render.build_context(run_dir)  # built once: report, notification and stored headlines
    report_text = render.render(run_dir, ctx)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = config.OUTPUT_DIR / f"{run_dir.name}.md"
    out.write_text(report_text)
    (config.OUTPUT_DIR / "latest.md").write_text(report_text)

    if ok and args.since:
        print("--since run: nothing was recorded as checked.")
    elif ok:
        pipeline.record(run_dir, written, ctx)
        state.record_success(date.fromisoformat(meta["today"]), [i.item_id for i in wl.items], meta["sources_ok"])
        if not all(meta["sources_ok"].values()):
            print("Some recalls couldn't be downloaded: they will be downloaded and checked again next run.")

    message, urgent = render.headline(run_dir, ctx)
    print(f"{message}\nReport: {out}")
    if not args.no_open:
        notify.notify(message, out, urgent)
    try:
        days = config.settings().get("runs", {}).get("keep_days", 90)
        pipeline.clean(days, today=date.fromisoformat(meta["today"]), keep=run_dir.name)
    except OSError as exc:  # pruning is housekeeping; it must never fail a run
        print(f"Couldn't delete old run folders: {exc}", file=sys.stderr)
    return 0 if ok and written else 1


# WHAT: argparse entry point (`recallwatch` script): run (default), add, list, promote, dismiss.
# WHY:  The watchlist and receipt commands are plain code with no agents, so managing your items
#       never uses Claude. The run flags are also accepted without the "run" subcommand. Only `run` and
#       `dismiss` take the run lock, since they are the ones that write state.json. Review O6: `open` (the
#       report's "Still open" section), `receipts` (part of `list`) and `clean` (now automatic) were removed.
# WHO CALLS: the `recallwatch` console script (pyproject.toml) and `python -m recallwatch.main`.
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recallwatch", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="check for recalls (default)")
    for p in (parser, p_run):
        p.add_argument(
            "--since",
            type=date.fromisoformat,
            help="debug: start date YYYY-MM-DD (default: 90 days); records nothing as checked",
        )
        p.add_argument("--dry-run", action="store_true", help="download and build the recall list only; no agents")
        p.add_argument("--no-open", action="store_true", help="don't send a notification")
        p.add_argument("--no-receipts", action="store_true", help="ignore the receipts folder this run")
    sub.add_parser("add", help="add an item to config/watchlist.yaml")
    sub.add_parser("list", help="show the watchlist and the items found in receipts")
    p_promote = sub.add_parser("promote", help="copy a receipt item into watchlist.yaml (checked forever)")
    p_promote.add_argument("item_id")
    p_dismiss = sub.add_parser("dismiss", help="stop showing a reported match under 'Still open'")
    p_dismiss.add_argument("recall_id")
    p_dismiss.add_argument("item_id", nargs="?", help="only for this item (default: every item matched to the recall)")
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
    if args.cmd == "promote":
        print(receipts.promote(args.item_id))
        return 0
    if args.cmd == "dismiss":
        n = state.dismiss(args.recall_id, args.item_id)
        print(f"Dismissed {n} open match(es)." if n else "No open match for that recall (see the latest report).")
        return 0 if n else 1
    with state.RunLock():
        return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
