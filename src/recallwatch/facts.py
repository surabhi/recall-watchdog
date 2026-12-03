"""check_action_facts: every phone number, link and number in the report must come
from the recall (or the user's own watchlist item)."""

from __future__ import annotations

import re
from functools import lru_cache
from urllib.parse import urlparse

from . import config
from .schemas import Item, Recall

PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")
URL_RE = re.compile(r"(?:https?://|www\.)[^\s)\]>\"']+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:ca|com|org|net|gov)\b(?:/[^\s)\]>\"']*)?", re.I)
DIGITS_RE = re.compile(r"\d[\d\s-]*\d|\d")


@lru_cache
def allowlist() -> tuple[str, ...]:
    path = config.CONFIG_DIR / "url_allowlist.txt"
    lines = [l.strip().lower() for l in path.read_text().splitlines()]
    return tuple(l for l in lines if l and not l.startswith("#"))


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _domain(url: str) -> str:
    if not url.startswith("http"):
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    return host.removeprefix("www.")


def source_text(recalls: list[Recall], item: Item | None) -> str:
    bits: list[str] = []
    for r in recalls:
        bits += [r.title, r.url, r.raw_text, r.affected_text, r.issue, r.what_to_do,
                 r.published or "", r.last_updated or "", r.official_class or "", " ".join(r.phones)]
        for p in r.products:
            bits += [p.brand, p.name, p.size, *p.upcs, *p.models, *p.codes]
        for v in r.vehicles:
            bits.append(f"{v.year or ''} {v.make} {v.model}")
    if item:
        bits += [item.brand, item.product, item.model, item.upc, item.lot, item.make,
                 str(item.year or ""), str(item.bought or "")]
    return " ".join(bits)


def check(text: str, recalls: list[Recall], item: Item | None) -> list[str]:
    errors: list[str] = []
    src = source_text(recalls, item)
    src_digits = _digits(src)
    src_lower = src.lower()

    for m in PHONE_RE.finditer(text):
        d = _digits(m.group(0))
        if d[-10:] not in src_digits:
            errors.append(f"phone number {m.group(0)!r} is not in the recall")

    for m in URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;:")
        dom = _domain(url)
        if not dom or "." not in dom:
            continue
        allowed = any(dom == a or dom.endswith("." + a) for a in allowlist())
        if not allowed and dom not in src_lower:
            errors.append(f"link {url!r} is not an official domain and isn't in the recall")

    # Every number of 3+ digits (codes, UPCs, lots, dates, amounts) must appear in the source.
    scrubbed = PHONE_RE.sub(" ", URL_RE.sub(" ", text))
    for m in DIGITS_RE.finditer(scrubbed):
        d = _digits(m.group(0))
        if len(d) >= 3 and d not in src_digits:
            errors.append(f"number {m.group(0).strip()!r} is not in the recall or your item")
    return errors


def is_medicine(recalls: list[Recall], item: Item | None) -> bool:
    if item and item.category in ("medicine", "natural_health"):
        return True
    for r in recalls:
        cat = (r.category + " " + r.organization).lower()
        if r.group == "health" and ("drug" in cat or "natural health" in cat or "marketed health" in cat
                                    or "controlled substances" in cat):
            return True
    return False
