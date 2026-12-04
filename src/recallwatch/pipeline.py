"""The code-only steps around the agents in one `recallwatch run`.

prepare (before the matcher): download the recall index and pages, apply severity floors, write the frozen
run folder the agents read. finish_matching (after the matcher): turn its saved matches, plus earlier ones
still waiting for a write-up, into numbered matches and pick worth-knowing candidates. After a run whose
matching finished: record updates the long-lived state (state.py); snapshot_open copies what's still open
into every run's report; clean prunes old run folders and cached pages.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

from . import catalog, config, match, severity, state
from .schemas import GROUPS, Item, Match, Recall, Watchlist
from .sources import hc

# WHAT: Largest share of recall pages that may fail before the source counts as failed.
# WHY:  A few broken pages are normal (they're matched on their summary and retried). Many failures mean
#       the site is blocking or down, and a report built mostly from summaries shouldn't look like a normal,
#       complete check.
MAX_DETAIL_FAILURE_SHARE = 0.2

# WHAT: How many runs a recall known only from its summary is matched before it counts as checked.
# WHY:  Review B2: a page that never loads used to send its recall to the matcher on every run, so a quiet
#       week was never free. After this many tries the summary version is recorded; if the page later
#       loads, its version changes (see version) and it is matched once more with full details.
SUMMARY_TRIES = 3


# WHAT: The version string recorded for a checked recall: its last-updated date, plus "|summary" when only
#       the index summary was available.
# WHY:  A summary-only check and a full-page check of the same notice are different checks: the full page
#       can name codes and models the summary doesn't, so it must be matched again once it loads.
# WHO CALLS: select_to_match and record.
def version(r: Recall) -> str | None:
    return r.last_updated if r.details_available else f"{r.last_updated}|summary"


# WHAT: The earliest last-updated date a NEW item must be compared from, or None if no item is new.
#       A receipt item: lookback_days (30) before its purchase date; a watchlist item: the full first-run
#       window (90 days). Never earlier than the first-run window.
# WHY:  Review I1: with weekly receipts almost every run has a first-time product. Comparing it with the
#       full 90 days of recalls made every run the most expensive kind; a recall from long before the purchase
#       rarely affects it. Watchlist items are things owned for years, so they still get the full window.
# WHO CALLS: select_to_match.
def new_item_start(items: list[Item], known: set[str], today: date) -> date | None:
    s = config.settings()
    full = today - timedelta(days=s["window"]["first_run_days"])
    lookback = s.get("receipts", {}).get("lookback_days", 30)
    starts = []
    for i in items:
        if i.item_id in known:
            continue
        if i.source == "receipt" and i.purchased:
            starts.append(max(full, date.fromisoformat(i.purchased) - timedelta(days=lookback)))
        else:
            starts.append(full)
    return min(starts) if starts else None


# WHAT: The recalls the matcher must read, each with a flag: True = a new or updated recall version (every
#       item is compared with it); False = already checked, included only because a NEW item's lookback
#       reaches it (only the new items are compared with it).
# WHY:  Unchanged recalls were already compared with every known item, so re-sending them costs usage for
#       nothing; a new item still has to see the recalls in its lookback. This is what makes a quiet week
#       cost no Claude usage at all (an empty list skips the matcher in main.cmd_run).
# WHO CALLS: prepare, with the state's "checked" versions and known items.
# REVIEW(H2): once a version is recorded as checked, existing items are never compared with it again, so a
#       matcher miss is permanent. Mitigated, not solved: exact codes are also checked in code (_tripwire),
#       and evals/run_matching_eval.py measures the matcher's recall; a miss with no code to match stays missed.
def select_to_match(
    recalls: list[Recall], items: list[Item], checked: dict, known_items: set[str], today: date
) -> list[tuple[Recall, bool]]:
    start = new_item_start(items, known_items, today)
    out = []
    for r in recalls:
        is_new = checked.get(r.recall_id) != version(r)
        if is_new or (start and (r.last_updated or "") >= start.isoformat()):
            out.append((r, is_new))
    return out


# WHAT: Earlier matches whose write-up failed (state "reported" entries with written=False), still valid:
#       the item is on this run's list and the recall is in `recalls` with the same version.
# WHY:  Review I2: they are redone by the director without matching again. A recall that changed since is
#       left to the matcher instead (it is a new version, so it is in the catalog).
# WHO CALLS: prepare (to include their recalls) and finish_matching (to add them as matches).
def pending_writeups(st: dict, recalls: dict[str, Recall], item_ids: set[str]) -> list[dict]:
    return [
        v
        for v in st["reported"].values()
        if not v.get("written")
        and not v.get("dismissed")
        and v["item_id"] in item_ids
        and v["recall_id"] in recalls
        and recalls[v["recall_id"]].last_updated == v.get("last_updated")
    ]


# WHAT: The code-only part before the agents. Downloads the index and every page in the window, applies
#       severity floors, and picks the recalls to match (select_to_match). Writes recalls.json (only the
#       recalls this run can use: the catalog plus those of pending write-ups), the compact catalog
#       (catalog.jsonl), watchlist.json and meta.json.
# WHY:  The agents never fetch anything. They work from this frozen snapshot, so a slow site can't stall an
#       agent, every run can be replayed, and sources_ok drives the "couldn't be checked" warning (never a
#       false "no recalls"). recalls.json used to hold every recall in the window (~2 MB) though nothing
#       downstream reads the others (review I3). Returns meta, which main.cmd_run uses to decide whether to
#       call the matcher at all.
# WHO CALLS: main.cmd_run (step 3), after receipts are read and the watchlist is merged.
def prepare(run_dir: Path, wl: Watchlist, since: date, today: date, is_example: bool, log=print) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    sources_ok: dict[str, bool] = {}
    recalls: list[Recall] = []
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, follow_redirects=True) as client:
        log("Downloading recalls (Health Canada, CFIA, Transport Canada)…")
        try:
            recalls = hc.load_recalls(client, since, log, index=hc.fetch_index(client))
            failed = sum(not r.details_available for r in recalls)
            sources_ok[state.SOURCE] = failed <= max(3, MAX_DETAIL_FAILURE_SHARE * len(recalls))
            if not sources_ok[state.SOURCE]:
                log(f"  {failed} of {len(recalls)} recall pages couldn't be read; counting the source as failed")
        except Exception as exc:  # any failure = source marked failed; the report says so
            log(f"  Recall download failed: {exc}")
            sources_ok[state.SOURCE] = False
    recalls = [severity.apply(r) for r in recalls]

    st = state.load()
    selected = select_to_match(recalls, wl.items, st["checked"], set(st["known_items"]), today)
    to_match = [r for r, _ in selected]
    new_ids = {r.recall_id for r, is_new in selected if is_new}
    new_items = [i.item_id for i in wl.items if i.item_id not in st["known_items"]]
    # Mark the new recall versions only when some are old (included for new items); otherwise every line is new.
    mark_new = len(new_ids) < len(to_match)
    catalog_text = catalog.build_catalog(to_match, new_ids if mark_new else None)

    by_id = {r.recall_id: r for r in recalls}
    pending = pending_writeups(st, by_id, {i.item_id for i in wl.items})
    in_run = {r.recall_id for r in to_match}
    run_recalls = to_match + [by_id[rid] for rid in dict.fromkeys(p["recall_id"] for p in pending) if rid not in in_run]

    # The run folder: the only data the MCP tools (and therefore the agents) can see.
    (run_dir / "recalls.json").write_text(json.dumps([r.model_dump() for r in run_recalls], ensure_ascii=False))
    (run_dir / "catalog.jsonl").write_text(catalog_text)
    (run_dir / "watchlist.json").write_text(wl.model_dump_json(indent=1))
    meta = {
        "today": today.isoformat(),
        "since": since.isoformat(),
        "is_example": is_example,
        "sources_ok": sources_ok,
        "recall_count": len(recalls),
        "recalls_by_group": {g: sum(r.group == g for r in recalls) for g in GROUPS},  # metrics only
        "items_checked": len(wl.items),
        "new_items": new_items if mark_new else [],  # the matcher's prompt splits items only when marked
        "recalls_to_match": len(to_match),
        "new_recalls": len(new_ids),
        "already_checked_recalls_skipped": len(recalls) - len(new_ids),
        "pending_writeups": len(pending),
        "catalog_chars": len(catalog_text),
        "matches": 0,
        "matches_found": 0,
        "already_checked_pairs_skipped": 0,
        "worth_candidates": 0,
        "details_unavailable": sum(not r.details_available for r in recalls),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: After the matcher (or instead of it, when there was nothing new to match), turn its saved matches
#       (matches_agent.json, if any) plus earlier matches still waiting for a write-up into numbered
#       matches ("m1", ...) in matches.json. Drops a match already written up against the same recall
#       version (open or dismissed), marks one whose recall was updated since, and adds the province flag.
#       Also turns the matcher's watched-category tags into the worth-knowing candidates (same file).
# WHY:  Ids, the "already reported" filter and province facts are code decisions, not the model's. The
#       risk-analyst, action-writer and renderer then read one consistent list. The matcher's save was
#       already validated (ids exist, quotes are word-for-word) by stages._save_matches, and pending matches
#       passed that check on the run that found them. Returns the updated meta (the match and worth-knowing
#       counts decide if the director runs).
# WHO CALLS: main.cmd_run (step 4a), after the matcher's save validated or when the matcher was skipped.
def finish_matching(run_dir: Path) -> dict:
    meta = json.loads((run_dir / "meta.json").read_text())
    wl = Watchlist.model_validate_json((run_dir / "watchlist.json").read_text())
    recalls = {r["recall_id"]: Recall.model_validate(r) for r in json.loads((run_dir / "recalls.json").read_text())}
    agent_path = run_dir / "matches_agent.json"
    saved = json.loads(agent_path.read_text()) if agent_path.exists() else {"matches": [], "worth_knowing": []}
    st = state.load()
    from_agent = {state.pair_key(m["item_id"], m["recall_id"]) for m in saved["matches"]}
    tripwire = _tripwire(run_dir, wl, recalls, from_agent, meta) if agent_path.exists() else []
    from_agent |= {state.pair_key(m["item_id"], m["recall_id"]) for m in tripwire}
    pending = pending_writeups(st, recalls, {i.item_id for i in wl.items})
    candidates = (
        saved["matches"]
        + tripwire
        + [p for p in pending if state.pair_key(p["item_id"], p["recall_id"]) not in from_agent]
    )

    matches: list[Match] = []
    skipped = 0
    for m in candidates:
        r = recalls[m["recall_id"]]
        prev = st["reported"].get(state.pair_key(m["item_id"], r.recall_id))
        written_before = bool(prev and prev.get("written"))
        if written_before and prev.get("last_updated") == r.last_updated:
            skipped += 1  # written up on an earlier run (open or dismissed) and the recall hasn't changed
            continue
        matches.append(
            Match(
                id=f"m{len(matches) + 1}",
                item_id=m["item_id"],
                recall_id=r.recall_id,
                verdict=m["verdict"],
                evidence_quote=m["evidence_quote"],
                reason=m["reason"],
                outside_province=match.outside_province(r, wl.household.province),
                updated=written_before,
            )
        )

    # Worth knowing: the recalls the matcher put in a watched category, minus anything it matched to an
    # item (new or already reported), anything below an urgent/high floor, and versions already shown.
    paired = {m["recall_id"] for m in candidates}
    tagged = [w["recall_id"] for w in saved.get("worth_knowing", [])]
    worth = [r.recall_id for r in match.worth_knowing_candidates(recalls, tagged, paired, st["worth_shown"])]
    (run_dir / "matches.json").write_text(
        json.dumps(
            {"matches": [m.model_dump() for m in matches], "worth_candidates": worth}, indent=1, ensure_ascii=False
        )
    )

    meta.update(
        {
            "matches": len(matches),
            "matches_found": len(candidates),
            "tripwire_matches": len(tripwire),
            "already_checked_pairs_skipped": skipped,
            "worth_candidates": len(worth),
        }
    )
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: Exact-code matches the matcher didn't list: for each pair it was asked to compare (a new recall with
#       any item, or any recall with a new item), match.code_hit. Each becomes a "confirmed" match whose
#       quote is the code as the recall prints it. Off when [matching] code_tripwire = false.
# WHY:  Review H2: the matcher's misses are permanent, so an exact UPC, model or lot printed in the recall is
#       also checked in code. This relaxes "no code backstop" only for exact codes, and only in the safe
#       direction (it adds a match; it never removes or overrides one).
# WHO CALLS: finish_matching, when the matcher ran (its save exists).
def _tripwire(run_dir: Path, wl: Watchlist, recalls: dict[str, Recall], already: set[str], meta: dict) -> list[dict]:
    if not config.settings().get("matching", {}).get("code_tripwire", True):
        return []
    lines = [json.loads(line) for line in (run_dir / "catalog.jsonl").read_text().splitlines() if line.strip()]
    marked = any("new" in d for d in lines)
    new_recalls = {d["recall_id"] for d in lines if d.get("new") or not marked}
    new_items = set(meta.get("new_items") or [])
    out = []
    for d in lines:
        r = recalls[d["recall_id"]]
        for item in wl.items:
            if state.pair_key(item.item_id, r.recall_id) in already:
                continue
            if r.recall_id not in new_recalls and item.item_id not in new_items:
                continue  # compared on an earlier run
            if text := match.code_hit(item, r):
                out.append(
                    {
                        "item_id": item.item_id,
                        "recall_id": r.recall_id,
                        "verdict": "confirmed",
                        "evidence_quote": text,
                        "reason": f"Code check: your item's code is listed in the recall ({text}). "
                        "The assistant didn't list this match; code added it.",
                    }
                )
    return out


# WHAT: After a run whose matching finished, update state.json in one pass: the recall versions the matcher
#       checked (a summary-only one after SUMMARY_TRIES runs); each match as written up (with the headline,
#       severity and link the report showed, so it stays under "Still open") if `written`, else as pending
#       (with its verdict, quote and reason, so the next run redoes only the write-up); and the worth-knowing
#       recalls the saved report showed.
# WHY:  Saved even when the source or the director failed (reviews B1, I2): what was checked stays checked,
#       so a failure no longer makes every later run repeat the matching call or report the same matches as
#       new again. Uses the same report context the renderer used (ctx), so stored headlines are exactly
#       what was shown. (Review O4: one function and one file replaced record_seen + record_open.)
# WHO CALLS: main._finish, whenever matching finished (not after a matching failure, --since or --dry-run).
def record(run_dir: Path, written: bool, ctx: dict) -> None:
    st = state.load()
    today = json.loads((run_dir / "meta.json").read_text())["today"]
    recalls = {r["recall_id"]: Recall.model_validate(r) for r in json.loads((run_dir / "recalls.json").read_text())}
    for rid in catalog.ids((run_dir / "catalog.jsonl").read_text()):
        r = recalls[rid]
        if not r.details_available:
            tries = st["summary_tries"].get(rid, 0) + 1
            if tries < SUMMARY_TRIES:
                st["summary_tries"][rid] = tries  # summary only: retry the full page a few times first
                continue
        st["checked"][rid] = version(r)
        st["summary_tries"].pop(rid, None)

    path = run_dir / "matches.json"
    matches = [Match.model_validate(m) for m in json.loads(path.read_text())["matches"]] if path.exists() else []
    shown = {
        state.pair_key(item_id, recall_id): (e, title, url)
        for e in ctx["entries"]
        for item_id, recall_id, title, url in e["matched"]
    }
    for m in matches:
        key = state.pair_key(m.item_id, m.recall_id)
        prev = st["reported"].get(key, {})
        entry = {
            "item_id": m.item_id,
            "recall_id": m.recall_id,
            "last_updated": recalls[m.recall_id].last_updated,
            "dismissed": False,
        }
        if written:
            e, title, url = shown[key]
            entry.update(
                written=True,
                item_label=e["item_label"],
                headline=e["headline"],
                severity=e["severity"],
                url=url,
                recall_title=title,
                last_reported=today,
                first_reported=prev.get("first_reported", today) if prev.get("written") else today,
            )
        else:
            entry.update(written=False, verdict=m.verdict, evidence_quote=m.evidence_quote, reason=m.reason)
        st["reported"][key] = entry

    report_path = run_dir / "report.json"
    if written and report_path.exists():
        for w in json.loads(report_path.read_text()).get("worth_knowing", []):
            if w["recall_id"] in recalls:
                st["worth_shown"][w["recall_id"]] = recalls[w["recall_id"]].last_updated
    state.save(st)


# WHAT: Write runs/<run>/open_matches.json: written-up, undismissed matches for items still on the
#       watchlist, excluding any matched again in this run (those appear as new entries instead).
# WHY:  The renderer reads only the run folder, so every report (including one from a failed run) can show
#       what is still open, and old reports can be re-rendered exactly. Items removed from the watchlist
#       (or expired receipt items) drop out, since the report is about what the household has now.
# WHO CALLS: main._finish, on every run (complete or failed), before render.build_context.
def snapshot_open(run_dir: Path) -> list[dict]:
    items = {i.item_id for i in Watchlist.model_validate_json((run_dir / "watchlist.json").read_text()).items}
    path = run_dir / "matches.json"
    current = (
        {state.pair_key(m["item_id"], m["recall_id"]) for m in json.loads(path.read_text())["matches"]}
        if path.exists()
        else set()
    )
    still = [v for k, v in state.open_matches().items() if v["item_id"] in items and k not in current]
    (run_dir / "open_matches.json").write_text(json.dumps(still, indent=1, ensure_ascii=False))
    return still


# WHAT: Delete run folders (runs/YYYY-MM-DD...) and cached recall pages older than `days`, and any staged
#       receipt images left in a kept run folder. Reports in output/, the watchlist and data/state.json are
#       never touched. Returns (run folders, pages) deleted.
# WHY:  Runs automatically at the end of every run (review I7), so run folders and cached pages don't grow
#       forever. Anything still needed is downloaded again; old runs only matter for debugging. Run age comes
#       from the folder name (not mtime), so copying the repo doesn't make old runs look new. Staged receipt
#       copies are purchase history and are never needed after a run (review B6). The run that is finishing
#       (`keep`) is never deleted, whatever its name or the clock says.
# WHO CALLS: main._finish, with [runs] keep_days from pipeline.toml, the run's date and its folder name.
def clean(days: int, today: date | None = None, keep: str | None = None) -> tuple[int, int]:
    cutoff = (today or date.today()).toordinal() - days
    runs = 0
    for d in config.RUNS_DIR.glob("*") if config.RUNS_DIR.exists() else []:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", d.name)
        if d.name == keep:
            continue
        if d.is_dir() and m and date.fromisoformat(m.group(1)).toordinal() < cutoff:
            shutil.rmtree(d)
            runs += 1
        elif d.is_dir() and (d / "receipts").is_dir():
            shutil.rmtree(d / "receipts")
    pages = 0
    pages_dir = config.CACHE_DIR / "hc_pages"
    limit = time.time() - days * 86400
    for f in pages_dir.glob("*.html") if pages_dir.exists() else []:
        if f.stat().st_mtime < limit:
            f.unlink()
            pages += 1
    return runs, pages
