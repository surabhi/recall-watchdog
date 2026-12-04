"""Code-side facts about matches: the exact-code tripwire, the province flag, and which tagged recalls to show.

Matching (which of your items a recall affects) is done by the recall-matcher agent in one `claude -p`
call (see catalog.py and run.run_matcher). This module only:
- finds exact-code hits the matcher didn't list (code_hit: your item's UPC, model or lot printed in the
  recall's affected products), a narrow safety net that can only add a match, never remove one,
- flags food recalls distributed outside the household's province, and
- turns the matcher's watched-category tags into "worth knowing" candidates (the categorizing itself is
  the matcher's judgment; this module only applies the code facts: severity, already shown, matched).
"""

from __future__ import annotations

import re

from .schemas import PROVINCES, Item, Recall


# WHAT: A code without spaces, dashes or punctuation, upper-case ("0 60383 02484 0" -> "060383024840").
# WHY:  Labels and recalls print the same code with different spacing; only the characters must match.
# WHO CALLS: code_hit.
def _norm_code(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", s).upper()


# WHAT: The recall's own text for the first of the item's codes (UPC, model, lot) that the recall lists in its
#       affected products, or None. A UPC or model must equal a listed UPC or model; a lot (or a model) may
#       also be one whole token of a listed code ("67M1" in "2027 AL 25 26210BE 67M1"). Codes under 4
#       characters, and vehicles (whose `model` is a model name, not a code), are ignored.
# WHY:  The tripwire for review H2: the matcher is the only judge and a missed recall version is never sent
#       again, so an exact code printed in the recall is checked in code as well. It returns the recall's
#       exact text, so the added match carries a word-for-word quote like any other. Only exact codes count,
#       so it adds no fuzzy false alarms; it never removes or changes a match the matcher made.
# WHO CALLS: pipeline.finish_matching, for item x recall pairs the matcher was asked to compare.
def code_hit(item: Item, recall: Recall) -> str | None:
    if item.category == "vehicle":       # a vehicle's `model` is its model name; vehicles match on make + year too
        return None
    wanted = [(_norm_code(c), kind) for c, kind in ((item.upc, "upc"), (item.model, "model"), (item.lot, "lot"))
              if len(_norm_code(c)) >= 4]
    if not wanted:
        return None
    for p in recall.products:
        listed = [(u, "upc") for u in p.upcs] + [(m, "model") for m in p.models] + [(c, "code") for c in p.codes]
        for text, kind in listed:
            whole = _norm_code(text)
            tokens = {_norm_code(t) for t in text.split()}
            for code, item_kind in wanted:
                if code == whole and (item_kind == kind or kind == "code"):
                    return text
                if item_kind in ("lot", "model") and kind == "code" and code in tokens:
                    return text
    return None


# WHAT: True when a food recall names provinces and the household's province isn't one of them (and
#       distribution isn't national, online or "possibly other provinces").
# WHY:  Products travel, so this never drops a match; the report shows a "sold outside your province"
#       note. It's a fact about the recall, so code computes it instead of trusting the agent.
#       Only food (CFIA) recalls list distribution provinces; other groups always return False.
#       REVIEW(L17): regional wording ("Atlantic provinces") counts as outside.
# WHO CALLS: pipeline.finish_matching, which stores the result on each Match (stages.get_risk then shows
#       it to the risk-analyst, and render.build_context to the reader).
def outside_province(r: Recall, province_code: str) -> bool:
    if r.group != "food" or not r.provinces or not province_code:
        return False
    # National, online-only and "possibly other provinces" distribution can reach any household (review B3).
    if any(w in p.lower() for p in r.provinces for w in ("national", "online", "possibly")):
        return False
    name = PROVINCES.get(province_code.upper(), province_code)
    return name not in r.provinces


# WHAT: The recalls the matcher tagged as being in a watched category, kept only if their code severity
#       floor is urgent or high, they aren't matched to one of the household's items, and this version
#       hasn't been shown as "worth knowing" before. Urgent first, then newest; at most 30.
# WHY:  Feeds the "Worth knowing" section: serious recalls in categories the parents care about, even if
#       it's not their exact product. The LLM decides the category; severity and "already shown" are code
#       facts, so a tag can't promote a minor recall. The cap of 30 keeps the risk-analyst's input small.
#       `shown` maps recall id -> last_updated when last shown, so an updated recall can appear again.
# WHO CALLS: pipeline.finish_matching, after the matcher's save, with the state's worth_shown map; the
#       result goes into matches.json (worth_candidates) and is read back by stages.get_matches.
def worth_knowing_candidates(recalls: dict[str, Recall], tagged_ids: list[str], paired: set[str],
                             shown: dict[str, str | None]) -> list[Recall]:
    out = []
    for rid in dict.fromkeys(tagged_ids):          # keep the matcher's order, drop repeats
        r = recalls.get(rid)
        if r is None or rid in paired or r.severity_floor not in ("urgent", "high"):
            continue
        if rid in shown and shown[rid] == r.last_updated:
            continue                               # this version was already shown as worth knowing
        out.append(r)
    out.sort(key=lambda r: (r.severity_floor != "urgent", -(int(r.last_updated.replace("-", "")) if r.last_updated else 0)))
    return out[:30]
