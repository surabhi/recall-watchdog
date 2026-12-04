"""The code-only steps around the agents in one `recallwatch run`, plus `recallwatch clean`.

prepare (before the matcher): download every source, apply severity floors, write the frozen run folder the
agents read. finish_matching (after the matcher): turn its saved matches into numbered pairs and pick
worth-knowing candidates. After a complete run: record_seen / record_open update the long-lived state in
data/ (seen.json, open_matches.json); snapshot_open copies what's still open into every run's report.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import httpx

from . import catalog, config, match, severity, state
from .schemas import GROUPS, MatchVerdict, Pair, Recall, Watchlist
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


# WHAT: The recalls the matcher must read: all of them if any item is new; otherwise only recall versions
#       (recall_id + last_updated) not yet checked on a successful run.
# WHY:  A new item has never been compared with anything, while unchanged recalls were already compared
#       with every existing item, so re-sending them would only cost usage. This is what makes a quiet
#       week cost no Claude usage at all (an empty list skips the matcher in main.cmd_run).
# WHO CALLS: prepare, with seen.json (state.load_seen) and the ids in state.json (state.known_items).
# REVIEW(H2): once a version is recorded as seen, existing items are never compared with it again, so a
#       single matcher miss is permanent. Add a deterministic tripwire and a matcher eval.
def select_to_match(recalls: list[Recall], item_ids: list[str], seen: dict, known_items: set[str]) -> list[Recall]:
    if set(item_ids) - known_items:
        return recalls
    return [r for r in recalls if seen["recalls"].get(r.recall_id) != r.last_updated]


# WHAT: The code-only part before the agents. Downloads every source (each may fail on its own), applies
#       severity floors, and picks the recalls to match: all of them when the watchlist has new items,
#       otherwise only recall versions not yet checked on a successful run. Then writes recalls.json, the
#       compact catalog (catalog.jsonl + catalog_ids.json), an empty pairs.json, an empty worth-knowing
#       candidate list (filled by finish_matching from the matcher's tags), watchlist.json and meta.json.
# WHY:  The agents never fetch anything. They work from this frozen snapshot, so a slow source can't stall
#       an agent, every run can be replayed, and sources_ok drives the "couldn't be checked" warning
#       (never a false "no recalls"). Skipping recall versions already checked keeps weekly runs small.
#       Each source is wrapped separately so one agency being down still yields a (flagged) report.
#       Returns meta, which main.cmd_run uses to decide whether to call the matcher at all.
# WHO CALLS: main.cmd_run (step 3), after receipts are read and the watchlist is merged.
def prepare(run_dir: Path, wl: Watchlist, since: date, today: date, is_example: bool, log=print) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    sources_ok: dict[str, bool] = {}
    recalls: list[Recall] = []
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, follow_redirects=True) as client:
        log("Downloading Health Canada / CFIA recalls…")
        try:
            hc_recalls = hc.load_recalls(client, since, log)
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
            try:
                # Cached index when the HC step succeeded. REVIEW(L6): if the HC download failed, this
                # tries the 16 MB download again.
                urls = hc.tc_recall_urls(hc.fetch_index(client))
            except Exception:
                urls = {}                                          # fall back to the TC database page
            recalls += tc.load_recalls(client, since, today, log, urls)
            sources_ok["Transport Canada"] = True
        except Exception as exc:
            log(f"  Transport Canada failed: {exc}")
            sources_ok["Transport Canada"] = False

    recalls = [severity.apply(r) for r in _dedupe_tc(recalls)]

    # Which recalls the matcher reads: a new item must be checked against everything in the window;
    # otherwise a recall version already checked against all the current items is skipped.
    seen = state.load_seen()
    to_match = select_to_match(recalls, [i.item_id for i in wl.items], seen, state.known_items())
    catalog_text = catalog.build_catalog(to_match)


    # The run folder: the only data the MCP tools (and therefore the agents) can see.
    (run_dir / "recalls.json").write_text(json.dumps([r.model_dump() for r in recalls], ensure_ascii=False))
    (run_dir / "catalog.jsonl").write_text(catalog_text)
    (run_dir / "catalog_ids.json").write_text(json.dumps([r.recall_id for r in to_match]))
    (run_dir / "pairs.json").write_text(json.dumps({g: [] for g in GROUPS}))
    # Worth-knowing candidates come from the matcher's watched-category tags (finish_matching); none yet.
    (run_dir / "worth_candidates.json").write_text("[]")
    (run_dir / "watchlist.json").write_text(wl.model_dump_json(indent=1))
    meta = {
        "today": today.isoformat(), "since": since.isoformat(), "is_example": is_example,
        "sources_ok": sources_ok, "recall_count": len(recalls),
        "recalls_by_group": {g: sum(r.group == g for r in recalls) for g in GROUPS},   # metrics only
        "items_checked": len(wl.items),
        "recalls_to_match": len(to_match),
        "already_checked_recalls_skipped": len(recalls) - len(to_match),
        "catalog_chars": len(catalog_text),
        "pairs_by_group": {g: 0 for g in GROUPS},
        "matches_found": 0,
        "already_checked_pairs_skipped": 0,
        "worth_candidates": 0,
        "details_unavailable": sum(not r.details_available for r in recalls),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: After the matcher's call, turn its saved matches (matches_agent.json) into pairs. Drops a match
#       already reported against the same recall version, marks one whose recall was updated since,
#       numbers pairs per group ("food-1"), adds the province flag, and writes pairs.json + matches.json.
#       Then turns the matcher's watched-category tags into worth-knowing candidates and updates meta.json.
# WHY:  Pair ids, the "already reported" filter and province facts are code decisions, not the model's.
#       The risk-analyst, action-writer and renderer then read one consistent set of pairs. The matcher's
#       save was already validated (ids exist, quotes are word-for-word) by stages._save_matches, so this
#       trusts its shape. Returns the updated meta (pair and worth-knowing counts decide if the director runs).
# WHO CALLS: main.cmd_run (step 4a), only after stages.validate_stage(..., "matches") reports ok.
def finish_matching(run_dir: Path) -> dict:
    meta = json.loads((run_dir / "meta.json").read_text())
    wl = Watchlist.model_validate_json((run_dir / "watchlist.json").read_text())
    recalls = {r["recall_id"]: Recall.model_validate(r) for r in json.loads((run_dir / "recalls.json").read_text())}
    saved = json.loads((run_dir / "matches_agent.json").read_text())
    agent = saved["matches"]
    seen = state.load_seen()

    pairs: dict[str, list[Pair]] = {g: [] for g in GROUPS}
    verdicts: list[MatchVerdict] = []
    skipped = 0
    for m in agent:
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
    paired = {m["recall_id"] for m in agent}
    tagged = [w["recall_id"] for w in saved.get("worth_knowing", [])]
    worth = [r.recall_id for r in match.worth_knowing_candidates(recalls, tagged, paired, seen["worth"])]
    (run_dir / "worth_candidates.json").write_text(json.dumps(worth))

    meta.update({"pairs_by_group": {g: len(pl) for g, pl in pairs.items()}, "matches_found": len(agent),
                 "already_checked_pairs_skipped": skipped, "worth_candidates": len(worth)})
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


# WHAT: After a successful run, store the recall versions the matcher checked, each reported match's
#       recall version, and each shown worth-knowing recall's version, in seen.json.
# WHY:  The next run sends the matcher only new or updated recalls (unless new items were added) and
#       doesn't re-report a match whose recall hasn't changed; it stays visible under "Still open" (see
#       record_open). Recalls known only from their summary aren't recorded, so they're matched again once
#       their full page can be read.
# WHO CALLS: main._finish, only when the run was complete (ok=True) and every source downloaded.
def record_seen(run_dir: Path) -> None:
    """After a successful run: remember checked recall versions, reported matches and worth-knowing recalls."""
    seen = state.load_seen()
    recalls = {r["recall_id"]: r for r in json.loads((run_dir / "recalls.json").read_text())}
    for rid in json.loads((run_dir / "catalog_ids.json").read_text()):
        if recalls[rid]["details_available"]:   # summary-only recalls are matched again once the page can be read
            seen["recalls"][rid] = recalls[rid]["last_updated"]
    for plist in json.loads((run_dir / "pairs.json").read_text()).values():
        for p in plist:
            seen["matched"][state.pair_key(p["item_id"], p["recall_id"])] = recalls[p["recall_id"]]["last_updated"]
    # REVIEW(M1): taken from risk.json (picked), not report.json (shown); a failed report loses them.
    risk_path = run_dir / "risk.json"
    if risk_path.exists():
        for w in json.loads(risk_path.read_text()).get("worth_knowing", []):
            seen["worth"][w["recall_id"]] = recalls[w["recall_id"]]["last_updated"]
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


# WHAT: Delete run folders (runs/YYYY-MM-DD...) and cached recall pages older than `days`. Reports in
#       output/, the watchlist and data/*.json state are never touched. Returns (run folders, pages) deleted.
# WHY:  `recallwatch clean`: run folders (2 MB+ each) and cached pages otherwise grow forever. Anything
#       still needed is downloaded again; old runs only matter for debugging. Run age comes from the
#       folder name (not mtime), so copying the repo doesn't make old runs look new.
# WHO CALLS: main.main for `recallwatch clean [--days N]` (default 180).
def clean(days: int, today: date | None = None) -> tuple[int, int]:
    import shutil   # REVIEW(U4): move to the module's imports
    import time
    cutoff = (today or date.today()).toordinal() - days
    runs = 0
    for d in config.RUNS_DIR.glob("*") if config.RUNS_DIR.exists() else []:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", d.name)
        if d.is_dir() and m and date.fromisoformat(m.group(1)).toordinal() < cutoff:
            shutil.rmtree(d)
            runs += 1
    pages = 0
    pages_dir = config.CACHE_DIR / "hc_pages"
    limit = time.time() - days * 86400
    for f in pages_dir.glob("*.html") if pages_dir.exists() else []:
        if f.stat().st_mtime < limit:
            f.unlink()
            pages += 1
    return runs, pages
