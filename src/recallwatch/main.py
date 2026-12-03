"""CLI: `recallwatch [run] [--since YYYY-MM-DD] [--dry-run] [--no-open]`, `recallwatch add`, `recallwatch list`."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta

from . import config, notify, pipeline, receipts, render, run, stages, state, watchlist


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


def cmd_run(args) -> int:
    today = date.today()
    wl_path, is_example = watchlist.watchlist_path()
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S") + ("_dry" if args.dry_run else "")
    run_dir = config.RUNS_DIR / stamp  # every run keeps its own files; downloads are cached separately
    run_dir.mkdir(parents=True, exist_ok=True)

    new_receipts = [] if args.no_receipts else receipts.scan()
    if new_receipts and args.dry_run:
        print(f"{len(new_receipts)} new purchase folder(s) waiting; they're read on a normal run.")
    elif new_receipts:
        n_img = sum(len(p["files"]) for p in new_receipts)
        print(f"Reading {len(new_receipts)} new purchase(s) ({n_img} image(s)) with the receipt-reader agent…")
        staged = receipts.stage(run_dir, new_receipts)
        try:
            run.read_receipts(run_dir, staged)
        except RuntimeError as exc:
            print(f"  Receipt reading failed ({exc}); those receipts will be tried again next run.", file=sys.stderr)
        status = receipts.pending_status(run_dir)
        print(f"  saved {len(status['saved'])}/{len(staged)} purchases"
              + (f"; will retry: {status['missing']}" if status["missing"] else ""))

    wl = watchlist.load(wl_path)
    if not args.no_receipts:
        r_items, expired = receipts.active_items(today)
        wl = watchlist.merge_receipt_items(wl, r_items)
        if r_items:
            print(f"Including {len(r_items)} receipt item(s) ({expired} expired)")
    since = _since(args, today, [i.item_id for i in wl.items])
    print(f"Recall Watchdog · {len(wl.items)} items{' (EXAMPLE watchlist)' if is_example else ''} · window {since} → {today}")

    meta = pipeline.prepare(run_dir, wl, since, today, is_example)
    print(f"{meta['recall_count']} recalls in the window · candidate pairs: "
          + ", ".join(f"{g} {n}" for g, n in meta["pairs_by_group"].items())
          + f" · worth-knowing candidates: {meta['worth_candidates']}")

    has_work = any(meta["pairs_by_group"].values()) or meta["worth_candidates"]
    agent_result: dict = {}
    if args.dry_run:
        print("Dry run: stopping before the agents. Candidates are in", run_dir / "pairs.json")
        return 0
    if has_work:
        print("Starting the agent team (claude -p)…")
        try:
            agent_result = run.run_agents(run_dir, meta)
        except RuntimeError as exc:
            print(f"Agent run failed: {exc}", file=sys.stderr)
            return 1
        r = stages.Run(run_dir)
        missing = [s for s in ("matches", "risk", "report") if not stages.validate_stage(r, s)["ok"]]
        if any(meta["pairs_by_group"].values()) and missing:
            print(f"Agent run incomplete: stages not saved: {missing}. Nothing was marked as checked.", file=sys.stderr)
            print(f"Details: {run_dir / 'stream.jsonl'}", file=sys.stderr)
            return 1
    else:
        print("No candidate matches: skipping the agents (no Claude usage).")

    report_text = render.render(run_dir)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = config.OUTPUT_DIR / f"{today.isoformat()}.md"
    out.write_text(report_text)
    metrics = {**meta, "agent_cost_usd": agent_result.get("total_cost_usd"),
               "agent_turns": agent_result.get("num_turns"), "agent_duration_ms": agent_result.get("duration_ms")}
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=1))

    if all(meta["sources_ok"].values()):
        pipeline.record_seen(run_dir)
        state.record_success(today, [i.item_id for i in wl.items])
    else:
        print("Some sources failed: this window will be checked again next run.")

    message, urgent = render.headline(run_dir)
    print(f"{message}\nReport: {out}")
    if not args.no_open:
        notify.notify(message, out, urgent)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="recallwatch", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="check for recalls (default)")
    for p in (parser, p_run):
        p.add_argument("--since", help="start date YYYY-MM-DD (default: last run − 7 days, or 90 days)")
        p.add_argument("--dry-run", action="store_true", help="download and prefilter only; no agents")
        p.add_argument("--no-open", action="store_true", help="don't send a notification")
        p.add_argument("--no-receipts", action="store_true", help="ignore the receipts folder this run")
    sub.add_parser("add", help="add an item to config/watchlist.yaml")
    sub.add_parser("list", help="show the watchlist")
    sub.add_parser("receipts", help="show items found in receipts and how long they're checked")
    p_promote = sub.add_parser("promote", help="copy a receipt item into watchlist.yaml (checked forever)")
    p_promote.add_argument("item_id")
    args = parser.parse_args(argv)

    if args.cmd == "add":
        watchlist.add_interactive()
        return 0
    if args.cmd == "list":
        path, is_example = watchlist.watchlist_path()
        print(watchlist.show(watchlist.load(path), is_example))
        print("\nFrom receipts, by purchase date:")
        print(receipts.show())
        return 0
    if args.cmd == "receipts":
        print(receipts.show())
        return 0
    if args.cmd == "promote":
        print(receipts.promote(args.item_id))
        return 0
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
