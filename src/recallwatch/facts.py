"""Code fact checks on the action-writer's text: every phone number, link, dollar amount and 3+ digit number
in the report must come from the recall (or the user's own watchlist item), never from the model.

Also the medicine rule helpers: is_medicine decides when the pharmacist/doctor first step is required, and
unsupported_stop_phrases catches a "stop taking it" the recall itself didn't say. All are called from
stages._save_report (errors go back to the agent); PHONE_RE is shared with sources/hc.py.
"""

from __future__ import annotations

import re
from functools import lru_cache
from urllib.parse import urlparse

from . import config
from .schemas import Item, Recall

# WHAT: Patterns for North American phone numbers, URLs/bare domains, and runs of digits.
# WHY:  These are the checkable facts in report text: what a person would call, visit or compare.
#       hc.py imports PHONE_RE from here, so phone numbers are found the same way in both places.
PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")
# REVIEW(L13): bare domains are only recognized for .ca/.com/.org/.net/.gov.
URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s)\]>\"']+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:ca|com|org|net|gov)\b(?:/[^\s)\]>\"']*)?", re.I
)
DIGITS_RE = re.compile(r"\d[\d\s-]*\d|\d")


# WHAT: Government domains always allowed in links (config/url_allowlist.txt).
# WHY:  Official recall pages are safe to link even when the recall text doesn't contain the exact URL.
#       A config file (not code) so the list can be reviewed and extended; cached for the process.
# WHO CALLS: check, for every link in the report text.
@lru_cache
def allowlist() -> tuple[str, ...]:
    path = config.CONFIG_DIR / "url_allowlist.txt"
    lines = [line.strip().lower() for line in path.read_text().splitlines()]
    return tuple(line for line in lines if line and not line.startswith("#"))


# WHAT: Strip everything except digits.
# WHY:  Lets "1-888-427-4829", "(888) 427 4829" and "8884274829" compare equal.
# WHO CALLS: _source_facts and check.
def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


# WHAT: The host of a URL or bare domain, lower-case, without "www.".
# WHY:  Allowlist and recall-domain checks compare hosts, not full URLs, so a deep link on an official
#       or recall-mentioned site passes while a look-alike domain doesn't.
# WHO CALLS: _source_facts and check.
def _domain(url: str) -> str:
    if not url.startswith("http"):
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    return host.removeprefix("www.")


# WHAT: All the text the report is allowed to take facts from: the recalls' fields and codes, plus the
#       user's own item fields.
# WHY:  "Copied, not invented": a number may appear in the report only if it appears here. The item's own
#       fields count because "your model 1234 is affected" is a legitimate thing to write.
# WHO CALLS: check.
def source_text(recalls: list[Recall], item: Item | None) -> str:
    bits: list[str] = []
    for r in recalls:
        bits += [
            r.title,
            r.url,
            r.raw_text,
            r.affected_text,
            r.issue,
            r.what_to_do,
            r.published or "",
            r.last_updated or "",
            r.official_class or "",
            " ".join(r.phones),
        ]
        for p in r.products:
            bits += [p.brand, p.name, p.size, *p.upcs, *p.models, *p.codes]
        for v in r.vehicles:
            bits.append(f"{v.year or ''} {v.make} {v.model}")
    if item:
        bits += [
            item.brand,
            item.product,
            item.model,
            item.upc,
            item.lot,
            item.make,
            str(item.year or ""),
            str(item.bought or ""),
        ]
    # " | " between fields so digits from two neighbouring fields never join into one number.
    return " | ".join(bits)


# WHAT: Amounts like "$25", "$1,299.99" -> "25", "1299.99".
# WHY:  A refund amount is a fact the user acts on; it must be one the recall states.
AMOUNT_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{2})?)")


# WHAT: The set of dollar amounts in a text, without "$" and commas.
# WHY:  Compared as whole values between the report and the recall, so "$25" can't pass on "$250".
# WHO CALLS: _source_facts (recall side) and check (report side).
def _amounts(text: str) -> set[str]:
    return {m.group(1).replace(",", "") for m in AMOUNT_RE.finditer(text)}


# WHAT: The facts in the source, as sets of whole values: numbers (both as printed groups like
#       "0 60383 02484 0" -> "060383024840", and as single digit runs), phone numbers (last 10 digits),
#       website hosts, and dollar amounts.
# WHY:  Comparing whole values, not substrings of one long digit string, means an invented "lot 2484"
#       doesn't pass just because 2484 is part of a real UPC, and "x.com" doesn't pass because the recall
#       mentions "britax.com".
# WHO CALLS: check, once per call (the source is the entry's recalls plus its item).
def _source_facts(src: str) -> dict[str, set[str]]:
    return {
        "numbers": {_digits(m.group(0)) for m in DIGITS_RE.finditer(src)} | set(re.findall(r"\d+", src)),
        "phones": {_digits(m.group(0))[-10:] for m in PHONE_RE.finditer(src)},
        "hosts": {_domain(m.group(0).rstrip(".,;:")) for m in URL_RE.finditer(src)} - {""},
        "amounts": _amounts(src),
    }


