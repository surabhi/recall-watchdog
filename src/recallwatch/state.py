"""Long-lived state in data/ that carries over between runs (code only; agents never see these files).

state.json: last successful run date and every item id ever checked (drives the download window).
seen.json: recall versions already checked, matches already reported, worth-knowing notes already shown.
open_matches.json: reported, undismissed matches shown under "Still open". run.lock: one run at a time.
All writes go through write_atomic so a crash can't leave half a JSON file.
"""

from __future__ import annotations

import json
import os
from datetime import date

from . import config

# WHAT: data/state.json = {"last_success": date, "items": [item ids ever checked]}.
# WHY:  Lets each run download only the window since the last successful run (minus an overlap),
#       and gives new watchlist items a full first-run window.
STATE = config.DATA_DIR / "state.json"
# WHAT: data/seen.json = {"recalls": {recall_id: last_updated}  (versions already checked by the matcher),
#                         "matched": {"item|recall": last_updated} (matches already reported),
#                         "worth":   {recall_id: last_updated}}    (worth-knowing notes already shown).
# WHY:  Weekly runs send the matcher only new or updated recalls and don't repeat reported matches, so
#       steady-state runs cost little or no Claude usage. Reported matches stay visible through
#       open_matches.json (below) until dismissed. The "pairs" key from the old code-prefilter design
#       is ignored: those were candidate pairs, not reported matches.
SEEN = config.DATA_DIR / "seen.json"


# WHAT: Date of the last run where every source downloaded successfully (None on first run).
# WHY:  Start of the next download window; a failed run doesn't advance it, so nothing is skipped.
# WHO CALLS: main._since, when no --since is given.
def last_success() -> date | None:
    if STATE.exists():
        value = json.loads(STATE.read_text()).get("last_success")
        return date.fromisoformat(value) if value else None
    return None


# WHAT: Item ids that have been checked on some earlier successful run.
# WHY:  A newly added item has never been compared with older recalls, so it needs the full 90-day
#       window and the full catalog; this set is how "new" is detected.
# WHO CALLS: main._since (window start), pipeline.prepare (via select_to_match: all recalls or only new
#       ones), and record_success (to extend the set).
def known_items() -> set[str]:
    if STATE.exists():
        return set(json.loads(STATE.read_text()).get("items", []))
    return set()


# WHAT: Record a successful run date and the items it covered.
# WHY:  Called only when all sources succeeded, so a failed source's window is re-checked next run.
#       Item ids are unioned (never replaced), so removing and re-adding an item doesn't re-trigger a
#       90-day check.
# WHO CALLS: main._finish, last of the state updates for a complete run.
def record_success(day: date, item_ids: list[str]) -> None:
    items = sorted(known_items() | set(item_ids))
    write_atomic(STATE, json.dumps({"last_success": day.isoformat(), "items": items}))


# WHAT: Read seen.json, filling in any missing keys (first run, or a file from the old design).
# WHY:  Skips recall versions and matches already handled; filling defaults means callers never have to
#       guard against a missing key.
# WHO CALLS: pipeline.prepare (which recalls to match), pipeline.finish_matching (drop already-reported
#       matches, already-shown worth-knowing recalls), pipeline.record_seen (to update it).
def load_seen() -> dict:
    seen = json.loads(SEEN.read_text()) if SEEN.exists() else {}
    for key in ("recalls", "matched", "worth"):
        seen.setdefault(key, {})
    return seen


# WHAT: Persist seen.json.
# WHY:  Written once per complete run, never mid-run, so a crash leaves the previous state intact.
# WHO CALLS: pipeline.record_seen.
def save_seen(seen: dict) -> None:
    write_atomic(SEEN, json.dumps(seen, indent=1))


# WHAT: Stable key for an (item, recall) pair in seen.json.
# WHY:  pair_ids ("food-3") are numbered per run; item_id|recall_id is stable across runs, and is also
#       the key of open_matches.json, so "reported" and "still open" refer to the same pair.
# WHO CALLS: pipeline.finish_matching, record_seen, snapshot_open, record_open.
def pair_key(item_id: str, recall_id: str) -> str:
    return f"{item_id}|{recall_id}"


