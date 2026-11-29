"""Reminders and timers, saved to data/reminders.json so they survive a restart."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from ..settings import DATA

log = logging.getLogger("jarvis.reminders")


class ReminderStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, message: str, due: datetime, repeat: str = "none") -> dict:
        item = {"id": uuid.uuid4().hex[:6], "message": message,
                "due": due.isoformat(timespec="seconds"), "repeat": repeat}
        with self._lock:
            items = self.load()
            items.append(item)
            self.save(items)
        return item

    def pending(self) -> list[dict]:
        return sorted(self.load(), key=lambda r: r["due"])

    def cancel(self, query: str) -> list[dict]:
        q = query.lower().strip()
        with self._lock:
            items = self.load()
            gone = [r for r in items if q == "all" or q == r["id"] or q in r["message"].lower()]
            self.save([r for r in items if r not in gone])
        return gone

    def pop_due(self, now: datetime) -> list[dict]:
        """Reminders that are due; repeating ones are moved to their next time."""
        with self._lock:
            items = self.load()
            due, keep = [], []
            for r in items:
                when = datetime.fromisoformat(r["due"])
                if when <= now:
                    due.append(r)
                    step = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1),
                            "hourly": timedelta(hours=1)}.get(r.get("repeat", "none"))
                    if step:
                        while when <= now:
                            when += step
                        keep.append({**r, "due": when.isoformat(timespec="seconds")})
                else:
                    keep.append(r)
            if due:
                self.save(keep)
        return due


STORE = ReminderStore(DATA / "reminders.json")


def parse_when(when: str, now: datetime | None = None) -> datetime:
    """Accepts an ISO time (2026-11-29T18:30) or a delay like "in 10 minutes"."""
    now = now or datetime.now()
    w = when.strip().lower()
    if w.startswith("in "):
        parts = w[3:].split()
        n = float(parts[0]) if parts[0].replace(".", "", 1).isdigit() else (1 if parts[0] in ("a", "an") else None)
        unit = parts[1] if len(parts) > 1 else ""
        if n is not None:
            for key, delta in (("sec", timedelta(seconds=1)), ("min", timedelta(minutes=1)),
                               ("hour", timedelta(hours=1)), ("hr", timedelta(hours=1)),
                               ("day", timedelta(days=1)), ("week", timedelta(weeks=1))):
                if unit.startswith(key):
                    return now + delta * n
    dt = datetime.fromisoformat(when.strip())
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def set_reminder(message: str, when: str, repeat: str = "none") -> str:
    """Set a reminder or timer. Jarvis says it out loud and shows a notification.

    Args:
        message: What to remind about, e.g. "take the pizza out", "call mum".
        when: The local time as ISO 8601 (work it out from the current time, e.g.
            2026-11-29T18:30:00), or a delay like "in 10 minutes".
        repeat: none, hourly, daily or weekly.
    """
    try:
        due = parse_when(when)
    except ValueError:
        return f"I couldn't understand the time {when!r}. Use ISO format like 2026-11-29T18:30:00."
    if due < datetime.now() - timedelta(seconds=30):
        return f"{due:%Y-%m-%d %H:%M} is in the past. Pick a future time."
    if repeat not in ("none", "hourly", "daily", "weekly"):
        repeat = "none"
    item = STORE.add(message, due, repeat)
    again = "" if repeat == "none" else f", repeating {repeat}"
    return f"Reminder {item['id']} set for {due:%A %d %B at %H:%M}{again}: {message}"


def list_reminders() -> str:
    """List the reminders that are still to come."""
    items = STORE.pending()
    if not items:
        return "No reminders set."
    return "\n".join(f"{r['id']}: {datetime.fromisoformat(r['due']):%a %d %b %H:%M} - {r['message']}"
                     + ("" if r.get("repeat", "none") == "none" else f" (repeats {r['repeat']})")
                     for r in items)


def cancel_reminder(which: str) -> str:
    """Cancel reminders.

    Args:
        which: The reminder id, words from its message, or "all".
    """
    gone = STORE.cancel(which)
    if not gone:
        return f"No reminder matched {which!r}."
    return "Cancelled: " + "; ".join(r["message"] for r in gone)


class ReminderWatcher(threading.Thread):
    """Checks every few seconds and calls on_due(message) for each reminder that's due."""

    def __init__(self, on_due, store: ReminderStore = STORE, interval: float = 5):
        super().__init__(daemon=True, name="reminders")
        self.on_due, self.store, self.interval = on_due, store, interval

    def run(self):
        while True:
            try:
                for r in self.store.pop_due(datetime.now()):
                    self.on_due(r["message"])
            except Exception as e:
                log.error("reminder check failed: %s", e)
            time.sleep(self.interval)
