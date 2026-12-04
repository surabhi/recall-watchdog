"""Code severity floors: the lowest severity (urgent/high/medium) a recall can be reported at.

The floor comes from what the agency itself published: CFIA Class 1-3, health Type I-III, vehicle
"do not drive" notices and safety systems, and hazard or infant words for consumer products (which have
no official class). It's set once in pipeline.prepare; the risk-analyst may raise it, never lower it
(enforced in stages._save_risk). Keeps a model from understating a serious recall.
"""

from __future__ import annotations

import re

from .schemas import Recall, Severity

# WHAT: Words that mark an infant or young-child product.
# WHY:  Infant sleep, feeding and travel products get the urgent consumer-product floor (floor below).
INFANT_WORDS = re.compile(
    r"\b(crib|cribs|bassinet|cradle|infant|baby|babies|newborn|toddler|sleeper|sleep sack|"
    r"playpen|play yard|high chair|stroller|car seat|booster seat|baby carrier|baby gate)\b",
    re.I,
)
# WHAT: Words that mark a child car seat or booster seat recall.
# WHY:  Gives booster seats the same urgent vehicle floor as car seats. Transport Canada files these under
#       categories such as "Child Car Seat", "Booster Seat" and "Booster Seat - Child Car Seat".
CHILD_SEAT = re.compile(r"\b(car seats?|booster seats?|booster cushions?|child restraints?)\b", re.I)
# WHAT: Consumer-product hazards that warrant "urgent" (choking, strangulation, suffocation, entrapment,
#       lead, magnet/button-battery swallowing), and those that warrant "high" (fire, burns, electric shock,
#       cuts). Anything else is "medium".
# WHY:  Consumer recalls have no official class, so the hazard text sets the floor. Review O10/M3: bare
#       "fire" and Health Canada's stock "serious injury or death" made 78% of consumer recalls urgent, and
#       the old default was "high", so every consumer recall was at least high: the floor carried no
#       information and the risk-analyst could never rate one lower. Only the notice's own title, category,
#       issue and instructions are searched (not the whole page, whose boilerplate repeats these words).
URGENT_HAZARDS = re.compile(
    r"\b(choking|choke|strangulation|strangle|suffocation|suffocate|entrapment|asphyxiation|"
    r"excessive lead|lead content|(?:ingestion|swallowing) of (?:magnets|button batter(?:y|ies)))\b",
    re.I,
)
HIGH_HAZARDS = re.compile(
    r"\b(fire hazard|fire|burn hazard|burns?|electrocution|electric shock|shock hazard|lacerations?)\b",
    re.I,
)
# WHAT: Vehicle notices telling owners not to drive or to park outside.
# WHY:  These are the "stop now" vehicle recalls, so they're urgent.
DO_NOT_DRIVE = re.compile(r"(do not drive|don't drive|park (?:the vehicle |it )?outside|park outdoors|"
                          r"should not (?:be )?driv|stop driving)", re.I)
# WHAT: Safety-critical vehicle systems (air bags, brakes, steering, fuel, ...), searched in the notice's
#       category and issue text.
# WHY:  Recalls of these systems get the "high" floor.
HIGH_VEHICLE_SYSTEMS = re.compile(r"(air ?bag|brake|steering|fuel|fire|seat belt|axle|suspension|"
                                  r"wheel|tire|power train|engine stall|loss of (?:motive )?power)", re.I)


# WHAT: The minimum severity and its reason, from official fields first: vehicles by car-seat /
#       do-not-drive / system; then CFIA Class 1-3 and health Type I-III; then consumer products by
#       infant words / hazard words; otherwise medium.
# WHY:  A code floor, based on what the agency itself said, keeps a model from understating a serious
#       recall. Agents may only raise it (checked in stages._save_risk). Order matters: an official class
#       beats keyword guesses, and vehicles are checked first because Transport Canada notices have no class.
#       The reason string is shown to the risk-analyst and in the report, so a floor is explainable.
# WHO CALLS: apply (below); nothing else calls it directly.
def floor(recall: Recall) -> tuple[Severity, str]:
    cls = (recall.official_class or "").strip()
    text = " ".join([recall.title, recall.category, recall.issue, recall.what_to_do])

    if recall.group == "vehicles":
        if CHILD_SEAT.search(recall.category + " " + recall.title):
            return "urgent", "Child car seat or booster seat recall"
        if DO_NOT_DRIVE.search(text):
            return "urgent", "Notice says not to drive the vehicle or to park it outside"
        m = HIGH_VEHICLE_SYSTEMS.search(recall.category + " " + recall.issue)
        if m:
            return "high", f"Safety-critical system: {m.group(0)}"
        return "medium", "Vehicle recall with a scheduled remedy"

    if cls in ("Class 1", "Type I"):
        return "urgent", f"Official {cls} recall (highest health risk)"
    if cls in ("Class 2", "Type II"):
        return "high", f"Official {cls} recall"
    if cls in ("Class 3", "Type III"):
        return "medium", f"Official {cls} recall"

    if recall.group == "consumer":
        if INFANT_WORDS.search(recall.title + " " + recall.category + " " + recall.affected_text):
            return "urgent", "Infant or child product"
        if m := URGENT_HAZARDS.search(text):
            return "urgent", f"Hazard: {m.group(0)}"
        if m := HIGH_HAZARDS.search(text):
            return "high", f"Hazard: {m.group(0)}"
        return "medium", "Consumer product recall without a listed serious hazard"

    return "medium", "No official classification given"


# WHAT: Compute the floor and its reason and store them on the recall (severity_floor, floor_reason),
#       mutating it in place; returns the same object so it can be used in a comprehension.
# WHY:  Applied once, before anything is saved to the run folder, so every later step (the catalog the
#       matcher reads, the risk-analyst's floor check, worth-knowing selection, the report) sees the
#       same floor, and a replay of the run reproduces it from recalls.json.
# WHO CALLS: pipeline.prepare, for every recall after downloading and de-duplicating.
def apply(recall: Recall) -> Recall:
    recall.severity_floor, recall.floor_reason = floor(recall)
    return recall
