"""Data contracts between code and agents (Pydantic v2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Group = Literal["consumer", "food", "health", "vehicles"]
GROUPS: tuple[Group, ...] = ("consumer", "food", "health", "vehicles")
Severity = Literal["urgent", "high", "medium", "info"]
SEV_RANK: dict[str, int] = {"info": 0, "medium": 1, "high": 2, "urgent": 3}
Verdict = Literal["confirmed", "likely", "check_label", "no_match"]


# ---------- recalls (written by code) ----------

class Product(BaseModel):
    brand: str = ""
    name: str = ""
    size: str = ""
    upcs: list[str] = []
    models: list[str] = []
    codes: list[str] = []      # lots, best-before, serials, years…


class VehicleRow(BaseModel):
    make: str
    model: str
    year: int | None = None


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

ItemCategory = Literal[
    "car_seat", "crib", "stroller", "infant_product", "toy", "appliance", "electronics",
    "furniture", "clothing", "cosmetic", "household", "sports", "tool", "food",
    "medicine", "natural_health", "medical_device", "vehicle", "tire", "other",
]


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

    def label(self) -> str:
        if self.category == "vehicle":
            return f"{self.year or ''} {self.make} {self.model}".strip()
        bits = [self.brand, self.product]
        if self.size:
            bits.append(self.size)
        if self.model:
            bits.append(f"(model {self.model})")
        if self.source == "receipt":
            bits.append(f"(receipt, bought {self.purchased})" if self.purchased else "(from a receipt)")
        return " ".join(b for b in bits if b)


class Household(BaseModel):
    province: str = ""
    kids_under_3: bool = False

    @field_validator("province", mode="before")
    @classmethod
    def _yaml_on(cls, v):
        # YAML 1.1 reads an unquoted ON as true; Ontario is the only province code affected.
        if v is True:
            return "ON"
        return "" if v in (None, False) else str(v).upper()


class Watchlist(BaseModel):
    household: Household = Household()
    watch_categories: list[str] = []
    items: list[Item] = []


# ---------- receipts (receipt-reader agent output) ----------

ReceiptCategory = Literal[
    "food", "medicine", "natural_health", "medical_device", "infant_product", "toy", "appliance",
    "electronics", "household", "cosmetic", "clothing", "furniture", "sports", "tool", "other",
]


class ReceiptItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: ReceiptCategory
    brand: str = Field("", max_length=80)
    product: str = Field(min_length=2, max_length=160)
    size: str = Field("", max_length=40)


class ReceiptStage(BaseModel):
    """Only products and a date. There are deliberately no fields for names, addresses,
    payment details, order numbers or prices."""
    model_config = ConfigDict(extra="forbid")
    is_receipt: bool
    purchase_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    store: str | None = Field(None, max_length=60)
    items: list[ReceiptItem] = []


# ---------- prefilter output (written by code, read by agents) ----------

class Pair(BaseModel):
    pair_id: str
    group: Group
    item_id: str
    recall_id: str
    why_candidate: list[str]
    code_found: str | None = None   # exact model/UPC/lot found in the recall text
    outside_province: bool = False


# ---------- agent outputs ----------

class MatchVerdict(BaseModel):
    pair_id: str
    verdict: Verdict
    evidence_quote: str | None = None
    reason: str
    code_verified: bool = False      # set by code
    overridden: bool = False         # set by code when code changed the agent's verdict


class MatchesStage(BaseModel):
    group: Group
    verdicts: list[MatchVerdict]


class RiskEntry(BaseModel):
    entry_id: str
    pair_ids: list[str] = Field(min_length=1)
    severity: Severity
    severity_reason: str


class WorthKnowing(BaseModel):
    recall_id: str
    severity: Literal["urgent", "high"]
    reason: str


class RiskStage(BaseModel):
    entries: list[RiskEntry]
    worth_knowing: list[WorthKnowing] = []


class ReportEntry(BaseModel):
    entry_id: str
    headline: str
    whats_wrong: str
    is_mine_affected: str
    what_to_do_now: list[str] = Field(min_length=1)
    remedy: str
    contact_phone: str | None = None
    contact_url: str | None = None


class WorthKnowingNote(BaseModel):
    recall_id: str
    headline: str
    summary: str


class ReportStage(BaseModel):
    entries: list[ReportEntry]
    worth_knowing: list[WorthKnowingNote] = []
