"""The code-only steps around the agents in one `recallwatch run`, plus `recallwatch clean`.

prepare (before the matcher): download every source, apply severity floors, write the frozen run folder the
agents read. finish_matching (after the matcher): turn its saved matches into numbered pairs and pick
worth-knowing candidates. After a run whose matching finished: record_seen / record_open update the
long-lived state in data/ (seen.json, open_matches.json); snapshot_open copies what's still open into every
run's report; clean prunes old run folders and cached pages.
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
from .schemas import GROUPS, Item, MatchVerdict, Pair, Recall, Watchlist
from .sources import hc, tc


# WHAT: Drop CSV-sourced TC recalls that also came in as a Health Canada page (car seats, tires).
# WHY:  The same recall would otherwise be matched and reported twice (verified: tire recall 2026546 is
#       in both). The page version is kept because it has the parsed products table and phone numbers.
#       The CSV row is recognised by the TC recall number that appears in the page title ("Recall - 2026546").
# WHO CALLS: prepare, on the combined Health Canada + Transport Canada list before severity floors.
def _dedupe_tc(recalls: list[Recall]) -> list[Recall]:
    """Car-seat/tire recalls can come from both the index pages and the CSVs; keep the page."""
    from_pages = set()
    for r in recalls:
        if r.publisher == "TC" and r.recall_id.startswith("HC-"):
            m = re.search(r"Recall - (\d{6,})", r.title)
            if m:
                from_pages.add(m.group(1))
    return [r for r in recalls if not (r.recall_id.startswith("TC-") and r.recall_id[3:] in from_pages)]


# WHAT: Largest share of Health Canada / CFIA detail pages that may fail before the source counts as failed.
# WHY:  A few broken pages are normal (they're matched on their summary and re-checked next run). Many
#       failures mean the site is blocking or down, and a report built mostly from summaries shouldn't
#       look like a normal, complete check.
MAX_DETAIL_FAILURE_SHARE = 0.2


# WHAT: How many runs a recall known only from its summary is matched before it counts as checked.
# WHY:  Review B2: a page that never loads used to send its recall to the matcher on every run, so a quiet
#       week was never free. After this many tries the summary version is recorded; if the page later
#       loads, its version changes (see version) and it is matched once more with full details.
SUMMARY_TRIES = 3


# WHAT: The version string recorded in seen.json for a recall: its last-updated date, plus "|summary" when
#       only the index summary was available.
# WHY:  A summary-only check and a full-page check of the same notice are different checks: the full page
#       can name codes and models the summary doesn't, so it must be matched again once it loads.
# WHO CALLS: select_to_match and record_seen.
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
# WHO CALLS: prepare, with seen.json (state.load_seen) and the ids in state.json (state.known_items).
# REVIEW(H2): once a version is recorded as seen, existing items are never compared with it again, so a
#       single matcher miss is permanent. Add a deterministic tripwire and a matcher eval.
def select_to_match(recalls: list[Recall], items: list[Item], seen: dict, known_items: set[str],
                    today: date) -> list[tuple[Recall, bool]]:
    start = new_item_start(items, known_items, today)
    out = []
    for r in recalls:
        is_new = seen["recalls"].get(r.recall_id) != version(r)
        if is_new or (start and (r.last_updated or "") >= start.isoformat()):
            out.append((r, is_new))
    return out


# WHAT: The code-only part before the agents. Downloads every source (each may fail on its own), applies
#       severity floors, and picks the recalls to match (select_to_match). Writes recalls.json (only the
#       recalls this run can use: the catalog plus those of pending write-ups), the compact catalog
#       (catalog.jsonl + catalog_ids.json), pending.json, an empty pairs.json, an empty worth-knowing
#       candidate list (filled by finish_matching from the matcher's tags), watchlist.json and meta.json.
# WHY:  The agents never fetch anything. They work from this frozen snapshot, so a slow source can't stall
#       an agent, every run can be replayed, and sources_ok drives the "couldn't be checked" warning
#       (never a false "no recalls"). Each source is wrapped separately so one agency being down still yields
#       a (flagged) report. recalls.json used to hold every recall in the window (~2 MB) though nothing
#       downstream reads the others (review I3). The index is downloaded once and shared (review I4).
#       Returns meta, which main.cmd_run uses to decide whether to call the matcher at all.
# WHO CALLS: main.cmd_run (step 3), after receipts are read and the watchlist is merged.
def prepare(run_dir: Path, wl: Watchlist, since: date, today: date, is_example: bool, log=print) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    sources_ok: dict[str, bool] = {}
    recalls: list[Recall] = []
    index = None
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, follow_redirects=True) as client:
        log("Downloading Health Canada / CFIA recalls…")
        try:
            index = hc.fetch_index(client)
            hc_recalls = hc.load_recalls(client, since, log, index=index)
            recalls += hc_recalls
            failed = sum(not r.details_available for r in hc_recalls)
            sources_ok["Health Canada / CFIA"] = failed <= max(3, MAX_DETAIL_FAILURE_SHARE * len(hc_recalls))
            if not sources_ok["Health Canada / CFIA"]:
                log(f"  Health Canada / CFIA: {failed} of {len(hc_recalls)} recall pages couldn't be read; "
                    "counting this source as failed")
        except Exception as exc:  # any failure = source marked failed, run continues with the others
            log(f"  Health Canada / CFIA failed: {exc}")
            sources_ok["Health Canada / CFIA"] = False
        log("Downloading Transport Canada vehicle recalls…")
        try:
            urls = hc.tc_recall_urls(index) if index else {}   # else: links to the TC database page
            recalls += tc.load_recalls(client, since, today, log, urls)
            sources_ok["Transport Canada"] = True
        except Exception as exc:
            log(f"  Transport Canada failed: {exc}")
            sources_ok["Transport Canada"] = False

    recalls = [severity.apply(r) for r in _dedupe_tc(recalls)]

    seen = state.load_seen()
    known = state.known_items()
    selected = select_to_match(recalls, wl.items, seen, known, today)
    to_match = [r for r, _ in selected]
    new_ids = {r.recall_id for r, is_new in selected if is_new}
    new_items = [i.item_id for i in wl.items if i.item_id not in known]
    # Mark the new recall versions only when some are old (included for new items); otherwise every line is new.
    mark_new = len(new_ids) < len(to_match)
    catalog_text = catalog.build_catalog(to_match, new_ids if mark_new else None)

    # Matches whose write-up failed on an earlier run (review I2): redone by the director without matching
    # again, as long as the item is still on the list and the recall is unchanged and still in the window.
    by_id = {r.recall_id: r for r in recalls}
    item_ids = {i.item_id for i in wl.items}
    pending = [p for p in seen["pending"].values()
               if p["item_id"] in item_ids and p["recall_id"] in by_id
               and by_id[p["recall_id"]].last_updated == p.get("last_updated")]
    in_run = {r.recall_id for r in to_match}
    run_recalls = to_match + [by_id[rid] for rid in dict.fromkeys(p["recall_id"] for p in pending) if rid not in in_run]

    # The run folder: the only data the MCP tools (and therefore the agents) can see.
    (run_dir / "recalls.json").write_text(json.dumps([r.model_dump() for r in run_recalls], ensure_ascii=False))
    (run_dir / "catalog.jsonl").write_text(catalog_text)
    (run_dir / "catalog_ids.json").write_text(json.dumps([r.recall_id for r in to_match]))
    (run_dir / "pending.json").write_text(json.dumps(pending, indent=1, ensure_ascii=False))
    (run_dir / "pairs.json").write_text(json.dumps({g: [] for g in GROUPS}))
    # Worth-knowing candidates come from the matcher's watched-category tags (finish_matching); none yet.
    (run_dir / "worth_candidates.json").write_text("[]")
    (run_dir / "watchlist.json").write_text(wl.model_dump_json(indent=1))
    meta = {
        "today": today.isoformat(), "since": since.isoformat(), "is_example": is_example,
        "sources_ok": sources_ok, "recall_count": len(recalls),
        "recalls_by_group": {g: sum(r.group == g for r in recalls) for g in GROUPS},   # metrics only
        "items_checked": len(wl.items),
        "new_items": new_items if mark_new else [],     # the matcher's prompt splits items only when marked
        "recalls_to_match": len(to_match),
        "new_recalls": len(new_ids),
        "already_checked_recalls_skipped": len(recalls) - len(new_ids),
        "pending_writeups": len(pending),
        "catalog_chars": len(catalog_text),
        "pairs_by_group": {g: 0 for g in GROUPS},
        "matches_found": 0,
        "already_checked_pairs_skipped": 0,
        "worth_candidates": 0,
        "details_unavailable": sum(not r.details_available for r in recalls),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: After the matcher (or instead of it, when there was nothing new to match), turn its saved matches
#       (matches_agent.json, if any) plus earlier matches still waiting for a write-up (pending.json) into
#       pairs. Drops a match already reported against the same recall version, marks one whose recall was
#       updated since, numbers pairs per group ("food-1"), adds the province flag, and writes pairs.json +
#       matches.json. Then turns the matcher's watched-category tags into worth-knowing candidates.
# WHY:  Pair ids, the "already reported" filter and province facts are code decisions, not the model's.
#       The risk-analyst, action-writer and renderer then read one consistent set of pairs. The matcher's
#       save was already validated (ids exist, quotes are word-for-word) by stages._save_matches, and
#       pending matches passed that check on the run that found them. Returns the updated meta (pair and
#       worth-knowing counts decide if the director runs).
# WHO CALLS: main.cmd_run (step 4a), after the matcher's save validated or when the matcher was skipped.
def finish_matching(run_dir: Path) -> dict:
    meta = json.loads((run_dir / "meta.json").read_text())
    wl = Watchlist.model_validate_json((run_dir / "watchlist.json").read_text())
    recalls = {r["recall_id"]: Recall.model_validate(r) for r in json.loads((run_dir / "recalls.json").read_text())}
    agent_path = run_dir / "matches_agent.json"
    saved = json.loads(agent_path.read_text()) if agent_path.exists() else {"matches": [], "worth_knowing": []}
    agent = saved["matches"]
    pending_path = run_dir / "pending.json"
    pending = json.loads(pending_path.read_text()) if pending_path.exists() else []
    from_agent = {state.pair_key(m["item_id"], m["recall_id"]) for m in agent}
    candidates = agent + [p for p in pending if state.pair_key(p["item_id"], p["recall_id"]) not in from_agent]
    seen = state.load_seen()

    pairs: dict[str, list[Pair]] = {g: [] for g in GROUPS}
    verdicts: list[MatchVerdict] = []
    skipped = 0
    for m in candidates:
        r = recalls[m["recall_id"]]
        prev = seen["matched"].get(state.pair_key(m["item_id"], r.recall_id))
        if prev is not None and prev == r.last_updated:
            skipped += 1          # reported on an earlier run and the recall hasn't changed
            continue
        g = r.group
        p = Pair(pair_id=f"{g}-{len(pairs[g]) + 1}", group=g, item_id=m["item_id"], recall_id=r.recall_id,
                 outside_province=match.outside_province(r, wl.household.province), updated=prev is not None)
        pairs[g].append(p)
        verdicts.append(MatchVerdict(pair_id=p.pair_id, verdict=m["verdict"],
                                     evidence_quote=m["evidence_quote"], reason=m["reason"]))
    (run_dir / "pairs.json").write_text(json.dumps({g: [p.model_dump() for p in pl] for g, pl in pairs.items()}, indent=1))
    (run_dir / "matches.json").write_text(json.dumps({"verdicts": [v.model_dump() for v in verdicts]},
                                                     indent=1, ensure_ascii=False))

    # Worth knowing: the recalls the matcher put in a watched category, minus anything it matched to an
    # item (new or already reported), anything below an urgent/high floor, and versions already shown.
    paired = {m["recall_id"] for m in candidates}
    tagged = [w["recall_id"] for w in saved.get("worth_knowing", [])]
    worth = [r.recall_id for r in match.worth_knowing_candidates(recalls, tagged, paired, seen["worth"])]
    (run_dir / "worth_candidates.json").write_text(json.dumps(worth))

    meta.update({"pairs_by_group": {g: len(pl) for g, pl in pairs.items()}, "matches_found": len(candidates),
                 "already_checked_pairs_skipped": skipped, "worth_candidates": len(worth)})
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: After a run whose matching finished, update seen.json: the recall versions the matcher checked
#       (a summary-only one after SUMMARY_TRIES runs), and each matched pair: as reported if the write-up was
#       saved (`written`), otherwise as pending, so the next run redoes only the write-up. Worth-knowing
#       recalls are recorded as shown only if the report that shows them was saved.
# WHY:  Saved even when a source failed or the director failed (reviews B1, I2): what was checked stays
#       checked, so a failing source or step no longer makes every later run repeat the ~54k-token matching
#       call, or report the same matches as new again and again. A failed source's window still waits
#       (state.record_success), and its recalls were never downloaded, so they can't be recorded here.
# WHO CALLS: main._finish, whenever matching finished (not after a matching failure or a --dry-run).
def record_seen(run_dir: Path, written: bool = True) -> None:
    seen = state.load_seen()
    recalls = {r["recall_id"]: Recall.model_validate(r) for r in json.loads((run_dir / "recalls.json").read_text())}
    for rid in json.loads((run_dir / "catalog_ids.json").read_text()):
        r = recalls[rid]
        if r.details_available:
            seen["recalls"][rid] = version(r)
            seen["summary_tries"].pop(rid, None)
            continue
        tries = seen["summary_tries"].get(rid, 0) + 1   # summary only: retry the full page a few times first
        if tries >= SUMMARY_TRIES:
            seen["recalls"][rid] = version(r)
            seen["summary_tries"].pop(rid, None)
        else:
            seen["summary_tries"][rid] = tries
    verdicts = {v["pair_id"]: v for v in json.loads((run_dir / "matches.json").read_text())["verdicts"]} \
        if (run_dir / "matches.json").exists() else {}
    for plist in json.loads((run_dir / "pairs.json").read_text()).values():
        for p in plist:
            key = state.pair_key(p["item_id"], p["recall_id"])
            if written:
                seen["matched"][key] = recalls[p["recall_id"]].last_updated
                seen["pending"].pop(key, None)
            else:
                v = verdicts[p["pair_id"]]
                seen["pending"][key] = {"item_id": p["item_id"], "recall_id": p["recall_id"],
                                        "verdict": v["verdict"], "evidence_quote": v["evidence_quote"],
                                        "reason": v["reason"], "last_updated": recalls[p["recall_id"]].last_updated}
    report_path = run_dir / "report.json"
    if written and report_path.exists():
        for w in json.loads(report_path.read_text()).get("worth_knowing", []):
            if w["recall_id"] in recalls:
                seen["worth"][w["recall_id"]] = recalls[w["recall_id"]].last_updated
    state.save_seen(seen)


# WHAT: Write runs/<run>/open_matches.json: earlier-reported, undismissed matches for items still on the
#       watchlist, excluding any matched again in this run (those appear as new entries instead).
# WHY:  The renderer reads only the run folder, so every report (including one from a failed run) can show
#       what is still open, and old reports can be re-rendered exactly. Items removed from the watchlist
#       (or expired receipt items) drop out, since the report is about what the household has now.
# WHO CALLS: main._finish, on every run (complete or failed), before render.render.
def snapshot_open(run_dir: Path) -> list[dict]:
    items = {i.item_id for i in Watchlist.model_validate_json((run_dir / "watchlist.json").read_text()).items}
    pairs_path = run_dir / "pairs.json"
    current = {state.pair_key(p["item_id"], p["recall_id"])
               for pl in json.loads(pairs_path.read_text()).values() for p in pl} if pairs_path.exists() else set()
    still = [v for k, v in state.load_open().items() if v["item_id"] in items and k not in current]
    (run_dir / "open_matches.json").write_text(json.dumps(still, indent=1, ensure_ascii=False))
    return still


# WHAT: After a successful run, add (or refresh) every match reported in this run in open_matches.json,
#       with its headline, severity and official link. Fallback entries are recorded too.
# WHY:  So the match keeps showing under "Still open" on later reports until the user dismisses it.
#       Uses render.build_context so the stored headline/severity are exactly what the report showed;
#       first_reported is preserved across runs so the user can see how long a match has been open.
# WHO CALLS: main._finish, after record_seen, only for a complete run with every source OK.
def record_open(run_dir: Path) -> None:
    # render builds the final entries (agent text or code fallback). REVIEW(U4): there is no import
    # cycle, so this can move to the top of the module. REVIEW(L7): build_context runs 3x per run.
    from . import render
    today = json.loads((run_dir / "meta.json").read_text())["today"]
    open_matches = state.load_open()
    for e in render.build_context(run_dir)["entries"]:
        for item_id, recall_id, title, url in e["matched"]:
            key = state.pair_key(item_id, recall_id)
            prev = open_matches.get(key, {})
            open_matches[key] = {"item_id": item_id, "recall_id": recall_id, "item_label": e["item_label"],
                                 "headline": e["headline"], "severity": e["severity"], "url": url,
                                 "recall_title": title, "first_reported": prev.get("first_reported", today),
                                 "last_reported": today}
    state.save_open(open_matches)


# WHAT: Delete run folders (runs/YYYY-MM-DD...) and cached recall pages older than `days`, and any staged
#       receipt images left in a kept run folder. Reports in output/, the watchlist and data/*.json state are
#       never touched. Returns (run folders, pages) deleted.
# WHY:  Run automatically at the end of every run (review I7), so run folders and cached pages don't grow
#       forever. Anything still needed is downloaded again; old runs only matter for debugging. Run age comes
#       from the folder name (not mtime), so copying the repo doesn't make old runs look new. Staged receipt
#       copies are purchase history and are never needed after a run (review B6).
# WHO CALLS: main._finish (with [runs] keep_days) and `recallwatch clean [--days N]`.
def clean(days: int, today: date | None = None) -> tuple[int, int]:
    cutoff = (today or date.today()).toordinal() - days
    runs = 0
    for d in config.RUNS_DIR.glob("*") if config.RUNS_DIR.exists() else []:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", d.name)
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
