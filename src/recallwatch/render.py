"""Render the Markdown report (code, not an agent)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from . import config
from .schemas import SEV_RANK

ICONS = {"urgent": "🔴", "high": "🟠", "medium": "🟡", "info": "⚪"}
LABELS = {"urgent": "URGENT", "high": "HIGH", "medium": "MEDIUM", "info": "INFO"}
VERDICT_LABELS = {
    "confirmed": "✅ Confirmed", "likely": "🟠 Likely",
    "check_label": "🔍 Check your label", "no_match": "❌ No match",
}


def _load(run_dir: Path, name: str):
    p = run_dir / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


def build_context(run_dir: Path) -> dict:
    meta = _load(run_dir, "meta")
    recalls = {r["recall_id"]: r for r in _load(run_dir, "recalls") or []}
    pairs = {p["pair_id"]: p for pl in (_load(run_dir, "pairs") or {}).values() for p in pl}
    items = {i["item_id"]: i for i in (_load(run_dir, "watchlist") or {}).get("items", [])}
    verdicts = {}
    for g in ("consumer", "food", "health", "vehicles"):
        for v in (_load(run_dir, f"matches_{g}") or {}).get("verdicts", []):
            verdicts[v["pair_id"]] = v
    risk = _load(run_dir, "risk") or {"entries": [], "worth_knowing": []}
    report = _load(run_dir, "report") or {"entries": [], "worth_knowing": []}
    written = {e["entry_id"]: e for e in report["entries"]}

    entries = []
    for re_ in risk["entries"]:
        w = written.get(re_["entry_id"])
        if not w:
            continue
        ps = [pairs[pid] for pid in re_["pair_ids"]]
        item = items[ps[0]["item_id"]]
        rs = [recalls[p["recall_id"]] for p in ps]
        vs = []
        for p in ps:
            v = verdicts[p["pair_id"]]
            vs.append({**v, "verdict_label": VERDICT_LABELS[v["verdict"]], "code_found": p.get("code_found")})
        best = min(vs, key=lambda v: ["confirmed", "likely", "check_label"].index(v["verdict"]))
        confidence = VERDICT_LABELS[best["verdict"]]
        if best.get("code_verified"):
            confidence += f" ({best['code_found']} found in the recall)"
        sev = re_["severity"]
        entries.append({
            **w,
            "severity": sev, "icon": ICONS[sev], "severity_label": LABELS[sev],
            "severity_reason": re_["severity_reason"],
            "floor_reason": "; ".join(sorted({r["floor_reason"] for r in rs})),
            "item_label": _item_label(item), "confidence": confidence, "verdicts": vs,
            "updated": any("UPDATED" in " ".join(p["why_candidate"]) for p in ps),
            "outside_province": any(p.get("outside_province") for p in ps),
            "provinces": ", ".join(sorted({x for r in rs for x in r["provinces"]})),
            "official_urls": [{"title": r["title"][:90], "url": r["url"]} for r in rs],
        })
    entries.sort(key=lambda e: -SEV_RANK[e["severity"]])

    worth_sev = {w["recall_id"]: w["severity"] for w in risk.get("worth_knowing", [])}
    worth = [{**w, "icon": ICONS[worth_sev.get(w["recall_id"], "high")], "url": recalls[w["recall_id"]]["url"]}
             for w in report.get("worth_knowing", []) if w["recall_id"] in recalls]

    counts = {s: sum(e["severity"] == s for e in entries) for s in ("urgent", "high", "medium")}
    to_check = sum(1 for e in entries if "Check your label" in e["confidence"])
    bits = [f"{ICONS[s]} {n} {s}" for s, n in counts.items() if n]
    if to_check:
        bits.append(f"🔍 {to_check} to check")
    return {"meta": meta, "entries": entries, "worth": worth, "summary": " · ".join(bits)}


def _item_label(item: dict) -> str:
    if item["category"] == "vehicle":
        return f"{item.get('year', '')} {item.get('make', '')} {item.get('model', '')}".strip()
    s = " ".join(x for x in (item.get("brand", ""), item.get("product", ""), item.get("size", "")) if x)
    s += f" (model {item['model']})" if item.get("model") else ""
    if item.get("source") == "receipt":
        s += f" · 🧾 from a receipt, bought {item['purchased']}" if item.get("purchased") else " · 🧾 from a receipt"
    return s


def render(run_dir: Path) -> str:
    env = Environment(loader=FileSystemLoader(config.TEMPLATES_DIR), trim_blocks=True, lstrip_blocks=True,
                      keep_trailing_newline=True)
    text = env.get_template("report.md.j2").render(**build_context(run_dir))
    return re.sub(r"\n{3,}", "\n\n", text)


def headline(run_dir: Path) -> tuple[str, bool]:
    """Notification text and whether it's urgent."""
    ctx = build_context(run_dir)
    urgent = [e for e in ctx["entries"] if e["severity"] == "urgent"]
    if urgent:
        return f"🔴 Urgent recall: {urgent[0]['item_label']}", True
    if ctx["entries"]:
        return f"{len(ctx['entries'])} recall match(es) for your items", False
    if not all(ctx["meta"]["sources_ok"].values()):
        return "Some recall sources couldn't be checked — see the report", False
    return f"No recalls matched your {ctx['meta']['items_checked']} items", False
