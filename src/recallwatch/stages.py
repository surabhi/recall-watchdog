"""Stage logic behind the MCP tools: what agents read, and the checks on what they save.

Reads: recall_details (matcher), get_matches (risk-analyst), get_risk (action-writer). Saves: save_stage
routes "matches" / "risk" / "report" to a validator; errors go back to the agent to fix and retry.
Code-side rules live here, not in prompts: word-for-word evidence, severity floors, no dropped match,
fact checks on phones/links/numbers, and the medicine rule. validate_stage is the director's gate.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import ValidationError

from . import catalog, config, facts
from .schemas import (
    SEV_RANK,
    AgentMatchesStage,
    Item,
    Match,
    Recall,
    ReportStage,
    RiskStage,
    Watchlist,
    normalize_category,
)


# WHAT: Normalize curly quotes, dashes and whitespace, and lower-case.
# WHY:  The "word-for-word evidence quote" check must not fail just because the model typed ' instead
#       of ’ or collapsed spaces; the words themselves must still match.
# WHO CALLS: Run.quote_source (the recall side) and _save_matches (the quote side), so both are compared
#       in the same normal form.
def _norm_ws(s: str) -> str:
    s = s.replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


# WHAT: In-memory view of one run folder: recalls, the ids in this run's matching catalog, the matches
#       (empty until pipeline.finish_matching writes matches.json), watchlist items, worth-knowing candidate
#       ids, and the stage files the agents have saved.
# WHY:  Every MCP tool works from the same frozen run snapshot written by pipeline.prepare. Recalls and
#       the watchlist are re-validated through Pydantic on load, so a hand-edited run folder fails early.
# WHO CALLS: mcp_server._run (cached per server process) and main.cmd_run (for validate_stage checks).
class Run:
    # WHAT: Load and validate every run-folder file once (matches.json and catalog.jsonl may not exist yet).
    # WHY:  Tools then answer from memory; see mcp_server._run for why reloading per call was too slow.
    # WHO CALLS: Run(...) in mcp_server._run and main.cmd_run.
    def __init__(self, run_dir: Path):
        self.dir = Path(run_dir)
        self.recalls = {
            r["recall_id"]: Recall.model_validate(r) for r in json.loads((self.dir / "recalls.json").read_text())
        }
        done = self.load("matches") or {"matches": [], "worth_candidates": []}
        self.matches: dict[str, Match] = {m["id"]: Match.model_validate(m) for m in done["matches"]}
        self.worth_ids: list[str] = done["worth_candidates"]
        self.watchlist = Watchlist.model_validate_json((self.dir / "watchlist.json").read_text())
        self.items = {i.item_id: i for i in self.watchlist.items}
        cat = self.dir / "catalog.jsonl"
        self.catalog_ids: set[str] = set(catalog.ids(cat.read_text())) if cat.exists() else set()

    # ---------- files ----------
    # WHAT: Path of runs/<run>/<stage>.json.
    # WHY:  Stage files are the typed hand-offs between agents (and the audit record); one naming rule.
    # WHO CALLS: load, write.
    def path(self, stage: str) -> Path:
        return self.dir / f"{stage}.json"

    # WHAT: A stage file as a dict, or None if it hasn't been saved (a failed save never writes it).
    # WHY:  Stage files are always read fresh (never cached), so a re-save mid-run is seen immediately.
    # WHO CALLS: __init__ (matches.json), get_risk, watched_tags, _save_report, validate_stage.
    def load(self, stage: str) -> dict | None:
        p = self.path(stage)
        return json.loads(p.read_text()) if p.exists() else None

    # WHAT: Write a stage file (pretty JSON, non-ASCII kept readable).
    # WHY:  Only called after validation passed, so a file on disk is always a valid stage.
    # WHO CALLS: _save_matches, _save_risk, _save_report.
    def write(self, stage: str, data: dict) -> None:
        self.path(stage).write_text(json.dumps(data, indent=2, ensure_ascii=False))

    # ---------- helpers ----------
    # WHAT: The trimmed recall dict an agent sees. Long fields are capped; vehicle rows are filtered
    #       to the item's make; detail=True adds phone numbers and the full text for the writer.
    # WHY:  Keeps tool outputs under Claude Code's size limit (larger results are moved to a file the
    #       agents can't read) while keeping the fields needed to judge and to quote. Phones and full text
    #       go only to the writer, since only its output is fact-checked against them.
    # WHO CALLS: recall_details (matcher), get_risk (action-writer, detail=True).
    def recall_view(self, r: Recall, item: Item | None = None, detail: bool = False) -> dict:
        vehicles = r.vehicles
        if item and item.category == "vehicle":
            vehicles = [v for v in vehicles if v.make.lower() == item.make.lower()]
        view = {
            "recall_id": r.recall_id,
            "title": r.title,
            "official_page": r.url,
            "publisher": r.publisher,
            "category": r.category,
            "company": r.company,
            "brands": r.brands,
            "official_class": r.official_class,
            "published": r.published,
            "last_updated": r.last_updated,
            "provinces": r.provinces,
            "affected_products": [p.model_dump(exclude_defaults=True) for p in r.products][:40],
            # the table is already parsed into affected_products; keep only a short excerpt of the text
            "affected_text": r.affected_text[:600] if r.products else r.affected_text[:2500],
            "vehicles": [v.model_dump() for v in vehicles][:40],
            "issue": r.issue[:1200],
            "what_to_do": r.what_to_do[:800],
            "details_available": r.details_available,
        }
        if detail:
            view["phones"] = r.phones
            view["full_text"] = r.raw_text[:5000]
        return view

    # WHAT: The item fields an agent sees (non-default fields plus a label).
    # WHY:  Agents only see items that were matched with a recall, never the whole watchlist file. The label
    #       gives them one human-readable name to use in the report.
    # WHO CALLS: get_matches, get_risk.
    def item_view(self, item: Item) -> dict:
        d = item.model_dump(exclude_defaults=True)
        d["label"] = item.label()
        return d

    # WHAT: The recall fields that identify the affected products (title, brands, product rows, vehicle
    #       make + model + year, the full affected-products text), normalized and joined with " | " so a quote
    #       can't span two fields. Not the issue, the instructions or the rest of the page.
    # WHY:  The evidence must show which product is recalled. Review M4: checking against the whole page let
    #       boilerplate ("Recall", "consumer product") count as evidence. These are exactly the fields the
    #       matcher's catalog and recall_details show and its prompt says to quote from.
    # WHO CALLS: _save_matches, once per match.
    def quote_source(self, r: Recall) -> str:
        bits = [r.title, *r.brands, r.affected_text]
        for p in r.products:
            bits += [p.brand, p.name, p.size, *p.upcs, *p.models, *p.codes]
        for v in r.vehicles:
            bits += [f"{v.year or ''} {v.make} {v.model}", f"{v.make} {v.model}"]
        return " | ".join(_norm_ws(b) for b in bits if b)


# WHAT: Is a quote specific enough to identify a product: two or more words, or one code-like token
#       (4+ letters/digits including a digit, e.g. a UPC, model or lot)?
# WHY:  Review M4: a single generic word ("Recall", "Cookies") proves nothing about which product is recalled.
#       Real quotes are product names or codes; a lone brand word ("Cadbury") must come with the product.
#       Limit: a generic multi-word phrase from the title ("recalled due to") still passes.
# WHO CALLS: _save_matches, before the word-for-word check.
def specific_quote(quote: str) -> bool:
    words = quote.split()
    if len(words) >= 2:
        return True
    token = re.sub(r"[^0-9a-z]", "", quote.lower())
    return len(token) >= 4 and any(c.isdigit() for c in token)


# ---------------- reads for agents ----------------

# WHAT: Character budget for one recall_details result.
# WHY:  Claude Code moves tool results of about 60 KB or more to a file; agents without Read could
#       never see them. 20k characters leaves a wide margin.
DETAILS_CHAR_BUDGET = 20_000


# WHAT: Full details (issue, what to do, all affected products, vehicles, text excerpt) for recalls the
#       matcher asks about, up to the size budget; ids that didn't fit are returned in `not_included`.
# WHY:  The matcher's catalog is compact. When a recall is limited by details that aren't in the catalog
#       ("only the 2.0L engine", "best before 2027 AL 25"), the matcher can read the details before deciding.
#       The first recall is always included even if it alone exceeds the budget; unknown ids are reported,
#       not raised, so a typo is something the agent can correct.
# WHO CALLS: mcp_server.recall_details (the recall-matcher's tool).
def recall_details(run: Run, recall_ids: list[str]) -> dict:
    out: dict[str, dict] = {}
    size, not_included, unknown = 0, [], []
    for rid in recall_ids:
        r = run.recalls.get(rid)
        if r is None:
            unknown.append(rid)
            continue
        view = run.recall_view(r)
        cost = len(json.dumps(view, ensure_ascii=False))
        if out and size + cost > DETAILS_CHAR_BUDGET:
            not_included.append(rid)
            continue
        out[rid] = view
        size += cost
    return {"recalls": out, "not_included": not_included, "unknown_ids": unknown}


# WHAT: The risk-analyst's input: every match (confirmed/likely/check_label), with its recall's code
#       severity floor, plus the worth-knowing candidates and household facts.
# WHY:  The analyst sees the floor up front, so it raises severity from the floor and never sets it below.
#       Worth-knowing candidates come with the matcher's watched category and reason, and the report limit,
#       so the analyst can pick the most relevant ones.
# WHO CALLS: mcp_server.get_matches (the risk-analyst's tool).
def get_matches(run: Run) -> dict:
    matches = []
    for m in run.matches.values():
        r = run.recalls[m.recall_id]
        matches.append(
            {
                "match_id": m.id,
                "verdict": m.verdict,
                "updated_since_last_report": m.updated,
                "reason": m.reason,
                "your_item": run.item_view(run.items[m.item_id]),
                "recall_id": r.recall_id,
                "recall_title": r.title,
                "category": r.category,
                "official_class": r.official_class,
                "issue": r.issue[:600],
                "severity_floor": r.severity_floor,
                "floor_reason": r.floor_reason,
                "last_updated": r.last_updated,
            }
        )
    tags = watched_tags(run)
    worth = [
        {
            "recall_id": r.recall_id,
            "title": r.title,
            "category": r.category,
            "watched_category": tags.get(r.recall_id, {}).get("category"),
            "why_in_category": tags.get(r.recall_id, {}).get("reason"),
            "severity_floor": r.severity_floor,
            "floor_reason": r.floor_reason,
            "issue": r.issue[:300],
        }
        for r in (run.recalls[i] for i in run.worth_ids)
    ]
    return {
        "household": run.watchlist.household.model_dump(),
        "watch_categories": run.watchlist.watch_categories,
        "matches": matches,
        "worth_knowing_candidates": worth,
        "max_worth_knowing": config.settings()["report"]["max_worth_knowing"],
    }


# WHAT: The action-writer's input: each risk entry with its item, verdicts, full recall details and
#       whether the medicine rule applies.
# WHY:  Gives the writer every fact it may use (phones, codes, text) and tells it when the
#       pharmacist/doctor first step is required. Its shape mirrors what _save_report checks, so the writer
#       sees exactly the facts it will be checked against.
# WHO CALLS: mcp_server.get_risk (the action-writer's tool).
def get_risk(run: Run) -> dict:
    risk = run.load("risk")
    if not risk:
        return {"error": "risk stage not saved yet"}
    entries = []
    for e in risk["entries"]:
        ms = [run.matches[mid] for mid in e["match_ids"]]
        item = run.items[ms[0].item_id]
        recalls = [run.recalls[m.recall_id] for m in ms]
        entries.append(
            {
                "entry_id": e["entry_id"],
                "severity": e["severity"],
                "severity_reason": e["severity_reason"],
                "your_item": run.item_view(item),
                "verdicts": [
                    {
                        "verdict": m.verdict,
                        "evidence_quote": m.evidence_quote,
                        "reason": m.reason,
                        "sold_outside_your_province": m.outside_province,
                    }
                    for m in ms
                ],
                "recalls": [run.recall_view(r, item, detail=True) for r in recalls],
                "medicine_rule_applies": facts.is_medicine(recalls, item),
            }
        )
    worth = [
        {
            "recall_id": w["recall_id"],
            "severity": w["severity"],
            "reason": w["reason"],
            "recall": run.recall_view(run.recalls[w["recall_id"]], detail=True),
        }
        for w in risk.get("worth_knowing", [])
    ]
    return {"entries": entries, "worth_knowing": worth, "medicine_first_step": config.MEDICINE_STEP}


# WHAT: recall_id -> the matcher's watched-category tag ({recall_id, category, reason}).
# WHY:  The risk-analyst and the report show which watched category a worth-knowing recall is in. Read
#       from the matcher's raw save, since pipeline.finish_matching keeps only the recall ids.
# WHO CALLS: get_matches.
def watched_tags(run: Run) -> dict[str, dict]:
    return {w["recall_id"]: w for w in (run.load("matches_agent") or {}).get("worth_knowing", [])}


# ---------------- saves (validated) ----------------


# WHAT: Route a save to its stage validator and turn Pydantic errors into short, fixable messages.
# WHY:  One write path for every worker agent; errors go back to the agent so it can fix them and retry.
#       Each error is "field.path: message", which agents fix reliably; an unknown stage name is an error too.
# WHO CALLS: mcp_server.save_stage (matcher, risk-analyst and action-writer).
def save_stage(run: Run, stage: str, data: dict) -> dict:
    try:
        if stage == "matches":
            return _save_matches(run, data)
        if stage == "risk":
            return _save_risk(run, data)
        if stage == "report":
            return _save_report(run, data)
    except ValidationError as exc:
        return {"ok": False, "errors": [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]}
    return {"ok": False, "errors": [f"unknown stage {stage!r}; use matches, risk or report"]}


# WHAT: Validate the recall-matcher's output: every item_id is one of the household's items, every
#       recall_id is in this run's catalog, no (item, recall) pair is listed twice (or both matched and ruled
#       out), every evidence quote appears word for word in that recall, and every watched-category tag
#       names one of the household's watch_categories. Saved as matches_agent.json; pipeline.finish_matching
#       turns it into numbered matches after the call.
# WHY:  Matching is done entirely by the model, so code checks that every match points at real data and
#       is grounded in the recall's own words (no invented evidence). Errors go back to the agent to fix.
#       All errors are collected in one pass (not first-error-only), so one retry can fix them all.
# WHO CALLS: save_stage, for stage "matches".
def _save_matches(run: Run, data: dict) -> dict:
    stage = AgentMatchesStage.model_validate(data)
    errors = []
    seen: set[tuple[str, str]] = set()
    for n, m in enumerate(stage.matches):
        where = f"matches[{n}] ({m.item_id} × {m.recall_id})"
        if m.item_id not in run.items:
            errors.append(f"{where}: unknown item_id")
        if m.recall_id not in run.catalog_ids:
            errors.append(f"{where}: recall_id is not in this run's recall list")
            continue
        if (m.item_id, m.recall_id) in seen:
            errors.append(f"{where}: listed twice; give each item+recall pair once")
        seen.add((m.item_id, m.recall_id))
        quote = _norm_ws(m.evidence_quote).strip(" .\"'")
        if not specific_quote(quote):
            errors.append(
                f"{where}: evidence_quote is too short to identify the product; quote at least two words "
                "(e.g. brand and product) or a full UPC, model or lot code"
            )
        elif quote not in run.quote_source(run.recalls[m.recall_id]):
            errors.append(
                f"{where}: evidence_quote is not word-for-word in the recall's title, brands, "
                "affected products or vehicles"
            )
    # Watched-category tags: the category is the matcher's judgment; code checks it is one the household
    # actually watches (case and "_" ignored) and that the recall is real. Severity is filtered later.
    watched = {c.lower(): c for c in run.watchlist.watch_categories}
    tagged: set[str] = set()
    for n, w in enumerate(stage.worth_knowing):
        where = f"worth_knowing[{n}] ({w.recall_id})"
        if not watched:
            errors.append(f"{where}: the household watches no categories; save an empty worth_knowing list")
            break
        if w.recall_id not in run.catalog_ids:
            errors.append(f"{where}: recall_id is not in this run's recall list")
        elif w.recall_id in tagged:
            errors.append(f"{where}: listed twice; give each recall once")
        tagged.add(w.recall_id)
        cat = normalize_category(w.category)
        if cat.lower() not in watched:
            errors.append(
                f"{where}: category {w.category!r} is not one of the watched categories: {sorted(watched.values())}"
            )
        else:
            w.category = watched[cat.lower()]  # store the household's own spelling
    for n, o in enumerate(stage.ruled_out):
        where = f"ruled_out[{n}] ({o.item_id} × {o.recall_id})"
        if o.item_id not in run.items or o.recall_id not in run.catalog_ids:
            errors.append(f"{where}: unknown item_id or recall_id")
        elif (o.item_id, o.recall_id) in seen:
            errors.append(f"{where}: also listed as a match; keep it in one list")
    if errors:
        return {"ok": False, "errors": errors}
    run.write("matches_agent", stage.model_dump())
    return {
        "ok": True,
        "saved": "matches",
        "matches": len(stage.matches),
        "ruled_out": len(stage.ruled_out),
        "worth_knowing": len(stage.worth_knowing),
        "counts": {k: sum(m.verdict == k for m in stage.matches) for k in ("confirmed", "likely", "check_label")},
    }


# WHAT: Validate the risk stage: every match is in exactly one entry, each entry is about one item,
#       entry ids are unique, severity is at least the highest code floor of the entry's recalls, and
#       worth-knowing picks are real candidates within the limit and not below their floor.
# WHY:  The "severity can be raised, never lowered" rule and "no match silently dropped" are enforced in
#       code, whatever the model writes. One item per entry keeps each report card about one thing the
#       household owns (several recalls for one item may share an entry).
# WHO CALLS: save_stage, for stage "risk".
def _save_risk(run: Run, data: dict) -> dict:
    stage = RiskStage.model_validate(data)
    required = set(run.matches)
    errors = []
    covered: list[str] = []
    ids = [e.entry_id for e in stage.entries]
    if len(ids) != len(set(ids)):
        errors.append("entry_id values must be unique")
    for e in stage.entries:
        for mid in e.match_ids:
            if mid not in required:
                errors.append(f"{e.entry_id}: {mid} is not a match")
        covered += e.match_ids
        valid = [run.matches[mid] for mid in e.match_ids if mid in run.matches]
        if len({m.item_id for m in valid}) > 1:
            errors.append(f"{e.entry_id}: an entry must be about one of your items")
        floors = [run.recalls[m.recall_id].severity_floor for m in valid]
        top = max(floors, key=lambda s: SEV_RANK[s], default="info")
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


# WHAT: All of a report entry's text, joined for fact checking.
# WHY:  Every user-facing field is checked, including the phone and URL fields, in one fact-check pass.
# WHO CALLS: _save_report, once per report entry.
def _entry_text(e) -> str:
    return " ".join(
        [
            e.headline,
            e.whats_wrong,
            e.is_mine_affected,
            " ".join(e.what_to_do_now),
            e.remedy,
            e.contact_phone or "",
            e.contact_url or "",
        ]
    )


# WHAT: Validate the report stage: exactly one entry per risk entry; phones, links and numbers must come
#       from the recall or the item (facts.check); a medicine entry must start with MEDICINE_STEP and may
#       not add a stop/discard instruction the recall doesn't give (facts.unsupported_stop_phrases); one
#       worth-knowing note per picked recall, also fact-checked.
# WHY:  The highest-stakes output (what the user does next) can't contain invented contacts or codes,
#       and can never tell someone to stop a medicine on their own. Requires a saved risk stage, since report
#       entries are keyed by its entry ids.
# WHO CALLS: save_stage, for stage "report".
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
        ms = [run.matches[mid] for mid in risk_entries[e.entry_id]["match_ids"]]
        item = run.items[ms[0].item_id]
        recalls = [run.recalls[m.recall_id] for m in ms]
        errors += [f"{e.entry_id}: {msg}" for msg in facts.check(_entry_text(e), recalls, item)]
        if facts.is_medicine(recalls, item):
            if e.what_to_do_now[0].strip() != config.MEDICINE_STEP:
                errors.append(
                    f"{e.entry_id}: the first 'what_to_do_now' step must be exactly: {config.MEDICINE_STEP!r}"
                )
            # Everything except the required first step (which itself says "before you stop taking it").
            rest = " ".join([e.headline, e.whats_wrong, e.is_mine_affected, *e.what_to_do_now[1:], e.remedy])
            for phrase in facts.unsupported_stop_phrases(rest, recalls):
                errors.append(
                    f"{e.entry_id}: this is a medicine, so don't write {phrase!r} unless the recall says it; "
                    "the first step already sends them to a pharmacist or doctor"
                )
    wk_ids = {w["recall_id"] for w in risk.get("worth_knowing", [])}
    if {w.recall_id for w in stage.worth_knowing} != wk_ids:
        errors.append(f"write one worth_knowing note for each of: {sorted(wk_ids)}")
    for w in stage.worth_knowing:
        if w.recall_id in run.recalls:
            errors += [
                f"worth_knowing {w.recall_id}: {msg}"
                for msg in facts.check(f"{w.headline} {w.summary}", [run.recalls[w.recall_id]], None)
            ]
    if errors:
        return {"ok": False, "errors": errors}
    run.write("report", stage.model_dump())
    return {"ok": True, "saved": "report", "entries": len(stage.entries)}


# ---------------- director check ----------------


# WHAT: Is a stage saved and still consistent with the stages before it? "matches" = the matcher's save;
#       "risk" must cover exactly the current matches; "report" must have one entry per current risk entry
#       and one note per worth-knowing pick.
# WHY:  The director's gate, and main.cmd_run's completeness check. A file existing isn't enough: if risk
#       is saved again after the report, the report is stale, and the user must not get a report whose
#       entries don't match its matches (the renderer still adds fallback cards as a safety net).
# WHO CALLS: mcp_server.validate_stage (the recall-director, between subagents) and main.cmd_run (after
#       the matcher, and for "risk"/"report" after the director).
def validate_stage(run: Run, stage: str) -> dict:
    files = {"matches": "matches_agent", "risk": "risk", "report": "report"}
    if stage not in files:
        return {"ok": False, "errors": ["stage must be matches, risk or report"]}
    data = run.load(files[stage])
    if data is None:
        return {"ok": False, "errors": [f"{stage} has not been saved (or failed validation)"]}
    errors = []
    if stage == "risk":
        in_risk = {mid for e in data["entries"] for mid in e["match_ids"]}
        if in_risk != set(run.matches):
            errors.append("risk doesn't cover exactly the current matches; save the risk stage again")
    if stage == "report":
        risk = run.load("risk") or {"entries": [], "worth_knowing": []}
        if {e["entry_id"] for e in data["entries"]} != {e["entry_id"] for e in risk["entries"]} or {
            w["recall_id"] for w in data.get("worth_knowing", [])
        } != {w["recall_id"] for w in risk.get("worth_knowing", [])}:
            errors.append("report is out of date with the risk stage; save the report stage again")
    return {"ok": not errors, "errors": errors}
