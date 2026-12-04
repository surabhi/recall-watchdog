"""Transport Canada Vehicle Recalls Database (open data CSVs) -> schemas.Recall (code only, no agents).

The daily file covers recalls updated in the last 60 days. The monthly full file
(~200 MB) is streamed only when the window reaches further back (first run or a new item), and its
in-window rows are cached per month. Rows (recall x make x model x year) are grouped into one Recall per
recall number. Child seats and tires come from sources/hc.py instead. Entry: load_recalls.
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

# WHAT: The CSV columns kept (English text only).
# WHY:  The files are wide and large; keeping only these makes the cached rows much smaller.
FIELDS_NEEDED = (
    "RECALL_NUMBER_NUM", "YEAR", "CATEGORY_ETXT", "MAKE_NAME_NM", "MODEL_NAME_NM",
    "SYSTEM_TYPE_ETXT", "NOTIFICATION_TYPE_ETXT", "COMMENT_ETXT", "RECALL_DATE_DTE",
    "LAST_UPDATE_DATE", "MANUFACTURER_NAME_NM", "UNIT_AFFECTED_NBR",
)


# WHAT: A row's effective date: the later of last-update and recall date (both ISO, so string max works).
# WHY:  Windows are selected by "updated since", so updated old recalls are caught too.
# WHO CALLS: _filter_rows (window), fetch_rows (re-filter cached rows), to_recalls (last_updated).
def _row_date(row: dict) -> str:
    return max(row.get("LAST_UPDATE_DATE") or "", row.get("RECALL_DATE_DTE") or "")[:10]


# WHAT: Parse CSV lines and yield the rows in the window, with only the needed fields.
# WHY:  The one row filter shared by the HTTP stream and by tests that parse the saved sample file.
#       A generator, so the 200 MB file is filtered row by row without being held in memory.
# WHO CALLS: _stream_rows (HTTP) and rows_from_csv_text (in-memory text).
def _filter_rows(lines, since: date):
    for row in csv.DictReader(lines):
        if _row_date(row) >= since.isoformat():
            yield {k: row.get(k, "") for k in FIELDS_NEEDED}


# WHAT: Stream a CSV over HTTP and yield the rows in the window. The BOM is stripped from the first line,
#       and newlines are re-added so quoted multi-line fields parse.
# WHY:  The full file is about 200 MB; streaming avoids holding it in memory.
# WHO CALLS: fetch_rows, for the daily file and (when needed) the full monthly file.
def _stream_rows(client: httpx.Client, url: str, since: date):
    with client.stream("GET", url, timeout=600) as resp:
        resp.raise_for_status()
        # WHAT: The response's lines, BOM-stripped and newline-terminated.
        # WHY:  csv.DictReader needs the newlines to rebuild quoted multi-line fields.
        # WHO CALLS: _filter_rows, via the yield from below.
        def lines():
            for n, line in enumerate(resp.iter_lines()):
                yield (line.lstrip("\ufeff") if n == 0 else line) + "\n"  # keep newlines inside quoted fields
        yield from _filter_rows(lines(), since)


# WHAT: How far back the cached full-file rows reach.
# WHY:  Covers the 90-day first-run window plus slack, so any window started this month is served from one
#       cache file.
FULL_CACHE_DAYS = 120


# WHAT: Rows from the 60-day daily file; when the window goes back further than that (first run or new
#       items), also the full monthly file's rows in the window. The full file is downloaded once per month
#       (it's published monthly) and cached as tc_full_<YYYY-MM>.json with rows from the last 120 days;
#       older cache files are deleted.
# WHY:  The daily file is small and current; the full file (~200 MB) is needed only for days 61-90. A cache
#       keyed by month, not by start date, means adding receipt items on different days doesn't download
#       200 MB each time. The check uses 58 days, a little inside the daily file's 60.
# WHO CALLS: load_recalls.
def fetch_rows(client: httpx.Client, since: date, today: date, log=print) -> list[dict]:
    rows = list(_stream_rows(client, config.TC_60DAY_URL, since))
    if since < today - timedelta(days=58):
        cache = config.CACHE_DIR / f"tc_full_{today:%Y-%m}.json"
        cached = json.loads(cache.read_text()) if cache.exists() else None
        if not (isinstance(cached, dict) and cached.get("since", "9999") <= since.isoformat()):
            floor = min(since, today - timedelta(days=FULL_CACHE_DAYS))
            log("  Transport Canada: streaming the full monthly file (~200 MB, once a month)…")
            cached = {"since": floor.isoformat(), "rows": list(_stream_rows(client, config.TC_FULL_URL, floor))}
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(cached))
            for old in config.CACHE_DIR.glob("tc_full_*.json"):
                if old != cache:
                    old.unlink()
        rows += [r for r in cached["rows"] if _row_date(r) >= since.isoformat()]
    return rows


# WHAT: Parse CSV text already in memory (used by tests on tests/fixtures/tc_sample.csv).
# WHY:  Lets tests exercise the real row filter without HTTP.
# WHO CALLS: no production caller; used only by the tests (kept as the HTTP-free entry to _filter_rows).
def rows_from_csv_text(text: str, since: date) -> list[dict]:
    return list(_filter_rows(io.StringIO(text), since))


# WHAT: "2022.0" -> 2022; blank or bad values -> None.
# WHY:  The CSV stores years as floats.
# WHO CALLS: to_recalls, for each row's YEAR.
def _year(value: str) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


# WHAT: Group rows (one per recall x make x model x year) into one Recall per recall number, with
#       de-duplicated vehicle rows. Text fields come from the first row; last_updated is the latest row date.
# WHY:  The agents judge recalls, not CSV rows: one Recall lists all the vehicles it affects.
#       The title is built by code (number, makes, system) because the CSV has no title; raw_text gathers
#       the fields the fact checker and evidence check need.
# WHO CALLS: load_recalls.
def to_recalls(rows: list[dict], urls: dict[str, str] | None = None) -> list[Recall]:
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
            url=(urls or {}).get(number) or config.TC_RECALL_PAGE.format(number=number),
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


# WHAT: Source entry point: fetch, then normalize. `urls` maps recall number -> official page (from the
#       Health Canada index); recalls without one link to the Transport Canada database page.
# WHY:  Called by pipeline.prepare inside its own try/except, so a Transport Canada failure is reported
#       on its own.
# WHO CALLS: pipeline.prepare, with the url map from sources.hc.tc_recall_urls.
def load_recalls(client: httpx.Client, since: date, today: date, log=print,
                 urls: dict[str, str] | None = None) -> list[Recall]:
    return to_recalls(fetch_rows(client, since, today, log), urls)
