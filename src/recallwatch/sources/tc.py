"""Transport Canada Vehicle Recalls Database (open data CSVs).

The daily file covers recalls updated in the last 60 days. The monthly full file
(~200 MB) is streamed only when the window reaches further back (first run).
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import date, timedelta

import httpx

from .. import config
from ..schemas import Recall, VehicleRow

FIELDS_NEEDED = (
    "RECALL_NUMBER_NUM", "YEAR", "CATEGORY_ETXT", "MAKE_NAME_NM", "MODEL_NAME_NM",
    "SYSTEM_TYPE_ETXT", "NOTIFICATION_TYPE_ETXT", "COMMENT_ETXT", "RECALL_DATE_DTE",
    "LAST_UPDATE_DATE", "MANUFACTURER_NAME_NM", "UNIT_AFFECTED_NBR",
)


def _row_date(row: dict) -> str:
    return max(row.get("LAST_UPDATE_DATE") or "", row.get("RECALL_DATE_DTE") or "")[:10]


def _stream_rows(client: httpx.Client, url: str, since: date):
    with client.stream("GET", url, timeout=600) as resp:
        resp.raise_for_status()
        def lines():
            for n, line in enumerate(resp.iter_lines()):
                yield (line.lstrip("﻿") if n == 0 else line) + "\n"  # keep newlines inside quoted fields
        reader = csv.DictReader(lines())
        for row in reader:
            if _row_date(row) >= since.isoformat():
                yield {k: row.get(k, "") for k in FIELDS_NEEDED}


def fetch_rows(client: httpx.Client, since: date, today: date, log=print) -> list[dict]:
    rows = list(_stream_rows(client, config.TC_60DAY_URL, since))
    if since < today - timedelta(days=58):
        cache = config.CACHE_DIR / f"tc_full_since_{since.isoformat()}.json"
        if cache.exists():
            rows += json.loads(cache.read_text())
        else:
            log("  Transport Canada: streaming the full monthly file once (~200 MB)…")
            full = list(_stream_rows(client, config.TC_FULL_URL, since))
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(full))
            rows += full
    return rows


def rows_from_csv_text(text: str, since: date) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    return [{k: r.get(k, "") for k in FIELDS_NEEDED} for r in reader if _row_date(r) >= since.isoformat()]


def _year(value: str) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def to_recalls(rows: list[dict]) -> list[Recall]:
    by_number: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_number[r["RECALL_NUMBER_NUM"].split(".")[0]].append(r)
    recalls = []
    for number, group_rows in by_number.items():
        first = group_rows[0]
        seen: set[tuple] = set()
        vehicles = []
        for r in group_rows:
            key = (r["MAKE_NAME_NM"], r["MODEL_NAME_NM"], _year(r["YEAR"]))
            if key not in seen:
                seen.add(key)
                vehicles.append(VehicleRow(make=key[0], model=key[1], year=key[2]))
        comment = first["COMMENT_ETXT"].strip()
        makes = sorted({v.make for v in vehicles})
        recalls.append(Recall(
            recall_id=f"TC-{number}",
            publisher="TC",
            group="vehicles",
            title=f"Transport Canada recall {number} – {', '.join(makes)} ({first['SYSTEM_TYPE_ETXT']})",
            url=config.TC_RECALL_PAGE.format(number=number),
            organization="TC",
            category=first["CATEGORY_ETXT"],
            company=first["MANUFACTURER_NAME_NM"],
            brands=makes,
            issue=comment,
            system=first["SYSTEM_TYPE_ETXT"],
            vehicles=vehicles,
            published=(first["RECALL_DATE_DTE"] or "")[:10] or None,
            last_updated=max((_row_date(r) for r in group_rows), default=None) or None,
            raw_text=(f"Recall {number}. Manufacturer: {first['MANUFACTURER_NAME_NM']}. "
                      f"System: {first['SYSTEM_TYPE_ETXT']}. Notification: {first['NOTIFICATION_TYPE_ETXT']}. "
                      f"Units affected: {first['UNIT_AFFECTED_NBR']}. " + comment)[:12000],
        ))
    return recalls


def load_recalls(client: httpx.Client, since: date, today: date, log=print) -> list[Recall]:
    return to_recalls(fetch_rows(client, since, today, log))
