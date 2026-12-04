"""Health Canada / CFIA "Recalls and Safety Alerts" -> schemas.Recall (code only, no agents).

1. A JSON index (all recalls, summary fields only), downloaded in bulk and cached.
2. Each recall's detail page, which has the affected-products table (UPCs, models,
   lot codes), distribution, dates, class and contact phone numbers; parsed with BeautifulSoup.
Covers consumer, food, health, and Transport Canada's child-seat and tire records. A page that can't be
fetched or parsed falls back to index fields, so no recall is ever dropped. Entry: load_recalls.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date

import httpx
from bs4 import BeautifulSoup, Tag

from .. import config
from ..facts import PHONE_RE
from ..schemas import Group, Product, Recall, VehicleRow

# WHAT: The index's "Organization" value -> our source group.
# WHY:  The group picks the severity-floor rules (severity.floor), the province flag (food only),
#       the medicine rule (health) and the report's pair ids ("food-1"). Unknown organizations fall back
#       to "consumer" (group_for), so a recall is never dropped.
ORG_TO_GROUP: dict[str, Group] = {
    "CFIA": "food",
    "Consumer product safety": "consumer",
    "Drugs and health products": "health",
    "Medical devices": "health",
    "Marketed health products": "health",
    "Controlled substances and cannabis": "health",
    "Communications and Public Affairs Branch": "consumer",
}
# WHAT: Transport Canada index categories kept from this index instead of the TC CSVs: any category that
#       mentions a seat or a tire ("Child Car Seat", "Booster Seat", "Booster Seat - Child Car Seat",
#       "Tire", "Car - Tire", ...).
# WHY:  Child car seats and booster seats are not in the vehicle CSVs at all (verified 2026-12-03: no seat
#       category in the CSV), so this index is their only source. Categories are combined with " - ", so an
#       exact-name check silently dropped every booster-seat recall. Tires ARE in both sources (e.g. recall
#       2026546); pipeline._dedupe_tc keeps the page version, so matching broadly here is safe.
TC_INDEX_CATEGORY = re.compile(r"\b(seat|tire)s?\b", re.I)

# WHAT: The province names that appear in "Distribution" (phone numbers use facts.PHONE_RE).
# WHY:  Provinces drive the "sold outside your province" flag.
# REVIEW(U6): duplicates schemas.PROVINCES.values(); derive it from there plus the two "National" values.
PROVINCES = [
    "British Columbia", "Alberta", "Saskatchewan", "Manitoba", "Ontario", "Quebec",
    "New Brunswick", "Nova Scotia", "Prince Edward Island", "Newfoundland and Labrador",
    "Yukon", "Northwest Territories", "Nunavut", "National", "Possibly National",
]


# ---------------- index ----------------

# WHAT: The full JSON index (~16 MB, ~34k recalls): the cached copy if it is younger than
#       index_max_age_hours, else a conditional download (If-None-Match / If-Modified-Since) that returns
#       304 when the agency hasn't published a new file, so only a changed index is downloaded again.
# WHY:  One bulk download per run, whatever you own (privacy). The server sends ETag and Last-Modified
#       (checked 2026-12-03) and the file changes about once a day, so most re-checks cost a few hundred
#       bytes instead of 16 MB (review I4). The cache is keyed by file age, not by window, since the index
#       always holds every recall.
# WHO CALLS: pipeline.prepare, once per run (the result is shared by the HC and TC steps).
def fetch_index(client: httpx.Client) -> list[dict]:
    cache = config.CACHE_DIR / "hc_index.json"
    tags = config.CACHE_DIR / "hc_index.headers.json"
    max_age = config.settings()["fetch"]["index_max_age_hours"] * 3600
    if cache.exists() and time.time() - cache.stat().st_mtime < max_age:
        return json.loads(cache.read_text())
    headers = {}
    if cache.exists() and tags.exists():
        saved = json.loads(tags.read_text())
        headers = {k: v for k, v in (("If-None-Match", saved.get("etag")),
                                     ("If-Modified-Since", saved.get("last_modified"))) if v}
    resp = client.get(config.HC_INDEX_URL, timeout=120, headers=headers)
    if resp.status_code == 304:
        cache.touch()                                  # still current: restart the max-age clock
        return json.loads(cache.read_text())
    resp.raise_for_status()
    data = resp.json()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data))
    tags.write_text(json.dumps({"etag": resp.headers.get("etag"), "last_modified": resp.headers.get("last-modified")}))
    return data


# WHAT: Transport Canada recall number -> its official recalls-rappels page, from the index's TC entries
#       (titled "Transport Canada Recall - 2026440 - TOYOTA").
# WHY:  The vehicle CSVs have no URL, and the page address includes a make slug that can't be built
#       reliably, so the real link is looked up here.
# WHO CALLS: pipeline.prepare, which passes the map to sources.tc.load_recalls.
def tc_recall_urls(index: list[dict]) -> dict[str, str]:
    out = {}
    for r in index:
        m = re.search(r"Recall - (\d{6,})", r.get("Title", ""))
        if r.get("Organization") == "TC" and m and r.get("URL"):
            out[m.group(1)] = r["URL"]
    return out


# WHAT: Index entries updated on or after `since` (ISO date strings compare correctly), skipping
#       Transport Canada vehicle entries.
# WHY:  Selecting by "Last updated" catches updated notices; vehicles come from the richer TC CSVs,
#       except child/booster seats and tires (TC_INDEX_CATEGORY).
# WHO CALLS: load_recalls.
def select_window(index: list[dict], since: date) -> list[dict]:
    out = []
    for r in index:
        updated = r.get("Last updated") or ""
        if updated < since.isoformat():
            continue
        org = r.get("Organization", "")
        if org == "TC" and not TC_INDEX_CATEGORY.search(r.get("Category") or ""):
            continue  # other vehicles come from the Transport Canada CSVs
        out.append(r)
    return out


# WHAT: The source group for an index entry (TC -> vehicles; otherwise ORG_TO_GROUP, default consumer).
# WHY:  Every Recall needs a group (see ORG_TO_GROUP); the default means a new organization name is kept.
# WHO CALLS: parse_detail, from_index_only.
def group_for(entry: dict) -> Group:
    if entry.get("Organization") == "TC":
        return "vehicles"
    return ORG_TO_GROUP.get(entry.get("Organization", ""), "consumer")


# WHAT: The publisher label (CFIA / TC / HC) shown in agent views.
# WHY:  Agents and _dedupe_tc need to know which agency issued the notice (TC entries from this index
#       are the ones that may duplicate a CSV recall).
# WHO CALLS: parse_detail, from_index_only.
def publisher_for(entry: dict) -> str:
    org = entry.get("Organization", "")
    return "CFIA" if org == "CFIA" else "TC" if org == "TC" else "HC"


# ---------------- detail pages ----------------

# WHAT: Fetch a recall's detail page, cached by NID + last-updated date, pausing between requests;
#       None on HTTP failure.
# WHY:  The index has no UPCs, models, lots or provinces, so the page is needed. The cache means only
#       new or updated recalls are fetched; the pause is polite to the government site. None makes the
#       caller fall back to index-only data; pipeline.prepare marks the source failed if too many pages fail.
# WHO CALLS: load_recalls, once per index entry in the window (sequentially).
# REVIEW(T13): any 200 response is cached forever, even a maintenance/redesigned page; check for the
#       expected sections before caching (see parse_detail's details_available).
def fetch_detail(client: httpx.Client, entry: dict, pause: float) -> str | None:
    """Return the page HTML (cached by NID + last-updated date), or None on failure."""
    nid, updated = entry["NID"], entry.get("Last updated") or "na"
    cache = config.CACHE_DIR / "hc_pages" / f"{nid}_{updated}.html"
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    try:
        resp = client.get(entry["URL"], timeout=30, follow_redirects=True)
        resp.raise_for_status()
    except httpx.HTTPError:
        return None
    finally:
        time.sleep(pause)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(resp.text, encoding="utf-8")
    return resp.text


# WHAT: Collapse whitespace.
# WHY:  Page text is full of layout newlines/indentation; quotes and fact checks compare normalized text.
# WHO CALLS: nearly every parser here (_leaf_items, _inline_fields, _additional_info, _parse_table,
#       parse_detail, from_index_only).
def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# WHAT: The text of the innermost Drupal ".field--item" elements under a tag.
# WHY:  The site nests field items; taking only the leaves avoids duplicated text.
# WHO CALLS: _inline_fields.
def _leaf_items(tag: Tag) -> list[str]:
    items = [i for i in tag.select(".field--item") if not i.select(".field--item")]
    return [_clean(i.get_text(" ")) for i in items if _clean(i.get_text(" "))]


# WHAT: The summary section's inline "Label: value(s)" fields (Brand(s), Distribution, Issue, What to do...).
# WHY:  The structured way to get brands and provinces from the page.
#       setdefault keeps the first occurrence if a label repeats.
# WHO CALLS: parse_detail, on the summary section.
def _inline_fields(scope: Tag) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for div in scope.select("div.field--label-inline"):
        label_el = div.select_one(".field--label")
        if not label_el:
            continue
        label = _clean(label_el.get_text(" "))
        values = _leaf_items(div)
        if values:
            fields.setdefault(label, values)
    return fields


# WHAT: Headings in the "Additional information" section that start a new field.
# WHY:  That section is plain text, not labeled fields, so it's split on these known headings.
DETAIL_LABELS = [
    "Original published date:", "Alert / recall type", "Category", "Companies",
    "Published by", "Audience", "Distribution", "Recall class", "Recall date",
    "Identification number", "Background", "Details",
]


# WHAT: Turn the "Additional information" text into {heading: text} using DETAIL_LABELS.
# WHY:  Source of the published date, category, companies, class and distribution when they aren't inline fields.
# WHO CALLS: parse_detail, on the "Additional information" section.
def _additional_info(section: Tag | None) -> dict[str, str]:
    if section is None:
        return {}
    lines = [_clean(x) for x in section.get_text("\n").split("\n")]
    lines = [x for x in lines if x]
    out: dict[str, list[str]] = {}
    current = None
    for line in lines:
        if line in DETAIL_LABELS:
            current = line.rstrip(":")
            out.setdefault(current, [])
        elif current:
            out[current].append(line)
    return {k: " ".join(v) for k, v in out.items()}


# WHAT: Parse one affected-products table into Products, mapping columns by header (or data-label) to
#       upcs / brand / models / name / size; any other column (lot, best-before, NPN/DIN...) goes to codes.
#       Cells are split on ";" and newlines.
# WHY:  These codes let the matcher reach a "confirmed" verdict (exact UPC/model/lot), and give the
#       action-writer the exact codes to tell the user to compare on their label.
#       Columns are matched by header words, not position, because tables differ between agencies.
# WHO CALLS: parse_detail, for each table in the affected-products section.
def _parse_table(table: Tag) -> list[Product]:
    headers = [_clean(th.get_text(" ")) for th in table.select("thead th")]
    products = []
    for tr in table.select("tbody tr"):
        cells = tr.find_all("td")
        prod = Product()
        for i, td in enumerate(cells):
            label = (td.get("data-label") or (headers[i] if i < len(headers) else "")).lower()
            parts = [_clean(p) for p in re.split(r"[;\n]", td.get_text("\n")) if _clean(p)]
            value = " ".join(parts)
            if not value:
                continue
            if "upc" in label:
                prod.upcs += parts
            elif "brand" in label:
                prod.brand = value
            elif "model" in label or "catalog" in label:
                prod.models += parts
            elif "product" in label or label in ("name", "item", "description"):
                prod.name = (prod.name + " " + value).strip()
            elif "format" in label or "size" in label:
                prod.size = value
            else:  # code, lot, serial, NPN/DIN, strength, years…
                prod.codes += parts
        products.append(prod)
    return products


# WHAT: Parse Transport Canada's "YEAR | MAKE | MODEL, ..." list (car-seat pages) into one Product per
#       make/model, with the years as codes.
# WHY:  Car-seat pages have no table; this gives the matcher brand/model and gives vehicle rows their years.
# WHO CALLS: parse_detail, only when the affected-products section has no table but contains "|".
# REVIEW(L16): splitting on "," breaks a model name that contains a comma.
def _parse_pipe_list(text: str) -> list[Product]:
    """Transport Canada style: '2020 | BRITAX | B-SAFE 35, 2021 | BRITAX | …'."""
    products: dict[tuple[str, str], Product] = {}
    for chunk in text.split(","):
        bits = [b.strip() for b in chunk.split("|")]
        if len(bits) != 3:
            continue
        year, make, model = bits
        key = (make, model)
        prod = products.setdefault(key, Product(brand=make, name=model, models=[model]))
        y = year.split(".")[0]
        if y.isdigit() and y not in prod.codes:
            prod.codes.append(y)
    return list(products.values())


# WHAT: Build a full Recall from a detail page: summary fields, additional info, affected products
#       (table or pipe list), issue / what-to-do sections, provinces, phone numbers, class, and vehicle
#       rows for TC car-seat/tire pages. raw_text is the main text without the "Get notified" footer.
# WHY:  This is the record every later step relies on for matching, quoting and fact checking.
#       Fallbacks to index fields keep a recall usable when a section is missing.
#       Text fields are capped (affected 4k, raw 12k chars) to keep recalls.json and agent views bounded.
# WHO CALLS: load_recalls, for each page fetch_detail returned (exceptions fall back to from_index_only).
def parse_detail(html: str, entry: dict) -> Recall:
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find("main") or soup
    for t in main(["script", "style", "nav"]):
        t.decompose()

    summary = main.select_one("section.ar-summary") or main
    fields = _inline_fields(summary)
    info = _additional_info(main.select_one("section.ar-additional-info"))

    affected = main.select_one("section.ar-affected-products")
    products: list[Product] = []
    affected_text = ""
    if affected:
        for table in affected.select("table"):
            products += _parse_table(table)
        affected_text = _clean(affected.get_text(" ")).removeprefix("Affected products").strip()
        if not products and "|" in affected_text:
            products = _parse_pipe_list(affected_text)

    # WHAT: Whitespace-cleaned text of one named page section ("" if absent).
    # WHY:  The long issue / what-to-do sections are richer than the summary's inline fields.
    # WHO CALLS: parse_detail (this enclosing function), for the issue and what-to-do sections.
    def section_text(cls: str) -> str:
        sec = main.select_one(f"section.{cls}")
        if not sec:
            return ""
        return _clean(sec.get_text(" "))

    issue_long = section_text("ar-issue-long").removeprefix("Issue").strip()
    action_long = section_text("ar-action-long").removeprefix("What you should do").strip()
    raw_text = _clean(main.get_text(" "))
    raw_text = raw_text.split("Get notified Receive emails")[0]

    brands = fields.get("Brand(s)", [])
    provinces = fields.get("Distribution") or [
        p for p in PROVINCES if p in info.get("Distribution", "")
    ]
    phones = sorted({_clean(m.group(0)) for m in PHONE_RE.finditer(raw_text)})
    recall_class = (entry.get("Recall class") or "").strip() or info.get("Recall class") or None
    if recall_class in ("", "--"):
        recall_class = None

    group = group_for(entry)
    vehicles: list[VehicleRow] = []
    if group == "vehicles":
        for p in products:
            for y in p.codes or [""]:
                vehicles.append(VehicleRow(make=p.brand, model=p.name, year=int(y) if y.isdigit() else None))

    return Recall(
        recall_id=f"HC-{entry['NID']}",
        publisher=publisher_for(entry),  # type: ignore[arg-type]
        group=group,
        title=_clean(entry.get("Title", "")),
        url=entry["URL"],
        organization=entry.get("Organization", ""),
        category=info.get("Category") or entry.get("Category", ""),
        company=info.get("Companies", ""),
        brands=brands,
        issue=issue_long or " / ".join(fields.get("Issue", [])) or entry.get("Issue", ""),
        what_to_do=action_long or " ".join(fields.get("What to do", [])) or entry.get("What you should do", ""),
        products=products,
        affected_text=affected_text[:4000],
        provinces=provinces,
        phones=phones,
        official_class=recall_class,
        vehicles=vehicles,
        published=(info.get("Original published date") or None),
        last_updated=entry.get("Last updated"),
        details_available=True,   # REVIEW(T13): True even if no expected section was found on the page
        raw_text=raw_text[:12000],
    )


# WHAT: A Recall built from index fields only (details_available=False).
# WHY:  "Never silently drop a recall": when a page can't be fetched or parsed, the recall still goes
#       through the matcher, and the report says some details were unavailable.
#       details_available=False also keeps it out of seen.json, so it's matched again once the page loads.
# WHO CALLS: load_recalls, when fetch_detail returned None or parse_detail raised.
def from_index_only(entry: dict) -> Recall:
    """Fallback when the detail page can't be fetched or parsed: keep the recall."""
    text = " ".join(str(entry.get(k, "")) for k in ("Title", "Product", "Issue", "What you should do", "Category"))
    cls = (entry.get("Recall class") or "").strip()
    return Recall(
        recall_id=f"HC-{entry['NID']}",
        publisher=publisher_for(entry),  # type: ignore[arg-type]
        group=group_for(entry),
        title=_clean(entry.get("Title", "")),
        url=entry["URL"],
        organization=entry.get("Organization", ""),
        category=entry.get("Category", ""),
        issue=entry.get("Issue", ""),
        what_to_do=entry.get("What you should do", ""),
        official_class=cls if cls not in ("", "--") else None,
        last_updated=entry.get("Last updated"),
        details_available=False,
        raw_text=_clean(text),
    )


# WHAT: Source entry point: index (passed in by pipeline.prepare, or fetched) -> window -> fetch and parse
#       each page (sequential, paced), with progress logging and an index-only fallback per recall.
# WHY:  Called by pipeline.prepare inside its own try/except, so a Health Canada failure (e.g. the index
#       is down) marks only this source as failed. Pages are fetched one at a time with a pause, which is
#       slow on a first run but polite; the page cache makes later runs fast.
# WHO CALLS: pipeline.prepare.
def load_recalls(client: httpx.Client, since: date, log=print, index: list[dict] | None = None) -> list[Recall]:
    index = index if index is not None else fetch_index(client)
    entries = select_window(index, since)
    pause = config.settings()["fetch"]["seconds_between_pages"]
    recalls = []
    for n, entry in enumerate(entries, 1):
        if n % 25 == 0:
            log(f"  Health Canada/CFIA pages: {n}/{len(entries)}")
        html = fetch_detail(client, entry, pause)
        try:
            recalls.append(parse_detail(html, entry) if html else from_index_only(entry))
        except Exception as exc:  # a layout change must never drop a recall
            log(f"  could not parse {entry.get('URL')}: {exc}")
            recalls.append(from_index_only(entry))
    return recalls