# WHAT: data/open_matches.json = {"item|recall": {item_id, recall_id, item_label, headline, severity, url,
#       recall_title, first_reported, last_reported}}: every match that has been reported and not dismissed.
# WHY:  A recall doesn't stop mattering after one report. Open matches are shown under "Still open" on
#       every later report (no Claude usage) until the user runs `recallwatch dismiss`.
OPEN = config.DATA_DIR / "open_matches.json"


# WHAT: Read open_matches.json as {"item|recall": entry}; {} when it doesn't exist yet.
# WHY:  The one reader for the "Still open" list, so every caller sees the same shape.
# WHO CALLS: pipeline.snapshot_open, pipeline.record_open, dismiss, and main.main for `recallwatch open`.
def load_open() -> dict[str, dict]:
    return json.loads(OPEN.read_text()) if OPEN.exists() else {}


# WHAT: Write open_matches.json atomically (non-ASCII kept readable).
# WHY:  The user may open this file; a torn write would break every later run and `recallwatch open`.
# WHO CALLS: pipeline.record_open (after a complete run) and dismiss.
def save_open(open_matches: dict[str, dict]) -> None:
    write_atomic(OPEN, json.dumps(open_matches, indent=1, ensure_ascii=False))


# WHAT: Remove open matches for a recall (optionally only for one item); returns how many were removed.
# WHY:  `recallwatch dismiss` — the user has dealt with it (checked the label, got a refund, threw it out).
#       seen.json still records the match, so it comes back only if the recall is updated.
# WHO CALLS: main.main for `recallwatch dismiss RECALL_ID [ITEM_ID]` (outside the run lock, see L3).
def dismiss(recall_id: str, item_id: str | None = None) -> int:
    open_matches = load_open()
    keep = {k: v for k, v in open_matches.items()
            if not (v["recall_id"] == recall_id and (item_id is None or v["item_id"] == item_id))}
    save_open(keep)
    return len(open_matches) - len(keep)


# WHAT: Write a file atomically: write a temp file next to it, then rename it over the target.
# WHY:  A crash or Ctrl-C mid-write must not leave half a JSON file, which would crash every later run.
#       A rename within one folder is atomic on macOS and Linux. Creates the parent folder on first use.
# WHO CALLS: record_success, save_seen, save_open, receipts.save (receipt items), watchlist.append_item.
def write_atomic(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# WHAT: data/run.lock: held (with this process's id) for the whole of `recallwatch run`.
# WHY:  Two overlapping runs (e.g. a scheduled run and a manual one) would race on seen.json, state.json
#       and open_matches.json. A lock left behind by a crashed run is detected (its process is gone) and
#       taken over.
LOCK = config.DATA_DIR / "run.lock"


# WHAT: Context manager that holds data/run.lock (O_CREAT|O_EXCL, containing our pid) for the block and
#       deletes it on exit. A lock whose pid is no longer running is treated as stale and replaced.
# WHY:  Exclusive create is the portable "only one of us" primitive; storing the pid lets a crashed run's
#       lock be recovered without asking the user to delete it.
# WHO CALLS: main.main, around cmd_run (only `run` takes it; list/add/open/dismiss don't).
# REVIEW(L4)/(U7): fcntl.flock would be shorter and is released by the OS on crash (no stale-lock or
#       PID-reuse handling needed).
class RunLock:
    # WHAT: Take the lock, replacing a stale one; exit with a message if another live run holds it.
    # WHY:  See the class comment. The loop retries after removing a stale lock.
    # WHO CALLS: the `with state.RunLock():` statement in main.main.
    def __enter__(self):
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    pid = int(LOCK.read_text().strip() or 0)
                    os.kill(pid, 0)            # raises if that process no longer exists
                except (ValueError, ProcessLookupError, FileNotFoundError):
                    LOCK.unlink(missing_ok=True)   # stale lock from a crashed run
                    continue
                except PermissionError:
                    pass                       # the process exists but belongs to someone else
                raise SystemExit(f"Another recallwatch run is in progress (process {pid}). "
                                 f"If it isn't, delete {LOCK}.")
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return self

    # WHAT: Release the lock; never swallows an exception (returns False).
    # WHY:  Runs on success, error or Ctrl-C, so a normal exit never leaves a lock behind.
    # WHO CALLS: the `with` statement in main.main, when cmd_run returns or raises.
    def __exit__(self, *exc):
        LOCK.unlink(missing_ok=True)
        return False
