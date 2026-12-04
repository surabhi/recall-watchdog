"""Data contracts between code and agents (Pydantic v2): every hand-off in the run has a type here.

Recalls (written by source parsers), the watchlist and household, receipt-reader output, and each agent
stage (matcher -> AgentMatchesStage, risk-analyst -> RiskStage, action-writer -> ReportStage). Agent
models use extra="forbid" and length limits, so a malformed or over-long save is rejected with a field
error the agent can fix (stages.save_stage). Pydantic only checks shape; cross-record rules are in stages.py.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# WHAT: The four source groups, severities (ranked) and match verdicts.
# WHY:  Shared vocabulary for code and agents; Literal types make the agents' saves reject typos.
#       SEV_RANK is how "never below the code floor" is compared. There is no "no_match" verdict:
#       the matcher lists only matches, and anything it doesn't list is a non-match.
Group = Literal["consumer", "food", "health", "vehicles"]
GROUPS: tuple[Group, ...] = ("consumer", "food", "health", "vehicles")
Severity = Literal["urgent", "high", "medium", "info"]
SEV_RANK: dict[str, int] = {"info": 0, "medium": 1, "high": 2, "urgent": 3}
Verdict = Literal["confirmed", "likely", "check_label"]


# ---------- recalls (written by code) ----------

# WHAT: One row of a recall's "Affected products" table.
# WHY:  UPCs, model numbers and lot/best-before codes are what make a match "confirmed"; they're kept
#       as separate lists so code can look for exact codes and agents can quote them.
# WHO CALLS: built by sources.hc (_parse_table, _parse_pipe_list, parse_detail); stored on Recall.products.
class Product(BaseModel):
    brand: str = ""
    name: str = ""
    size: str = ""
    upcs: list[str] = []
    models: list[str] = []
    codes: list[str] = []      # lots, best-before, serials, years…


# WHAT: One make/model/year covered by a vehicle (or car-seat) recall.
# WHY:  Vehicle matching is make + model + year, not brand text.
#       Year is optional because some pages list a model without years.
# WHO CALLS: built by sources.hc.parse_detail (seat/tire pages) and sources.tc.to_recalls (CSV rows).
class VehicleRow(BaseModel):
    make: str
    model: str
    year: int | None = None


# WHAT: A normalized recall from any source (HC/CFIA page, HC index only, or TC CSV).
# WHY:  One shape for the matcher's catalog, the agents, the fact checker and the renderer. raw_text is the
#       source of truth for evidence quotes and fact checks; severity_floor/floor_reason are set by
#       severity.apply before agents see the recall; details_available=False marks a recall known only
#       from the index summary (kept, never dropped).
# WHO CALLS: built by sources.hc.parse_detail / from_index_only and sources.tc.to_recalls; re-loaded from
#       runs/<run>/recalls.json by pipeline.finish_matching and stages.Run.
class Recall(BaseModel):
    recall_id: str                       # "HC-83033" or "TC-2024304"
    publisher: Literal["HC", "CFIA", "TC"]
    group: Group
    title: str
    url: str
    organization: str = ""
    category: str = ""
    company: str = ""
    brands: list[str] = []
    issue: str = ""
    what_to_do: str = ""
    products: list[Product] = []
    affected_text: str = ""              # affected-products section when it isn't a table
    provinces: list[str] = []
    phones: list[str] = []
    official_class: str | None = None    # "Class 1" … / "Type I" …
    system: str = ""                     # TC system type (Brakes, Air bags…)
    vehicles: list[VehicleRow] = []
    published: str | None = None
    last_updated: str | None = None
    details_available: bool = True
    raw_text: str = ""
    severity_floor: Severity = "medium"
    floor_reason: str = ""


# ---------- watchlist ----------

# WHAT: Allowed watchlist categories.
# WHY:  Shown to the matcher with each item; "vehicle" requires make/model/year (watchlist.load);
#       medicine/natural_health trigger the medicine rule (facts.is_medicine); receipt categories set
#       how long an item is checked (receipts.keep_days).
ItemCategory = Literal[
    "car_seat", "crib", "stroller", "infant_product", "toy", "appliance", "electronics",
    "furniture", "clothing", "cosmetic", "household", "sports", "tool", "food",
    "medicine", "natural_health", "medical_device", "vehicle", "tire", "other",
]


# WHAT: One thing the household owns, from the watchlist YAML or from a receipt.
# WHY:  Optional model/upc/lot let code confirm a match exactly; source/purchased mark receipt items
#       (shown as "from a receipt" and expired by category). item_id is filled in by watchlist._item_id.
#       Vehicles reuse `model` for the model name and add make/year (checked in watchlist.load).
# WHO CALLS: validated from YAML via Watchlist (watchlist.load); built from receipts by receipts._to_item.
class Item(BaseModel):
    category: ItemCategory
    brand: str = ""
    product: str = ""
    model: str = ""          # model number; for vehicles: the model name (e.g. CR-V)
    upc: str = ""
    lot: str = ""
    make: str = ""           # vehicles
    year: int | None = None  # vehicles
    bought: int | None = None
    size: str = ""
    source: Literal["watchlist", "receipt"] = "watchlist"
    purchased: str | None = None   # YYYY-MM-DD, receipt items only
    item_id: str = ""

    # WHAT: Human-readable label, used everywhere an item is shown: report cards, `list`, agent views.
    # WHY:  The user and the agents need to recognize which item a match is about; one implementation
    #       keeps the wording the same in all of them. Receipt items say so, with the purchase date, so the
    #       user knows why something they didn't list is in the report.
    # WHO CALLS: stages.Run.item_view, render.build_context, watchlist.show / append_item / load (errors).
    def label(self) -> str:
        if self.category == "vehicle":
            return f"{self.year or ''} {self.make} {self.model}".strip()
        bits = [self.brand, self.product]
        if self.size:
            bits.append(self.size)
        if self.model:
            bits.append(f"(model {self.model})")
        if self.source == "receipt":
            bits.append(f"· 🧾 from a receipt, bought {self.purchased}" if self.purchased else "· 🧾 from a receipt")
        return " ".join(b for b in bits if b)


# WHAT: Province / territory code -> the name used in recall "Distribution" fields.
# WHY:  The household gives a code; recalls list full names (used by match.outside_province).
PROVINCES = {
    "BC": "British Columbia", "AB": "Alberta", "SK": "Saskatchewan", "MB": "Manitoba",
    "ON": "Ontario", "QC": "Quebec", "NB": "New Brunswick", "NS": "Nova Scotia",
    "PE": "Prince Edward Island", "NL": "Newfoundland and Labrador", "YT": "Yukon",
    "NT": "Northwest Territories", "NU": "Nunavut",
}


# WHAT: Household facts that change how recalls are judged.
# WHY:  province flags food recalls distributed elsewhere (shown as "check label", never dropped);
#       kids_under_3 lets the risk-analyst raise severity for infant products.
# WHO CALLS: validated as Watchlist.household; read by catalog.build_prompt, pipeline.finish_matching
#       (province) and stages.get_matches (shown to the risk-analyst).
class Household(BaseModel):
    province: str = ""
    kids_under_3: bool = False

    # WHAT: Normalize the province to its 2-letter code. Accepts a code or a full name in any case
    #       ("on", "Ontario", "PEI"); an unquoted YAML `ON` (read as True) becomes "ON"; anything else is an error.
    # WHY:  The province decides the "sold outside your province" flag. An unrecognized value used to flag
    #       every regional food recall as outside the province, so a typo now fails loudly instead.
    # WHO CALLS: Pydantic, whenever a Household is validated (watchlist.load, Watchlist.model_validate_json).
    @field_validator("province", mode="before")
    @classmethod
    def _province_code(cls, v):
        # YAML 1.1 reads an unquoted ON as true; Ontario is the only province code affected.
        if v is True:
            return "ON"
        if v in (None, False, ""):
            return ""
        key = " ".join(str(v).replace(".", "").split()).upper()
        if key in PROVINCES:
            return key
        for code, name in PROVINCES.items():
            if key == name.upper():
                return code
        if key in ("PEI", "NEWFOUNDLAND", "LABRADOR", "QUÉBEC"):
            return {"PEI": "PE", "NEWFOUNDLAND": "NL", "LABRADOR": "NL", "QUÉBEC": "QC"}[key]
        raise ValueError(f"unknown province {v!r}; use a 2-letter code like ON, BC or QC")


# WHAT: Tidy one watched-category phrase: "_" becomes a space, whitespace is collapsed, case is kept.
# WHY:  Free text written by the user ("car_seats", " E-bikes ") and the matcher's echo of it must compare
#       equal; the old snake_case values keep working as plain words. Case is kept for display; callers
#       lower-case when comparing.
# WHO CALLS: Watchlist._clean_categories (the user's side) and stages._save_matches (the matcher's side).
def normalize_category(value: str) -> str:
    return " ".join(value.replace("_", " ").split())


# WHAT: Most watched categories allowed, and the length range of one.
# WHY:  Each one is shown to the matcher in every run's prompt; a short list of short phrases keeps that
#       cheap and keeps the categories specific enough for the LLM to apply.
MAX_WATCH_CATEGORIES = 20
WATCH_CATEGORY_CHARS = (2, 60)


# WHAT: The whole watchlist file.
# WHY:  watch_categories drives the "Worth knowing" section. They are free text ("car seats", "toys",
#       "kitchen appliances", "e-bikes"): the recall-matcher (an LLM) decides which recalls belong to one,
#       so no keyword list has to know every way a recall can describe a product.
# WHO CALLS: watchlist.load / append_item (from YAML); pipeline.finish_matching, pipeline.snapshot_open,
#       run.run_matcher and stages.Run (from runs/<run>/watchlist.json).
class Watchlist(BaseModel):
    household: Household = Household()
    watch_categories: list[str] = []
    items: list[Item] = []

    # WHAT: Normalize the categories, drop case-insensitive duplicates, and reject anything that isn't a
    #       short phrase (a number, a nested list, an empty or very long string, too many entries).
    # WHY:  A malformed value used to be silently ignored, so the user simply never saw "Worth knowing".
    #       Now a mistake in the file stops the run with a clear message (watchlist.load_or_exit).
    # WHO CALLS: Pydantic, whenever a Watchlist is validated.
    @field_validator("watch_categories", mode="before")
    @classmethod
    def _clean_categories(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = [v]                      # `watch_categories: toys` written without brackets
        if not isinstance(v, list):
            raise ValueError("watch_categories must be a list of short phrases, e.g. [car seats, toys]")
        out: list[str] = []
        lo, hi = WATCH_CATEGORY_CHARS
        for raw in v:
            if not isinstance(raw, str):
                raise ValueError(f"watch category {raw!r} must be text, e.g. \"toys\"")
            cat = normalize_category(raw)
            if not lo <= len(cat) <= hi:
                raise ValueError(f"watch category {raw!r} must be {lo}-{hi} characters")
            if cat.lower() not in {c.lower() for c in out}:
                out.append(cat)
        if len(out) > MAX_WATCH_CATEGORIES:
            raise ValueError(f"at most {MAX_WATCH_CATEGORIES} watch categories")
        return out


# ---------- receipts (receipt-reader agent output) ----------

# WHAT: Categories the receipt-reader may assign (a subset of ItemCategory).
# WHY:  Constrains the agent's output, and the category decides how long a receipt item is checked.
ReceiptCategory = Literal[
    "food", "medicine", "natural_health", "medical_device", "infant_product", "toy", "appliance",
    "electronics", "household", "cosmetic", "clothing", "furniture", "sports", "tool", "other",
]


# WHAT: One product read from a receipt; extra="forbid" plus length limits.
# WHY:  Privacy by schema: there is no field for prices or personal data, and unknown fields are rejected.
#       product min_length=2 rejects empty or one-letter guesses from a blurry screenshot.
# WHO CALLS: validated as ReceiptStage.items inside receipts.save.
class ReceiptItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: ReceiptCategory
    brand: str = Field("", max_length=80)
    product: str = Field(min_length=2, max_length=160)
    size: str = Field("", max_length=40)


# WHAT: One purchase as saved by the receipt-reader. purchase_date must be a real calendar date, not in
#       the future and not before 2000.
# WHY:  Same privacy-by-schema rule. The date sets when an item stops being checked, so an impossible date
#       ("2026-13-45") or a far-future one (an item never expiring) is rejected and sent back to the agent.
# WHO CALLS: receipts.save, on each save_receipt call from the receipt-reader.
class ReceiptStage(BaseModel):
    """Only products and a date. There are deliberately no fields for names, addresses,
    payment details, order numbers or prices."""
    model_config = ConfigDict(extra="forbid")
    is_receipt: bool
    purchase_date: date | None = None
    store: str | None = Field(None, max_length=60)
    items: list[ReceiptItem] = []

    # WHAT: Reject a purchase date before 2000 or after today (None is allowed: the folder name may give it).
    # WHY:  See the class comment: an impossible date would make an item expire wrongly or never.
    # WHO CALLS: Pydantic, while validating a ReceiptStage.
    @field_validator("purchase_date")
    @classmethod
    def _plausible(cls, v: date | None) -> date | None:
        if v is not None and not (date(2000, 1, 1) <= v <= date.today()):
            raise ValueError("purchase_date must be between 2000-01-01 and today")
        return v


# ---------- agent outputs ----------

# WHAT: One match as the recall-matcher saves it: which item, which recall, how sure, and a quote.
# WHY:  The matcher does all the matching, so every match must carry word-for-word evidence from the
#       recall (checked in stages._save_matches). The quote is capped so a pasted paragraph doesn't count.
# WHO CALLS: validated as AgentMatchesStage.matches in stages._save_matches.
class AgentMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    recall_id: str
    verdict: Verdict
    evidence_quote: str = Field(min_length=3, max_length=300)   # REVIEW(M4): 3 chars lets "Recall" pass
    reason: str = Field(min_length=3, max_length=400)


# WHAT: A near miss the matcher looked at and decided is NOT the item (same brand, or same kind of product).
# WHY:  A rejection must be visible, not silent: the report lists these in a collapsed section, so a wrong
#       "not mine" (a judgment error, or a recall's text manipulating the model) can be spotted by a person.
# WHO CALLS: validated as AgentMatchesStage.ruled_out in stages._save_matches; shown by render.build_context.
class RuledOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    recall_id: str
    reason: str = Field(min_length=3, max_length=300)


# WHAT: A recall the matcher judged to belong to one of the household's watched categories (it need not
#       be one of their items), with the category and a one-sentence reason.
# WHY:  Categorizing recalls is a judgment call (a "Booster Seat" record, a "child restraint", a stroller
#       sold as a "travel system" are all things a parent watching "car seats" wants), so an LLM does it,
#       not keyword matching. Code then checks the facts (stages._save_matches, match.worth_knowing_candidates).
# WHO CALLS: validated as AgentMatchesStage.worth_knowing in stages._save_matches.
class WatchedRecall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recall_id: str
    category: str = Field(min_length=2, max_length=60)
    reason: str = Field(min_length=3, max_length=300)


# WHAT: The recall-matcher's whole output: matches, up to 60 near misses it ruled out, and up to 60 recalls in
#       the household's watched categories. Pairs in neither of the first two lists are clearly unrelated.
# WHY:  One validated save for the single matching call. Listing every item x recall pair (tens of
#       thousands) would be pointless output; the near misses are the ones worth showing a person. The
#       matcher already reads every recall, so tagging watched categories costs no extra Claude call.
# WHO CALLS: stages._save_matches (the recall-matcher's save_stage "matches").
class AgentMatchesStage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matches: list[AgentMatch]
    ruled_out: list[RuledOut] = Field(default=[], max_length=60)
    worth_knowing: list[WatchedRecall] = Field(default=[], max_length=60)


# WHAT: A matched (item, recall) pair after code post-processing: a stable pair_id ("food-1"), the
#       recall's group, and code facts (sold outside the province, recall updated since last reported).
# WHY:  The risk-analyst, action-writer and renderer refer to matches by pair_id.
#       Kept apart from the matcher's raw save so ids and code facts are never model output.
# WHO CALLS: built by pipeline.finish_matching (written to pairs.json); re-loaded by stages.Run.
class Pair(BaseModel):
    pair_id: str
    group: Group
    item_id: str
    recall_id: str
    outside_province: bool = False
    updated: bool = False            # this item+recall was reported before, and the recall has changed since


# WHAT: The matcher's verdict for a pair (stored in matches.json by pair_id).
# WHY:  The shape the risk-analyst, the action-writer and the report read.
#       Keyed by pair_id (not item/recall) so later stages need only one id.
# WHO CALLS: built by pipeline.finish_matching (written to matches.json).
class MatchVerdict(BaseModel):
    pair_id: str
    verdict: Verdict
    evidence_quote: str
    reason: str


# WHAT: The risk-analyst's grouping of matches into report entries, each with a severity.
# WHY:  Merges duplicate or updated notices for the same item and problem; severity is checked against
#       the code floor at save time.
# WHO CALLS: validated as RiskStage.entries in stages._save_risk.
class RiskEntry(BaseModel):
    entry_id: str
    pair_ids: list[str] = Field(min_length=1)
    severity: Literal["urgent", "high", "medium"]   # "info" can never pass the floor check, so it isn't offered
    severity_reason: str


# WHAT: A non-match recall picked for "Worth knowing" (urgent/high only).
# WHY:  Awareness of serious recalls in categories the household watches, kept separate from matches.
# WHO CALLS: validated as RiskStage.worth_knowing in stages._save_risk.
class WorthKnowing(BaseModel):
    recall_id: str
    severity: Literal["urgent", "high"]
    reason: str


# WHAT: The risk-analyst's whole output: report entries plus worth-knowing picks.
# WHY:  One validated save (stages._save_risk) that the action-writer and renderer build on.
# WHO CALLS: stages._save_risk (the risk-analyst's save_stage "risk").
class RiskStage(BaseModel):
    entries: list[RiskEntry]
    worth_knowing: list[WorthKnowing] = []


# WHAT: The action-writer's plain-English text for one risk entry.
# WHY:  Kept as separate fields so code can fact-check them and the template can lay them out.
#       Official URLs are added by code, not written by the agent.
# REVIEW(L15): no max_length on these fields.
# WHO CALLS: validated as ReportStage.entries in stages._save_report; rendered by render.build_context.
class ReportEntry(BaseModel):
    entry_id: str
    headline: str
    whats_wrong: str
    is_mine_affected: str
    what_to_do_now: list[str] = Field(min_length=1)
    remedy: str
    contact_phone: str | None = None
    contact_url: str | None = None


# WHAT: The action-writer's short note for one worth-knowing recall.
# WHY:  Fact-checked like report entries; the renderer adds the icon and official link.
# WHO CALLS: validated as ReportStage.worth_knowing in stages._save_report.
class WorthKnowingNote(BaseModel):
    recall_id: str
    headline: str
    summary: str


# WHAT: The action-writer's whole output: one entry per risk entry, one note per worth-knowing pick.
# WHY:  One validated save (stages._save_report); the renderer reads it.
# WHO CALLS: stages._save_report (the action-writer's save_stage "report").
class ReportStage(BaseModel):
    entries: list[ReportEntry]
    worth_knowing: list[WorthKnowingNote] = []
