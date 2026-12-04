"""Long-lived state in data/state.json that carries over between runs (code only; agents never see it).

One file (review O4: it replaced state.json + seen.json + open_matches.json, which tracked "reported" twice):

    {"version": 2,
     "last_success": {source: "YYYY-MM-DD" | null},    # last complete download per source
     "known_items":  [item ids ever checked],
     "checked":      {recall_id: version},              # recall versions compared with every known item
     "summary_tries": {recall_id: n},                   # runs a summary-only recall has been matched
     "reported":     {"item|recall": entry},            # every match: written up (open or dismissed) or pending
     "worth_shown":  {recall_id: last_updated}}         # worth-knowing notes already shown

A reported entry is {item_id, recall_id, last_updated, written, dismissed, ...}: written=False means the
write-up failed and the next run redoes it (with the stored verdict, quote and reason); written=True holds the
headline, severity and link shown under "Still open" until dismissed. data/run.lock: one run at a time.
All writes go through write_atomic so a crash can't leave half a JSON file.
"""

from __future__ import annotations

import fcntl
import json
import os
from datetime import date

from . import config

# WHAT: data/state.json (see the module docstring), the files it replaced, and the one source name.
# WHY:  Old files are migrated once on first load (and kept as *.bak), so an upgrade loses no history.
STATE = config.DATA_DIR / "state.json"
OLD_SEEN = config.DATA_DIR / "seen.json"
OLD_OPEN = config.DATA_DIR / "open_matches.json"
SOURCE = "Health Canada / CFIA / Transport Canada"


# WHAT: An empty version-2 state.
# WHY:  The first run, and the base every older file is migrated into.
# WHO CALLS: load, _migrate.
def _empty() -> dict:
    return {
        "version": 2,
        "last_success": {},
        "known_items": [],
        "checked": {},
        "summary_tries": {},
        "reported": {},
        "worth_shown": {},
    }


# WHAT: Build a version-2 state from the version-1 files (state.json, seen.json, open_matches.json).
# WHY:  The old per-source dates collapse into the one source (the oldest date, so nothing is skipped);
#       reported-but-closed matches become dismissed entries, open ones stay open, pending ones stay pending.
#       seen.json files from the even older design ("pairs" key) carried no reported matches and are ignored.
# WHO CALLS: load, when state.json has no "version".
def _migrate(old_state: dict) -> dict:
    st = _empty()
    last = old_state.get("last_success")
    if isinstance(last, dict):
        days = list(last.values())
        last = None if not days or None in days else min(days)
    st["last_success"] = {SOURCE: last} if last else {}
    st["known_items"] = sorted(old_state.get("items", []))
    seen = json.loads(OLD_SEEN.read_text()) if OLD_SEEN.exists() else {}
    opened = json.loads(OLD_OPEN.read_text()) if OLD_OPEN.exists() else {}
    st["checked"] = dict(seen.get("recalls", {}))
    st["summary_tries"] = dict(seen.get("summary_tries", {}))
    st["worth_shown"] = dict(seen.get("worth", {}))
    for key, last_updated in seen.get("matched", {}).items():
        item_id, recall_id = key.split("|", 1)
        st["reported"][key] = {
            "item_id": item_id,
            "recall_id": recall_id,
            "last_updated": last_updated,
            "written": True,
            "dismissed": key not in opened,
        }
    for key, o in opened.items():
        st["reported"].setdefault(key, {"last_updated": None}).update({**o, "written": True, "dismissed": False})
    for key, p in seen.get("pending", {}).items():
        st["reported"][key] = {**p, "written": False, "dismissed": False}
    return st


# WHAT: Read state.json (migrating version-1 files on the first call and renaming them to *.bak).
# WHY:  The one reader of long-lived state; every other function here goes through it.
# WHO CALLS: everything in this module, pipeline.prepare / finish_matching / record / snapshot_open.
def load() -> dict:
    raw = json.loads(STATE.read_text()) if STATE.exists() else None
    if raw is not None and raw.get("version") == 2:
        return {**_empty(), **raw}
    if raw is None and not (OLD_SEEN.exists() or OLD_OPEN.exists()):
        return _empty()
    st = _migrate(raw or {})
    save(st)
    for old in (OLD_SEEN, OLD_OPEN):
        if old.exists():
            old.rename(old.with_name(old.name + ".bak"))
    return st


# WHAT: Write state.json atomically.
# WHY:  Written only at the end of a run (and by dismiss), so a crash mid-run leaves the previous state.
# WHO CALLS: load (after a migration), record_success, dismiss, pipeline.record.
def save(st: dict) -> None:
    write_atomic(STATE, json.dumps(st, indent=1, ensure_ascii=False))


