"""Render the Markdown report and the notification headline (code, not an agent).

build_context joins every file in one run folder (meta, recalls, matches, risk, report, open_matches)
into template data; render fills templates/report.md.j2. Any match without agent text gets
a code-written fallback card, so no match can vanish. Reads only the run folder, so any run can be re-rendered.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from . import config, facts
from .schemas import SEV_RANK, Item, Recall

# WHAT: Display icons and labels for severities and verdicts.
# WHY:  The parent reading the report should see urgency and confidence at a glance.
ICONS = {"urgent": "🔴", "high": "🟠", "medium": "🟡", "info": "⚪"}
LABELS = {"urgent": "URGENT", "high": "HIGH", "medium": "MEDIUM", "info": "INFO"}
VERDICT_LABELS = {
    "confirmed": "✅ Confirmed",
    "likely": "🟠 Likely",
    "check_label": "🔍 Check your label",
}


# WHAT: Read runs/<run>/<name>.json, or None if missing.
# WHY:  The report is built purely from run-folder files, so any past run can be re-rendered. Missing
#       files are normal (e.g. no risk.json when nothing matched), hence None instead of an error.
# WHO CALLS: build_context, for each run-folder file it needs.
def _load(run_dir: Path, name: str):
    p = run_dir / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


# WHAT: The text of a card for matches the agents didn't write up (risk or report stage missing, failed,
#       or stale). Everything comes from the recall itself: its title, its issue text, its first phone
#       number, plus the pharmacist step for medicines.
# WHY:  A match must never disappear from the report because an agent step failed. A plain card that sends
#       the user to the official notice is far better than nothing. Uses only recall fields, so it needs no
#       fact check, and still obeys the medicine rule.
# WHO CALLS: build_context, for a match with no risk entry or a risk entry with no report text.
def _fallback_text(rs: list[dict], item: dict) -> dict:
    r = rs[0]
    steps = ["Open the official notice below and follow its instructions."]
    if facts.is_medicine([Recall.model_validate(x) for x in rs], Item.model_validate(item)):
        steps.insert(0, config.MEDICINE_STEP)
    return {
        "headline": r["title"][:140],
        "whats_wrong": (r["issue"] or "See the official notice.")[:500],
        "is_mine_affected": "Compare your product with the affected products, codes and dates in the official notice.",
        "what_to_do_now": steps,
        "remedy": "See the official notice",
        "contact_phone": (r.get("phones") or [None])[0],
        "contact_url": None,
        "fallback": True,
    }


# WHAT: Join meta, recalls, items, matches, risk and report into template data: one card per risk
#       entry (with the agent's text, the code-set icons, confidence, province/updated flags and official
#       links), plus a code-written fallback card for every match no agent text covers; sorted by severity.
#       Also: worth-knowing notes, matches still open from earlier runs, near misses the matcher ruled out,
#       and a summary line.
# WHY:  Code, not an agent, decides what's shown and adds the official URLs and evidence, so the layout
#       and links can't be hallucinated, and every match the matcher found is always shown.
# WHO CALLS: main._finish, once per run; the result feeds render, headline and pipeline.record (stored
#       headlines), so the three can't disagree and recalls.json is read once (review L7).
def build_context(run_dir: Path) -> dict:
    meta = _load(run_dir, "meta")
    recalls = {r["recall_id"]: r for r in _load(run_dir, "recalls") or []}
    items = {i["item_id"]: i for i in (_load(run_dir, "watchlist") or {}).get("items", [])}
    matches = {m["id"]: m for m in (_load(run_dir, "matches") or {}).get("matches", [])}
    risk = _load(run_dir, "risk") or {"entries": [], "worth_knowing": []}
    report = _load(run_dir, "report") or {"entries": [], "worth_knowing": []}
    written = {e["entry_id"]: e for e in report["entries"]}

    # Groups of matches to show: each risk entry, then any match no risk entry covers (fallback,
    # severity = the recall's code floor). A risk entry without report text also gets fallback text.
    groups: list[tuple[list[str], str, str, dict | None]] = []
    covered: set[str] = set()
    for re_ in risk["entries"]:
        mids = [mid for mid in re_.get("match_ids", []) if mid in matches]
        if mids:
            groups.append((mids, re_["severity"], re_["severity_reason"], written.get(re_["entry_id"])))
            covered.update(mids)
    for mid, m in matches.items():
        if mid not in covered:
            floor = recalls[m["recall_id"]]["severity_floor"]
            groups.append(([mid], floor, "Code minimum (the assistant didn't rate this match)", None))

    entries = []
    for mids, sev, sev_reason, text in groups:
        ps = [matches[mid] for mid in mids]
        item = items[ps[0]["item_id"]]
        rs = [recalls[p["recall_id"]] for p in ps]
        vs = [{**p, "verdict_label": VERDICT_LABELS[p["verdict"]]} for p in ps]
        # The entry's confidence is its strongest verdict (confirmed > likely > check_label).
        best = min(vs, key=lambda v: ["confirmed", "likely", "check_label"].index(v["verdict"]))
        entries.append(
            {
                **(text or _fallback_text(rs, item)),
                "severity": sev,
                "icon": ICONS[sev],
                "severity_label": LABELS[sev],
                "severity_reason": sev_reason,
                "floor_reason": "; ".join(sorted({r["floor_reason"] for r in rs})),
                "item_label": Item.model_validate(item).label(),
                "confidence": VERDICT_LABELS[best["verdict"]],
                "verdicts": vs,
                "updated": any(p.get("updated") for p in ps),  # set by pipeline.finish_matching
                "outside_province": any(p.get("outside_province") for p in ps),
                "provinces": ", ".join(sorted({x for r in rs for x in r["provinces"]})),
                "official_urls": [{"title": r["title"][:90], "url": r["url"]} for r in rs],
                "matched": [(p["item_id"], r["recall_id"], r["title"], r["url"]) for p, r in zip(ps, rs, strict=True)],
            }
        )
    entries.sort(key=lambda e: -SEV_RANK[e["severity"]])

    # Near misses the matcher ruled out (shown collapsed so a wrong "not mine" can be spotted).
    ruled_out = []
    for o in (_load(run_dir, "matches_agent") or {}).get("ruled_out", []):
        if o["item_id"] in items and o["recall_id"] in recalls:
            r = recalls[o["recall_id"]]
            ruled_out.append(
                {
                    "item_label": Item.model_validate(items[o["item_id"]]).label(),
                    "title": r["title"],
                    "url": r["url"],
                    "reason": o["reason"],
                }
            )

    still_open = sorted(
        _load(run_dir, "open_matches") or [], key=lambda o: (-SEV_RANK[o["severity"]], o["first_reported"])
    )
    for o in still_open:
        o["icon"] = ICONS[o["severity"]]

    worth_sev = {w["recall_id"]: w["severity"] for w in risk.get("worth_knowing", [])}
    tags = {t["recall_id"]: t for t in (_load(run_dir, "matches_agent") or {}).get("worth_knowing", [])}
    worth = [
        {
            **w,
            "icon": ICONS[worth_sev.get(w["recall_id"], "high")],
            "url": recalls[w["recall_id"]]["url"],
            "category": tags.get(w["recall_id"], {}).get("category"),
        }  # which watched category it's in
        for w in report.get("worth_knowing", [])
        if w["recall_id"] in recalls
    ]

    counts = {s: sum(e["severity"] == s for e in entries) for s in ("urgent", "high", "medium")}
    to_check = sum(1 for e in entries if "Check your label" in e["confidence"])
    bits = [f"{ICONS[s]} {n} {s}" for s, n in counts.items() if n]
    if to_check:
        bits.append(f"🔍 {to_check} to check")
    if still_open:
        bits.append(f"📌 {len(still_open)} still open")
    return {
        "meta": meta,
        "entries": entries,
        "worth": worth,
        "still_open": still_open,
        "ruled_out": ruled_out,
        "any_fallback": any(e.get("fallback") for e in entries),
        "summary": " · ".join(bits),
    }


# WHAT: Render templates/report.md.j2 with build_context and collapse runs of blank lines.
# WHY:  The report is the product; rendering it in code keeps it deterministic and keeps the disclaimer
#       and source-failure warnings on every report. Blank-line runs are collapsed because Jinja blocks
#       that render nothing leave gaps.
# WHO CALLS: main._finish, on every run (complete or failed), with the run's build_context.
def render(run_dir: Path, ctx: dict | None = None) -> str:
    env = Environment(
        loader=FileSystemLoader(config.TEMPLATES_DIR), trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True
    )
    text = env.get_template("report.md.j2").render(**(ctx or build_context(run_dir)))
    return re.sub(r"\n{3,}", "\n\n", text)


# WHAT: Notification text, and whether it's urgent: urgent match > any match > matching failed > source
#       failure > still-open matches > all clear.
# WHY:  The urgent case plays a sound; a failed run or source must never be announced as "no recalls".
#       Order matters: a real match is still announced even if a source failed.
# WHO CALLS: main._finish (printed, and passed to notify.notify).
def headline(run_dir: Path, ctx: dict | None = None) -> tuple[str, bool]:
    """Notification text and whether it's urgent."""
    ctx = ctx or build_context(run_dir)
    meta = ctx["meta"]
    urgent = [e for e in ctx["entries"] if e["severity"] == "urgent"]
    if urgent:
        return f"🔴 Urgent recall: {urgent[0]['item_label']}", True
    if ctx["entries"]:
        return f"{len(ctx['entries'])} new recall match(es) for your items", False
    if meta.get("matching_failed"):
        return "⚠️ The recall check couldn't finish — see the report", False
    if not all(meta["sources_ok"].values()):
        return "Some recall sources couldn't be checked — see the report", False
    if ctx["still_open"]:
        return f"No new recalls · {len(ctx['still_open'])} still open from earlier", False
    return f"No new recalls matched your {meta['items_checked']} items", False