# WHAT: Return an error for every phone number not in the source, every link whose host is neither
#       allowlisted nor a host (or subdomain of a host) the recall mentions, every dollar amount not in the
#       recall, and every 3+ digit number that isn't a whole number from the source.
# WHY:  A wrong phone number, link, amount or lot code in the action steps is the most harmful thing the
#       writer could produce. Errors go back to the agent to fix. Numbers under 3 digits are skipped
#       because step counts and small quantities would make every report fail.
# WHO CALLS: stages._save_report, for every report entry and every worth-knowing note.
def check(text: str, recalls: list[Recall], item: Item | None) -> list[str]:
    errors: list[str] = []
    facts = _source_facts(source_text(recalls, item))

    for m in PHONE_RE.finditer(text):
        if _digits(m.group(0))[-10:] not in facts["phones"]:
            errors.append(f"phone number {m.group(0)!r} is not in the recall")

    for m in URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;:")
        dom = _domain(url)
        if not dom or "." not in dom:
            continue
        allowed = any(dom == a or dom.endswith("." + a) for a in allowlist())
        in_recall = any(dom == h or dom.endswith("." + h) for h in facts["hosts"])
        if not allowed and not in_recall:
            errors.append(f"link {url!r} is not an official domain and isn't in the recall")

    for amount in _amounts(text) - facts["amounts"]:
        errors.append(f"amount ${amount} is not in the recall")

    # Every number of 3+ digits (codes, UPCs, lots, dates) must be a whole number from the source.
    # Phones, URLs and amounts were checked above, so they're removed first.
    scrubbed = AMOUNT_RE.sub(" ", PHONE_RE.sub(" ", URL_RE.sub(" ", text)))
    for m in DIGITS_RE.finditer(scrubbed):
        d = _digits(m.group(0))
        if len(d) < 3 or d in facts["numbers"]:
            continue
        # A printed group can be split differently ("060383 024840"): accept it if each run is a source number.
        if all(part in facts["numbers"] for part in re.findall(r"\d+", m.group(0)) if len(part) >= 3):
            continue
        errors.append(f"number {m.group(0).strip()!r} is not in the recall or your item")
    return errors


# WHAT: Does the medicine rule apply? Yes if the item is a medicine or natural health product, or any
#       recall is a drug / natural health / marketed health / controlled substance recall. Medical
#       devices are excluded.
# WHY:  Decides when the first action step must be "talk to your pharmacist or doctor" (a hard safety
#       rule). Checking both the item and the recall makes it hard to miss. Devices are excluded because
#       "stop using it" is the right advice for, say, a faulty thermometer.
# WHO CALLS: stages._save_report (enforce), stages.get_risk (tell the writer), render._fallback_text
#       (add the step to a code-written card).
def is_medicine(recalls: list[Recall], item: Item | None) -> bool:
    if item and item.category in ("medicine", "natural_health"):
        return True
    for r in recalls:
        cat = (r.category + " " + r.organization).lower()
        if r.group == "health" and (
            "drug" in cat or "natural health" in cat or "marketed health" in cat or "controlled substances" in cat
        ):
            return True
    return False


# WHAT: Phrases that tell someone to stop, or get rid of, a product on their own.
# WHY:  For a medicine, stopping abruptly can be more dangerous than the recall's hazard, so the report
#       must route that decision through a pharmacist or doctor (config.MEDICINE_STEP).
STOP_MEDICINE_RE = re.compile(
    r"\b(stop (?:taking|using)|discontinue|do not (?:take|use)|don'?t (?:take|use)|"
    r"throw (?:it |them |this )?away|dispose of|discard)\b",
    re.I,
)


# WHAT: The stop/discard phrases in `text` that the recalls don't themselves use (case, curly apostrophes
#       and spacing ignored).
# WHY:  The writer may repeat the agency's own instruction ("Stop using the product and consult a health
#       care professional"), but must never add a stop instruction the recall didn't give. Returns the
#       phrases (deduplicated) so the error message can quote exactly what to remove.
# WHO CALLS: stages._save_report, for medicine entries, on all text except the required first step.
def unsupported_stop_phrases(text: str, recalls: list[Recall]) -> list[str]:
    # WHAT: Lower-case, straight apostrophes, single spaces.
    # WHY:  "Don’t  take" in a report must equal "don't take" in the recall.
    # WHO CALLS: unsupported_stop_phrases (this enclosing function), on both the recall and the report text.
    def norm(s: str) -> str:
        return re.sub(r"\s+", " ", s.replace("\u2019", "'")).lower()

    source = norm(" ".join(f"{r.what_to_do} {r.issue} {r.raw_text}" for r in recalls))
    found = [norm(m.group(0)) for m in STOP_MEDICINE_RE.finditer(norm(text))]
    return sorted({f for f in found if f not in source})
