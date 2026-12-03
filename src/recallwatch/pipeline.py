"""Before the agents: download recalls, apply severity floors, prefilter, write the run folder."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import httpx

from . import config, match, severity, state
from .schemas import Recall, Watchlist
from .sources import hc, tc


def _dedupe_tc(recalls: list[Recall]) -> list[Recall]:
    """Car-seat/tire recalls can come from both the index pages and the CSVs; keep the page."""
    from_pages = set()
    for r in recalls:
        if r.publisher == "TC" and r.recall_id.startswith("HC-"):
            m = re.search(r"Recall - (\d{6,})", r.title)
            if m:
                from_pages.add(m.group(1))
    return [r for r in recalls if not (r.recall_id.startswith("TC-") and r.recall_id[3:] in from_pages)]


def prepare(run_dir: Path, wl: Watchlist, since: date, today: date, is_example: bool, log=print) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    sources_ok: dict[str, bool] = {}
    recalls: list[Recall] = []
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, follow_redirects=True) as client:
        log("Downloading Health Canada / CFIA recalls…")
        try:
            recalls += hc.load_recalls(client, since, log)
            sources_ok["Health Canada / CFIA"] = True
        except Exception as exc:
            log(f"  Health Canada / CFIA failed: {exc}")
            sources_ok["Health Canada / CFIA"] = False
        log("Downloading Transport Canada vehicle recalls…")
        try:
            recalls += tc.load_recalls(client, since, today, log)
            sources_ok["Transport Canada"] = True
        except Exception as exc:
            log(f"  Transport Canada failed: {exc}")
            sources_ok["Transport Canada"] = False

    recalls = [severity.apply(r) for r in _dedupe_tc(recalls)]
    by_id = {r.recall_id: r for r in recalls}

    seen = state.load_seen()
    pairs = match.build_pairs(wl, recalls)
    skipped = 0
    for g, plist in pairs.items():
        kept = []
        for p in plist:
            r = by_id[p.recall_id]
            prev = seen["pairs"].get(state.pair_key(p.item_id, p.recall_id))
            if prev is not None and prev == r.last_updated:
                skipped += 1
                continue
            if prev is not None:
                p.why_candidate.append("recall was UPDATED since it was last checked")
            kept.append(p)
        for n, p in enumerate(kept, 1):
            p.pair_id = f"{g}-{n}"
        pairs[g] = kept

    paired = {p.recall_id for plist in pairs.values() for p in plist}
    worth = [r for r in match.worth_knowing_candidates(wl, recalls, paired)
             if seen["worth"].get(r.recall_id) != r.last_updated]

    (run_dir / "recalls.json").write_text(json.dumps([r.model_dump() for r in recalls], ensure_ascii=False))
    (run_dir / "pairs.json").write_text(json.dumps({g: [p.model_dump() for p in pl] for g, pl in pairs.items()}, indent=1))
    (run_dir / "worth_candidates.json").write_text(json.dumps([r.recall_id for r in worth]))
    (run_dir / "watchlist.json").write_text(wl.model_dump_json(indent=1))
    meta = {
        "today": today.isoformat(), "since": since.isoformat(), "is_example": is_example,
        "sources_ok": sources_ok, "recall_count": len(recalls),
        "recalls_by_group": {g: sum(r.group == g for r in recalls) for g in ("consumer", "food", "health", "vehicles")},
        "items_checked": len(wl.items),
        "pairs_by_group": {g: len(pl) for g, pl in pairs.items()},
        "already_checked_pairs_skipped": skipped,
        "worth_candidates": len(worth),
        "details_unavailable": sum(not r.details_available for r in recalls),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def record_seen(run_dir: Path) -> None:
    """After a successful run: remember every judged pair and shown worth-knowing recall."""
    seen = state.load_seen()
    recalls = {r["recall_id"]: r for r in json.loads((run_dir / "recalls.json").read_text())}
    pairs = json.loads((run_dir / "pairs.json").read_text())
    for plist in pairs.values():
        for p in plist:
            seen["pairs"][state.pair_key(p["item_id"], p["recall_id"])] = recalls[p["recall_id"]]["last_updated"]
    risk_path = run_dir / "risk.json"
    if risk_path.exists():
        for w in json.loads(risk_path.read_text()).get("worth_knowing", []):
            seen["worth"][w["recall_id"]] = recalls[w["recall_id"]]["last_updated"]
    state.save_seen(seen)
