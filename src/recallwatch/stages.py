"""Stage logic behind the MCP tools: what agents read, and the checks on what they save.

Everything an agent saves is validated here; errors are returned to the agent so it
can fix them. Code-side rules (code-verified matches, severity floors, fact checks,
the medicine rule) are enforced here, not left to the model.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import ValidationError

from . import config, facts
from .schemas import (GROUPS, SEV_RANK, Item, MatchesStage, Pair, Recall, ReportStage,
                      RiskStage, Watchlist)


def _norm_ws(s: str) -> str:
    s = s.replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


class Run:
    def __init__(self, run_dir: Path):
        self.dir = Path(run_dir)
        self.recalls = {r["recall_id"]: Recall.model_validate(r)
                        for r in json.loads((self.dir / "recalls.json").read_text())}
        self.pairs: dict[str, Pair] = {}
        for group, plist in json.loads((self.dir / "pairs.json").read_text()).items():
            for p in plist:
                self.pairs[p["pair_id"]] = Pair.model_validate(p)
        self.watchlist = Watchlist.model_validate_json((self.dir / "watchlist.json").read_text())
        self.items = {i.item_id: i for i in self.watchlist.items}
        self.worth_ids: list[str] = json.loads((self.dir / "worth_candidates.json").read_text())

    # ---------- files ----------
    def path(self, stage: str) -> Path:
        return self.dir / f"{stage}.json"

    def load(self, stage: str) -> dict | None:
        p = self.path(stage)
        return json.loads(p.read_text()) if p.exists() else None

    def write(self, stage: str, data: dict) -> None:
        self.path(stage).write_text(json.dumps(data, indent=2, ensure_ascii=False))

    # ---------- helpers ----------
    def group_pairs(self, group: str) -> list[Pair]:
        return [p for p in self.pairs.values() if p.group == group]

    def recall_view(self, r: Recall, item: Item | None = None, detail: bool = False) -> dict:
        vehicles = r.vehicles
        if item and item.category == "vehicle":
            vehicles = [v for v in vehicles if v.make.lower() == item.make.lower()]
        view = {
            "recall_id": r.recall_id, "title": r.title, "official_page": r.url,
            "publisher": r.publisher, "category": r.category, "company": r.company,
            "brands": r.brands, "official_class": r.official_class, "published": r.published,
            "last_updated": r.last_updated, "provinces": r.provinces,
            "affected_products": [p.model_dump(exclude_defaults=True) for p in r.products][:40],
            # the table is already parsed into affected_products; keep only a short excerpt of the text
            "affected_text": r.affected_text[:600] if r.products else r.affected_text[:2500],
            "vehicles": [v.model_dump() for v in vehicles][:40],
            "issue": r.issue[:1200], "what_to_do": r.what_to_do[:800],
            "details_available": r.details_available,
        }
        if detail:
            view["phones"] = r.phones
            view["full_text"] = r.raw_text[:5000]
        return view

    def item_view(self, item: Item) -> dict:
        d = item.model_dump(exclude_defaults=True)
        d["label"] = item.label()
        return d

    def quote_source(self, r: Recall) -> str:
        bits = [r.title, r.raw_text, r.affected_text, r.issue, r.what_to_do]
        for p in r.products:
            bits += [p.brand, p.name, p.size, *p.upcs, *p.models, *p.codes]
        bits += [f"{v.year} {v.make} {v.model}" for v in r.vehicles]
        return _norm_ws(" ".join(bits))


# ---------------- reads for agents ----------------

PAGE_CHAR_BUDGET = 20_000   # larger tool results are moved to a file the agents can't read


def find_candidates(run: Run, group: str, page: int = 1) -> dict:
    """Pairs reference items and recalls by id; each recall's text is sent once per page.
    Large groups are split into pages that fit the tool-output limit."""
    if group not in GROUPS:
        return {"error": f"group must be one of {GROUPS}"}
    pairs = run.group_pairs(group)
    pages: list[list[Pair]] = [[]]
    size = 0
    seen_recalls: set[str] = set()
    for p in pairs:
        cost = 400 + (0 if p.recall_id in seen_recalls else
                      len(json.dumps(run.recall_view(run.recalls[p.recall_id], run.items[p.item_id]))))
        if pages[-1] and size + cost > PAGE_CHAR_BUDGET:
            pages.append([])
            size, seen_recalls = 0, set()
            cost = 400 + len(json.dumps(run.recall_view(run.recalls[p.recall_id], run.items[p.item_id])))
        pages[-1].append(p)
        seen_recalls.add(p.recall_id)
        size += cost
    page = max(1, min(page, len(pages)))
    chunk = pages[page - 1]
    items = {p.item_id: run.item_view(run.items[p.item_id]) for p in chunk}
    recalls = {p.recall_id: run.recall_view(run.recalls[p.recall_id], run.items[p.item_id]) for p in chunk}
    return {
        "group": group, "household_province": run.watchlist.household.province,
        "page": page, "pages": len(pages), "next_page": page + 1 if page < len(pages) else None,
        "total_pairs": len(pairs),
        "pairs": [{"pair_id": p.pair_id, "item_id": p.item_id, "recall_id": p.recall_id,
                   "why_code_flagged_it": p.why_candidate, "exact_code_found_by_code": p.code_found,
                   "sold_outside_your_province": p.outside_province} for p in chunk],
        "items": items, "recalls": recalls,
    }


def get_matches(run: Run) -> dict:
    matches = []
    for g in GROUPS:
        stage = run.load(f"matches_{g}")
        if not stage:
            continue
        for v in stage["verdicts"]:
            if v["verdict"] == "no_match":
                continue
            p = run.pairs[v["pair_id"]]
            r = run.recalls[p.recall_id]
            matches.append({
                "pair_id": p.pair_id, "verdict": v["verdict"], "code_verified": v["code_verified"],
                "reason": v["reason"], "your_item": run.item_view(run.items[p.item_id]),
                "recall_id": r.recall_id, "recall_title": r.title, "category": r.category,
                "official_class": r.official_class, "issue": r.issue[:600],
                "severity_floor": r.severity_floor, "floor_reason": r.floor_reason,
                "last_updated": r.last_updated,
            })
    worth = [{
        "recall_id": r.recall_id, "title": r.title, "category": r.category,
        "severity_floor": r.severity_floor, "floor_reason": r.floor_reason, "issue": r.issue[:300],
    } for r in (run.recalls[i] for i in run.worth_ids)]
    return {"household": run.watchlist.household.model_dump(), "watch_categories": run.watchlist.watch_categories,
            "matches": matches, "worth_knowing_candidates": worth,
            "max_worth_knowing": config.settings()["report"]["max_worth_knowing"]}


def get_risk(run: Run) -> dict:
    risk = run.load("risk")
    if not risk:
        return {"error": "risk stage not saved yet"}
    verdicts = _all_verdicts(run)
    entries = []
    for e in risk["entries"]:
        pairs = [run.pairs[pid] for pid in e["pair_ids"]]
        item = run.items[pairs[0].item_id]
        recalls = [run.recalls[p.recall_id] for p in pairs]
        entries.append({
            "entry_id": e["entry_id"], "severity": e["severity"], "severity_reason": e["severity_reason"],
            "your_item": run.item_view(item),
            "verdicts": [{k: verdicts[p.pair_id][k] for k in ("verdict", "code_verified", "evidence_quote", "reason")}
                         | {"sold_outside_your_province": p.outside_province} for p in pairs],
            "recalls": [run.recall_view(r, item, detail=True) for r in recalls],
            "medicine_rule_applies": facts.is_medicine(recalls, item),
        })
    worth = [{"recall_id": w["recall_id"], "severity": w["severity"], "reason": w["reason"],
              "recall": run.recall_view(run.recalls[w["recall_id"]], detail=True)} for w in risk.get("worth_knowing", [])]
    return {"entries": entries, "worth_knowing": worth, "medicine_first_step": config.MEDICINE_STEP}


def _all_verdicts(run: Run) -> dict[str, dict]:
    out = {}
    for g in GROUPS:
        stage = run.load(f"matches_{g}")
        for v in (stage or {}).get("verdicts", []):
            out[v["pair_id"]] = v
    return out


# ---------------- saves (validated) ----------------

def save_stage(run: Run, stage: str, data: dict) -> dict:
    try:
        if stage.startswith("matches_"):
            return _save_matches(run, stage.removeprefix("matches_"), data)
        if stage == "risk":
            return _save_risk(run, data)
        if stage == "report":
            return _save_report(run, data)
    except ValidationError as exc:
        return {"ok": False, "errors": [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]}
    return {"ok": False, "errors": [f"unknown stage {stage!r}; use matches_<group>, risk or report"]}


def _save_matches(run: Run, group: str, data: dict) -> dict:
    data = {**data, "group": group}
    stage = MatchesStage.model_validate(data)
    expected = {p.pair_id for p in run.group_pairs(group)}
    got = [v.pair_id for v in stage.verdicts]
    errors = []
    if missing := expected - set(got):
        errors.append(f"missing verdicts for: {sorted(missing)}")
    if unknown := set(got) - expected:
        errors.append(f"unknown pair ids: {sorted(unknown)}")
    if len(got) != len(set(got)):
        errors.append("each pair needs exactly one verdict")
    for v in stage.verdicts:
        if v.pair_id not in expected:
            continue
        r = run.recalls[run.pairs[v.pair_id].recall_id]
        if v.verdict != "no_match":
            if not v.evidence_quote:
                errors.append(f"{v.pair_id}: evidence_quote is required for '{v.verdict}'")
            elif _norm_ws(v.evidence_quote).strip(" .\"'") not in run.quote_source(r):
                errors.append(f"{v.pair_id}: evidence_quote is not word-for-word in the recall text")
    if errors:
        return {"ok": False, "errors": errors}

    notes = []
    for v in stage.verdicts:
        p = run.pairs[v.pair_id]
        if p.code_found:
            if v.verdict == "no_match":
                v.verdict, v.overridden = "check_label", True
                notes.append(f"{v.pair_id}: code found '{p.code_found}' in the recall, so it's shown as check_label")
            else:
                if v.verdict != "confirmed":
                    v.overridden = True
                v.verdict, v.code_verified = "confirmed", True
    run.write(f"matches_{group}", stage.model_dump())
    return {"ok": True, "saved": f"matches_{group}", "code_overrides": notes,
            "counts": {k: sum(v.verdict == k for v in stage.verdicts)
                       for k in ("confirmed", "likely", "check_label", "no_match")}}


def _save_risk(run: Run, data: dict) -> dict:
    stage = RiskStage.model_validate(data)
    verdicts = _all_verdicts(run)
    required = {pid for pid, v in verdicts.items() if v["verdict"] != "no_match"}
    errors = []
    covered: list[str] = []
    ids = [e.entry_id for e in stage.entries]
    if len(ids) != len(set(ids)):
        errors.append("entry_id values must be unique")
    for e in stage.entries:
        for pid in e.pair_ids:
            if pid not in required:
                errors.append(f"{e.entry_id}: {pid} is not a match (unknown or no_match)")
        covered += e.pair_ids
        valid = [pid for pid in e.pair_ids if pid in run.pairs]
        if len({run.pairs[pid].item_id for pid in valid}) > 1:
            errors.append(f"{e.entry_id}: an entry must be about one of your items")
        floors = [run.recalls[run.pairs[pid].recall_id].severity_floor for pid in valid]
        top = max(floors, key=SEV_RANK.get, default="info")
        if SEV_RANK[e.severity] < SEV_RANK[top]:
            errors.append(f"{e.entry_id}: severity '{e.severity}' is below the code floor '{top}'")
    if missing := required - set(covered):
        errors.append(f"matches not in any entry: {sorted(missing)}")
    if len(covered) != len(set(covered)):
        errors.append("each match belongs to exactly one entry")
    limit = config.settings()["report"]["max_worth_knowing"]
    if len(stage.worth_knowing) > limit:
        errors.append(f"at most {limit} worth_knowing items")
    for w in stage.worth_knowing:
        if w.recall_id not in run.worth_ids:
            errors.append(f"worth_knowing {w.recall_id} is not one of the candidates")
        elif SEV_RANK[w.severity] < SEV_RANK[run.recalls[w.recall_id].severity_floor]:
            errors.append(f"worth_knowing {w.recall_id}: severity below the code floor")
    if errors:
        return {"ok": False, "errors": errors}
    run.write("risk", stage.model_dump())
    return {"ok": True, "saved": "risk", "entries": len(stage.entries), "worth_knowing": len(stage.worth_knowing)}


def _entry_text(e) -> str:
    return " ".join([e.headline, e.whats_wrong, e.is_mine_affected, " ".join(e.what_to_do_now), e.remedy,
                     e.contact_phone or "", e.contact_url or ""])


def _save_report(run: Run, data: dict) -> dict:
    stage = ReportStage.model_validate(data)
    risk = run.load("risk")
    if not risk:
        return {"ok": False, "errors": ["save the risk stage first"]}
    risk_entries = {e["entry_id"]: e for e in risk["entries"]}
    errors = []
    got = [e.entry_id for e in stage.entries]
    if set(got) != set(risk_entries) or len(got) != len(set(got)):
        errors.append(f"write exactly one report entry per risk entry: {sorted(risk_entries)}")
    for e in stage.entries:
        if e.entry_id not in risk_entries:
            continue
        pairs = [run.pairs[pid] for pid in risk_entries[e.entry_id]["pair_ids"]]
        item = run.items[pairs[0].item_id]
        recalls = [run.recalls[p.recall_id] for p in pairs]
        errors += [f"{e.entry_id}: {msg}" for msg in facts.check(_entry_text(e), recalls, item)]
        if facts.is_medicine(recalls, item) and e.what_to_do_now[0].strip() != config.MEDICINE_STEP:
            errors.append(f"{e.entry_id}: the first 'what_to_do_now' step must be exactly: {config.MEDICINE_STEP!r}")
    wk_ids = {w["recall_id"] for w in risk.get("worth_knowing", [])}
    if {w.recall_id for w in stage.worth_knowing} != wk_ids:
        errors.append(f"write one worth_knowing note for each of: {sorted(wk_ids)}")
    for w in stage.worth_knowing:
        if w.recall_id in run.recalls:
            errors += [f"worth_knowing {w.recall_id}: {msg}"
                       for msg in facts.check(f"{w.headline} {w.summary}", [run.recalls[w.recall_id]], None)]
    if errors:
        return {"ok": False, "errors": errors}
    run.write("report", stage.model_dump())
    return {"ok": True, "saved": "report", "entries": len(stage.entries)}


# ---------------- director check ----------------

def validate_stage(run: Run, stage: str) -> dict:
    if stage == "matches":
        groups = [g for g in GROUPS if run.group_pairs(g)]
        missing = [g for g in groups if not run.path(f"matches_{g}").exists()]
        return {"ok": not missing, "groups_with_candidates": groups, "missing": missing}
    if stage in ("risk", "report"):
        ok = run.path(stage).exists()
        return {"ok": ok, "errors": [] if ok else [f"{stage} has not been saved (or failed validation)"]}
    return {"ok": False, "errors": ["stage must be matches, risk or report"]}
