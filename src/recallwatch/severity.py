"""Severity floors from official fields. Agents may raise severity, never lower it."""

from __future__ import annotations

import re

from .schemas import Recall, Severity

INFANT_WORDS = re.compile(
    r"\b(crib|cribs|bassinet|cradle|infant|baby|babies|newborn|toddler|sleeper|sleep sack|"
    r"playpen|play yard|high chair|stroller|car seat|booster seat|baby carrier|baby gate)\b",
    re.I,
)
URGENT_HAZARDS = re.compile(
    r"\b(death|deaths|fatal|choking|choke|strangulation|strangle|suffocation|suffocate|"
    r"entrapment|asphyxiation|fire hazard|fire|burn hazard|burns|electrocution|electric shock|"
    r"excessive lead|lead content|ingestion of (?:magnets|button batter(?:y|ies)))\b",
    re.I,
)
DO_NOT_DRIVE = re.compile(r"(do not drive|don't drive|park (?:the vehicle |it )?outside|park outdoors|"
                          r"should not (?:be )?driv|stop driving)", re.I)
HIGH_VEHICLE_SYSTEMS = re.compile(r"(air ?bag|brake|steering|fuel|fire|seat belt|axle|suspension|"
                                  r"wheel|tire|power train|engine stall|loss of (?:motive )?power)", re.I)


def floor(recall: Recall) -> tuple[Severity, str]:
    cls = (recall.official_class or "").strip()
    text = " ".join([recall.title, recall.category, recall.issue, recall.what_to_do, recall.raw_text[:3000]])

    if recall.group == "vehicles":
        if "child car seat" in recall.category.lower() or "car seat" in recall.title.lower():
            return "urgent", "Child car seat recall"
        if DO_NOT_DRIVE.search(text):
            return "urgent", "Notice says not to drive the vehicle or to park it outside"
        if HIGH_VEHICLE_SYSTEMS.search(recall.system + " " + recall.issue):
            return "high", f"Safety-critical system: {recall.system or 'see notice'}"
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
        m = URGENT_HAZARDS.search(text)
        if m:
            return "urgent", f"Hazard: {m.group(0)}"
        return "high", "Consumer product safety recall"

    return "medium", "No official classification given"


def apply(recall: Recall) -> Recall:
    recall.severity_floor, recall.floor_reason = floor(recall)
    return recall
