"""Loose prefilter: which (watchlist item, recall) pairs should an agent look at?

Deliberately generous: agents remove false positives, and missing a real recall is
worse than an extra candidate.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import yaml
from rapidfuzz import fuzz

from . import config
from .schemas import Group, Item, Pair, Recall, Watchlist
from .severity import INFANT_WORDS

CORP_SUFFIXES = re.compile(r"\b(inc|ltd|llc|corp|corporation|co|company|limited|ltee|ltée|canada)\b")
STOPWORDS = {
    "the", "and", "with", "for", "brand", "pack", "packs", "size", "new", "original",
    "tablets", "tablet", "capsules", "caplets", "children", "childrens", "kids", "oral",
    "suspension", "liquid", "cream", "extra", "strength", "regular", "assorted", "various",
    "product", "products", "model", "series", "edition", "plus",
    # generic grocery words that say nothing about which product it is
    "organic", "organics", "whole", "free", "natural", "fresh", "white", "sliced", "dried", "large",
    "small", "medium", "mini", "family", "value", "classic", "plain", "light", "lower", "sodium",
    "range", "style", "simply", "bunch", "each", "sweet", "salted", "unsalted", "frozen", "chunks",
}
PROVINCE_CODES = {
    "BC": "British Columbia", "AB": "Alberta", "SK": "Saskatchewan", "MB": "Manitoba",
    "ON": "Ontario", "QC": "Quebec", "NB": "New Brunswick", "NS": "Nova Scotia",
    "PE": "Prince Edward Island", "NL": "Newfoundland and Labrador", "YT": "Yukon",
    "NT": "Northwest Territories", "NU": "Nunavut",
}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("'", "").replace("’", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def words(text: str) -> set[str]:
    return {w for w in norm(text).split() if len(w) >= 4 and w not in STOPWORDS and not w.isdigit()}


@lru_cache
def aliases() -> dict[str, set[str]]:
    path = config.CONFIG_DIR / "brand_aliases.yaml"
    raw = yaml.safe_load(path.read_text()) if path.exists() else {}
    table: dict[str, set[str]] = {}
    for canon, others in (raw or {}).items():
        group = {norm(canon), *(norm(o) for o in others or [])}
        for name in group:
            table.setdefault(name, set()).update(group)
    return table


def brand_variants(brand: str) -> set[str]:
    base = norm(CORP_SUFFIXES.sub(" ", norm(brand)))
    out = {base} | aliases().get(base, set()) | aliases().get(norm(brand), set())
    return {v for v in out if v}


def item_groups(item: Item) -> tuple[Group, ...]:
    if item.category == "food":
        return ("food",)
    if item.category in ("medicine", "natural_health", "medical_device"):
        return ("health",)
    if item.category in ("vehicle", "tire"):
        return ("vehicles",)
    if item.category == "car_seat":
        return ("vehicles", "consumer")
    return ("consumer",)


def recall_brand_names(r: Recall) -> list[str]:
    names = list(r.brands) + [p.brand for p in r.products if p.brand] + [v.make for v in r.vehicles]
    if r.company:
        names.append(r.company.split("  ")[0][:80])
    return [n for n in names if n]


def recall_haystack(r: Recall) -> str:
    parts = [r.title, " ".join(recall_brand_names(r)), r.affected_text[:3000],
             " ".join(f"{p.brand} {p.name}" for p in r.products), r.issue[:1500]]
    return " " + norm(" ".join(parts)) + " "


def recall_code_text(r: Recall) -> str:
    bits = [r.raw_text, r.affected_text]
    for p in r.products:
        bits += p.upcs + p.models + p.codes + [p.name]
    return compact(" ".join(bits))


def brand_hit(item_brand: str, r: Recall, hay: str) -> str | None:
    if not item_brand:
        return None
    names = [norm(CORP_SUFFIXES.sub(" ", norm(n))) for n in recall_brand_names(r)]
    for v in brand_variants(item_brand):
        if len(v) <= 2:
            if v in names:
                return f"brand '{v}' is listed"
            continue
        if f" {v} " in hay:
            return f"brand '{v}' appears in the recall"
        for n in names:
            if len(n) >= 4 and fuzz.token_set_ratio(v, n) >= 88:
                return f"brand '{v}' ≈ '{n}'"
    return None


def code_hit(item: Item, r: Recall) -> str | None:
    text = recall_code_text(r)
    for label, value in (("model", item.model), ("UPC", item.upc), ("lot", item.lot)):
        if item.category == "vehicle" and label == "model":
            continue
        c = compact(value)
        if len(c) >= 4 and c in text:
            return f"{label} {value}"
    return None


def product_overlap(item: Item, r: Recall, min_shared: int) -> str | None:
    mine = words(item.product)
    if not mine:
        return None
    theirs = words(" ".join([r.title, r.affected_text[:2000]] + [p.name for p in r.products]))
    shared = mine & theirs
    if not shared:
        return None
    # Two shared words, or one distinctive word (>= 5 letters) when one is enough
    # (medicines: "senna", "acetaminophen") or the item has only one word.
    one_ok = min_shared == 1 or len(mine) == 1
    if len(shared) >= 2 or (one_ok and any(len(w) >= 5 for w in shared)):
        return f"product words in common: {', '.join(sorted(shared))}"
    return None


def vehicle_hit(item: Item, r: Recall) -> str | None:
    make, model = norm(item.make), compact(item.model)
    for v in r.vehicles:
        if norm(v.make) != make and fuzz.ratio(norm(v.make), make) < 90:
            continue
        vm = compact(v.model)
        if not (vm == model or (len(model) >= 2 and (model in vm or vm in model))):
            continue
        if v.year is None or item.year is None or v.year == item.year:
            return f"{v.year or ''} {v.make} {v.model} is listed".strip()
    return None


def outside_province(r: Recall, province_code: str) -> bool:
    if r.group != "food" or not r.provinces or not province_code:
        return False
    if any("national" in p.lower() for p in r.provinces):
        return False
    name = PROVINCE_CODES.get(province_code.upper(), province_code)
    return name not in r.provinces


def candidate_reasons(item: Item, r: Recall) -> tuple[list[str], str | None]:
    reasons: list[str] = []
    code = code_hit(item, r)
    if code:
        reasons.append(f"exact {code} found in the recall")
    if item.category == "vehicle":
        hit = vehicle_hit(item, r)
        if hit:
            reasons.append(hit)
        return reasons, code
    hay = recall_haystack(r)
    b = brand_hit(item.brand, r, hay)
    if b:
        reasons.append(b)
    if r.group == "food":
        p = product_overlap(item, r, min_shared=2)
        if p:
            reasons.append(p)
    elif r.group == "health":
        p = product_overlap(item, r, min_shared=1)
        if p:
            reasons.append(p)
    return reasons, code


def build_pairs(wl: Watchlist, recalls: list[Recall]) -> dict[str, list[Pair]]:
    pairs: dict[str, list[Pair]] = {g: [] for g in ("consumer", "food", "health", "vehicles")}
    for item in wl.items:
        groups = item_groups(item)
        for r in recalls:
            if r.group not in groups:
                continue
            reasons, code = candidate_reasons(item, r)
            if not reasons:
                continue
            g = r.group
            pairs[g].append(Pair(
                pair_id=f"{g}-{len(pairs[g]) + 1}",
                group=g,
                item_id=item.item_id,
                recall_id=r.recall_id,
                why_candidate=reasons,
                code_found=code,
                outside_province=outside_province(r, wl.household.province),
            ))
    return pairs


def worth_knowing_candidates(wl: Watchlist, recalls: list[Recall], paired: set[str]) -> list[Recall]:
    cats = set(wl.watch_categories)
    out = []
    for r in recalls:
        if r.recall_id in paired or r.severity_floor not in ("urgent", "high"):
            continue
        text = f"{r.title} {r.category} {r.affected_text[:500]}"
        is_seat = "car seat" in text.lower()
        if ("car_seats" in cats and is_seat) or ("infant_products" in cats and INFANT_WORDS.search(text)):
            out.append(r)
    out.sort(key=lambda r: (r.severity_floor != "urgent", -(int(r.last_updated.replace("-", "")) if r.last_updated else 0)))
    return out[:30]
