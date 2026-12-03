"""Health Canada / CFIA "Recalls and Safety Alerts".

1. A JSON index (all recalls, summary fields only).
2. Each recall's detail page, which has the affected-products table (UPCs, models,
   lot codes), distribution, dates, class and contact phone numbers.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from bs4 import BeautifulSoup, Tag

from .. import config
from ..schemas import Group, Product, Recall, VehicleRow

ORG_TO_GROUP: dict[str, Group] = {
    "CFIA": "food",
    "Consumer product safety": "consumer",
    "Drugs and health products": "health",
    "Medical devices": "health",
    "Marketed health products": "health",
    "Controlled substances and cannabis": "health",
    "Communications and Public Affairs Branch": "consumer",
}
# Transport Canada records that aren't in the vehicle CSVs.
TC_INDEX_CATEGORIES = {"Child Car Seat", "Tire"}

PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")
PROVINCES = [
    "British Columbia", "Alberta", "Saskatchewan", "Manitoba", "Ontario", "Quebec",
    "New Brunswick", "Nova Scotia", "Prince Edward Island", "Newfoundland and Labrador",
    "Yukon", "Northwest Territories", "Nunavut", "National", "Possibly National",
]


# ---------------- index ----------------

def fetch_index(client: httpx.Client) -> list[dict]:
    cache = config.CACHE_DIR / "hc_index.json"
    max_age = config.settings()["fetch"]["index_max_age_hours"] * 3600
    if cache.exists() and time.time() - cache.stat().st_mtime < max_age:
        return json.loads(cache.read_text())
    resp = client.get(config.HC_INDEX_URL, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data))
    return data


def select_window(index: list[dict], since: date) -> list[dict]:
    out = []
    for r in index:
        updated = r.get("Last updated") or ""
        if updated < since.isoformat():
            continue
        org = r.get("Organization", "")
        if org == "TC" and r.get("Category") not in TC_INDEX_CATEGORIES:
            continue  # vehicles come from the Transport Canada CSVs
        out.append(r)
    return out


def group_for(entry: dict) -> Group:
    if entry.get("Organization") == "TC":
        return "vehicles"
    return ORG_TO_GROUP.get(entry.get("Organization", ""), "consumer")


def publisher_for(entry: dict) -> str:
    org = entry.get("Organization", "")
    return "CFIA" if org == "CFIA" else "TC" if org == "TC" else "HC"


# ---------------- detail pages ----------------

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


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _leaf_items(tag: Tag) -> list[str]:
    items = [i for i in tag.select(".field--item") if not i.select(".field--item")]
    return [_clean(i.get_text(" ")) for i in items if _clean(i.get_text(" "))]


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


DETAIL_LABELS = [
    "Original published date:", "Alert / recall type", "Category", "Companies",
    "Published by", "Audience", "Distribution", "Recall class", "Recall date",
    "Identification number", "Background", "Details",
]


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
        details_available=True,
        raw_text=raw_text[:12000],
    )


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


def load_recalls(client: httpx.Client, since: date, log=print) -> list[Recall]:
    index = fetch_index(client)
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