# WHAT: The oldest last-success date over all sources, or None if a source has never fully succeeded.
# WHY:  Sets how far back the next download window reaches (main._since): a failed source's recalls are
#       downloaded again from its last good date. Recalls already checked are skipped by version, so a wide
#       window costs only cached downloads, not Claude usage.
# WHO CALLS: main._since.
def last_success() -> date | None:
    days = list(load()["last_success"].values())
    if not days or None in days:
        return None
    return min(date.fromisoformat(d) for d in days)


# WHAT: Item ids that have been checked on some earlier run whose matching finished.
# WHY:  A new item still has to be compared with the older recalls in its lookback
#       (pipeline.select_to_match); this set is how "new" is detected.
# WHO CALLS: pipeline.prepare.
def known_items() -> set[str]:
    return set(load()["known_items"])


# WHAT: After a run whose matching finished: add the run's items to the known set, and move each source
#       that downloaded completely to `day` (a failed source keeps its old date, or None).
# WHY:  Review B1: progress is saved per source. Item ids are unioned, so removing and re-adding an item
#       doesn't re-trigger a full check.
# WHO CALLS: main._finish, last of the state updates.
def record_success(day: date, item_ids: list[str], sources_ok: dict[str, bool]) -> None:
    st = load()
    for source, ok in sources_ok.items():
        if ok:
            st["last_success"][source] = day.isoformat()
        else:
            st["last_success"].setdefault(source, None)
    st["known_items"] = sorted(set(st["known_items"]) | set(item_ids))
    save(st)


# WHAT: Stable key for an (item, recall) pair.
# WHY:  Match ids ("m1") are numbered per run; item_id|recall_id is stable across runs.
# WHO CALLS: pipeline.finish_matching, record, snapshot_open.
def pair_key(item_id: str, recall_id: str) -> str:
    return f"{item_id}|{recall_id}"


# WHAT: Written-up, undismissed matches (the "Still open" list), as {"item|recall": entry}.
# WHY:  A recall doesn't stop mattering after one report: these show on every later report until dismissed.
# WHO CALLS: pipeline.snapshot_open, and tests.
def open_matches() -> dict[str, dict]:
    return {k: v for k, v in load()["reported"].items() if v.get("written") and not v.get("dismissed")}


# WHAT: Dismiss open matches for a recall (optionally only for one item); returns how many were dismissed.
# WHY:  `recallwatch dismiss`: the user has dealt with it. The entry is kept (dismissed), so the match isn't
#       reported again unless the recall is updated. Takes the run lock, so a dismiss can't be overwritten
#       by a run that is saving state at the same moment (review L3).
# WHO CALLS: main.main for `recallwatch dismiss RECALL_ID [ITEM_ID]`.
def dismiss(recall_id: str, item_id: str | None = None) -> int:
    with RunLock():
        st = load()
        n = 0
        for v in st["reported"].values():
            if (
                v.get("written")
                and not v.get("dismissed")
                and v["recall_id"] == recall_id
                and (item_id is None or v["item_id"] == item_id)
            ):
                v["dismissed"] = True
                n += 1
        save(st)
        return n


# WHAT: Write a file atomically: write a temp file next to it, then rename it over the target.
# WHY:  A crash or Ctrl-C mid-write must not leave half a JSON file, which would crash every later run.
#       A rename within one folder is atomic on macOS and Linux. Creates the parent folder on first use.
# WHO CALLS: save, receipts (items, index, hash cache), watchlist.append_item.
def write_atomic(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# WHAT: data/run.lock, held with flock for the whole of `recallwatch run` (and for a dismiss).
# WHY:  Two overlapping runs (e.g. a scheduled run and a manual one) would race on state.json.
LOCK = config.DATA_DIR / "run.lock"


# WHAT: Context manager holding an exclusive, non-blocking flock on data/run.lock; exits with a message if
#       another process holds it. The file stays (only the lock is released).
# WHY:  Review O8/L4: the OS drops a flock when the process dies, so there is no stale-lock or PID-reuse
#       logic to get wrong (it replaced a PID file, where an empty file locked everyone out: B4).
# WHO CALLS: main.main around cmd_run, and dismiss.
class RunLock:
    def __enter__(self):
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(LOCK, "a+")
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file.close()
            raise SystemExit("Another recallwatch run is in progress; try again when it has finished.") from None
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))  # for a person looking at the file; not used by the lock
        self.file.flush()
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()
        return False
