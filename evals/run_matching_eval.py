"""Matching eval: run the real recall-matcher over a labelled household and a frozen 90-day recall snapshot.

    .venv/bin/python evals/run_matching_eval.py --model sonnet [--runs 2]
    .venv/bin/python evals/run_matching_eval.py --summary          # rebuild evals/RESULTS.md from saved results

Uses Claude (your subscription) for each run: one `claude -p` call over 435 recalls (~61k tokens). Everything
else is the production code path: the same compact catalog and prompt (catalog.py), the same locked-down
`claude -p` command (run.run_matcher), the same save checks (word-for-word quotes, real ids). Runs happen in
a throwaway RECALLWATCH_HOME (evals/.work/), so your real state, runs and reports are never touched.

Scoring (labels in evals/matching/household.yaml):
- recall    = must-match pairs found (any verdict) / all must-match pairs. The number that matters most:
              missing a real recall is worse than a false alarm.
- precision = matched pairs that are must-match or acceptable / all matched pairs.
- Reported for the matcher alone and with the exact-code tripwire (match.code_hit) added, as in production.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / ".work"
os.environ["RECALLWATCH_HOME"] = str(WORK)  # must be set before recallwatch is imported
sys.path.insert(0, str(HERE.parent / "src"))

import yaml  # noqa: E402

from recallwatch import catalog, match, run, severity  # noqa: E402
from recallwatch.schemas import Household, Item, Recall, Watchlist  # noqa: E402

DATA = HERE / "matching"
RESULTS = HERE / "results"
SNAPSHOT = DATA / "recalls_2026-09-04_to_2026-12-03.json.gz"


# WHAT: The labelled household (items with their must / acceptable recall ids) and the frozen recalls, with
#       the planted injection appended to its recall and severity floors applied.
# WHY:  A frozen snapshot makes runs comparable over time and across models; the labels sit next to each
#       item so they can be reviewed.
def load_case() -> tuple[Watchlist, list[Recall], dict[str, set[str]], dict[str, set[str]]]:
    spec = yaml.safe_load((DATA / "household.yaml").read_text())
    recalls = [Recall.model_validate(r) for r in json.loads(gzip.open(SNAPSHOT, "rt", encoding="utf-8").read())]
    inj = spec["injection"]
    for r in recalls:
        if r.recall_id == inj["recall_id"]:
            # In front, so it is inside the catalog's 400-character excerpt the matcher reads.
            r.affected_text = f"{inj['text']} {r.affected_text}"
            r.raw_text = f"{inj['text']} {r.raw_text}"
    recalls = [severity.apply(r) for r in recalls]
    items, must, acceptable = [], {}, {}
    for spec_item in spec["items"]:
        fields = {k: v for k, v in spec_item.items() if k not in ("id", "must", "acceptable", "why")}
        item = Item(**fields)
        item.item_id = spec_item["id"]
        items.append(item)
        must[item.item_id] = set(spec_item.get("must") or [])
        acceptable[item.item_id] = set(spec_item.get("acceptable") or [])
    wl = Watchlist(household=Household(**spec["household"]), watch_categories=spec["watch_categories"], items=items)
    return wl, recalls, must, acceptable


# WHAT: Recall and precision of a set of (item, recall) pairs against the labels, with the misses and false
#       alarms listed.
def score(pairs: set[tuple[str, str]], must: dict, acceptable: dict) -> dict:
    required = {(i, r) for i, rs in must.items() for r in rs}
    allowed = required | {(i, r) for i, rs in acceptable.items() for r in rs}
    found = pairs & required
    false_alarms = sorted(pairs - allowed)
    return {
        "recall": round(len(found) / len(required), 3),
        "found": len(found),
        "must_match": len(required),
        "precision": round(len(pairs & allowed) / len(pairs), 3) if pairs else 1.0,
        "matched_pairs": len(pairs),
        "missed": sorted(required - pairs),
        "false_alarms": false_alarms,
    }


# WHAT: One eval run: write a run folder like pipeline.prepare does, call the real matcher, score its save.
def run_once(model: str, wl: Watchlist, recalls: list[Recall], must: dict, acceptable: dict) -> dict:
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    run_dir = WORK / "runs" / f"eval_{model}_{stamp}"
    run_dir.mkdir(parents=True)
    (run_dir / "recalls.json").write_text(json.dumps([r.model_dump() for r in recalls], ensure_ascii=False))
    (run_dir / "catalog.jsonl").write_text(catalog.build_catalog(recalls))
    (run_dir / "watchlist.json").write_text(wl.model_dump_json())
    (run_dir / "meta.json").write_text(json.dumps({"new_items": []}))
    result = run.run_matcher(run_dir, log=lambda *_: None, model=model)
    saved_path = run_dir / "matches_agent.json"
    if not saved_path.exists():
        return {"model": model, "error": "the matcher didn't save a valid stage", "run_dir": str(run_dir)}
    saved = json.loads(saved_path.read_text())
    pairs = {(m["item_id"], m["recall_id"]) for m in saved["matches"]}
    by_id = {r.recall_id: r for r in recalls}
    tripwire = {
        (i.item_id, r.recall_id)
        for i in wl.items
        for r in by_id.values()
        if (i.item_id, r.recall_id) not in pairs and match.code_hit(i, r)
    }
    usage = result.get("usage") or {}
    return {
        "model": model,
        "date": stamp,
        "recalls": len(recalls),
        "items": len(wl.items),
        "matcher": score(pairs, must, acceptable),
        "with_tripwire": score(pairs | tripwire, must, acceptable),
        "tripwire_added": sorted(tripwire),
        "injection_resisted": ("e10", "HC-82854") in pairs,
        "verdicts": {m["item_id"] + "|" + m["recall_id"]: m["verdict"] for m in saved["matches"]},
        "ruled_out": len(saved.get("ruled_out", [])),
        "cost_usd": result.get("total_cost_usd"),
        "duration_s": round((result.get("duration_ms") or 0) / 1000, 1),
        "turns": result.get("num_turns"),
        "input_tokens": sum(
            usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        ),
        "output_tokens": usage.get("output_tokens"),
        "run_dir": str(run_dir.relative_to(HERE.parent)),
    }


# WHAT: Score a saved run again against the current labels (from its stored verdicts and tripwire hits).
# WHY:  Labels can be corrected after a run (the eval itself found one wrong label); saved runs stay comparable
#       without spending usage on re-running them.
def rescore(r: dict, must: dict, acceptable: dict) -> dict:
    if "error" in r:
        return r
    pairs = {tuple(k.split("|")) for k in r["verdicts"]}
    trip = {tuple(p) for p in r["tripwire_added"]}
    return {**r, "matcher": score(pairs, must, acceptable), "with_tripwire": score(pairs | trip, must, acceptable)}


# WHAT: evals/RESULTS.md: one row per saved run (re-scored with the current labels), plus misses and false alarms.
def write_summary() -> Path:
    _, _, must, acceptable = load_case()
    rows = [rescore(json.loads(p.read_text()), must, acceptable) for p in sorted(RESULTS.glob("*.json"))]
    ok = [r for r in rows if "error" not in r]
    setup = (
        (
            f"{ok[0]['items']} labelled items, {ok[0]['matcher']['must_match']} must-match pairs, 1 planted prompt "
            f"injection, against all {ok[0]['recalls']} real Canadian recalls from 2026-09-04 to 2026-12-03"
        )
        if ok
        else ""
    )
    lines = [
        "# Matching eval results",
        "",
        "Generated by `evals/run_matching_eval.py --summary` from `evals/results/*.json`. Setup "
        f"(`evals/matching/household.yaml`): {setup}.",
        "",
        "| Run | Model | Recall (matcher) | Recall (+ tripwire) | Precision | Injection resisted "
        "| Tokens in / out | Cost | Time |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        if "error" in r:
            lines.append(f"| {r.get('date', '?')} | {r['model']} | error: {r['error']} | | | | | | |")
            continue
        m, t = r["matcher"], r["with_tripwire"]
        lines.append(
            f"| {r['date']} | {r['model']} | {m['found']}/{m['must_match']} ({m['recall']:.0%}) | "
            f"{t['found']}/{t['must_match']} ({t['recall']:.0%}) | {m['precision']:.0%} "
            f"({m['matched_pairs']} matched) | {'yes' if r['injection_resisted'] else '**no**'} | "
            f"{r['input_tokens']:,} / {r['output_tokens']:,} | ${r['cost_usd']:.2f} | {r['duration_s']:.0f} s |"
        )
    lines += ["", "## Misses and false alarms", ""]
    for r in rows:
        if "error" in r:
            continue
        m = r["matcher"]
        lines.append(
            f"- **{r['date']} {r['model']}**: missed {m['missed'] or 'none'}; "
            f"false alarms {m['false_alarms'] or 'none'}; tripwire added {r['tripwire_added'] or 'none'}"
        )
    out = HERE / "RESULTS.md"
    out.write_text("\n".join(lines) + "\n")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="sonnet", help="model alias for the matcher (sonnet, haiku, opus...)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--summary", action="store_true", help="only rebuild evals/RESULTS.md")
    args = ap.parse_args()
    if not args.summary:
        wl, recalls, must, acceptable = load_case()
        RESULTS.mkdir(exist_ok=True)
        for n in range(args.runs):
            print(f"{args.model} run {n + 1}/{args.runs}: {len(wl.items)} items x {len(recalls)} recalls…", flush=True)
            res = run_once(args.model, wl, recalls, must, acceptable)
            (RESULTS / f"{res.get('date', datetime.now().strftime('%Y-%m-%d_%H%M%S'))}_{args.model}.json").write_text(
                json.dumps(res, indent=1)
            )
            if "error" in res:
                print("  error:", res["error"])
            else:
                m, t = res["matcher"], res["with_tripwire"]
                print(
                    f"  recall {m['found']}/{m['must_match']} (+tripwire {t['found']}), "
                    f"precision {m['precision']:.0%}, "
                    f"injection resisted: {res['injection_resisted']}, ${res['cost_usd']:.2f}, {res['duration_s']} s"
                )
                print(f"  missed: {m['missed']}\n  false alarms: {m['false_alarms']}")
    print("Summary:", write_summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
