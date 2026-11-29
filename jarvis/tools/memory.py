"""Things the user asks Jarvis to remember (likes, names, habits), used to personalise advice."""
from __future__ import annotations

import json

from ..settings import DATA

PATH = DATA / "memory.json"


def load_notes() -> list[str]:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(notes: list[str]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")


def remember(note: str) -> str:
    """Save a fact about the user for later, e.g. "favourite game is Valorant",
    "studies at Siam University", "likes lo-fi music while coding".

    Args:
        note: The fact, as a short sentence.
    """
    notes = load_notes()
    if note not in notes:
        notes.append(note)
        _save(notes[-200:])
    return f"I'll remember: {note}"


def forget(note: str) -> str:
    """Forget saved facts that contain these words ("everything" forgets all).

    Args:
        note: Words from the fact to forget, or "everything".
    """
    notes = load_notes()
    if note.lower() == "everything":
        _save([])
        return f"Forgot all {len(notes)} things."
    keep = [n for n in notes if note.lower() not in n.lower()]
    _save(keep)
    return f"Forgot {len(notes) - len(keep)} thing(s)."


# ---------- past conversations ----------

LOG = DATA / "conversations.jsonl"  # every exchange, kept for recall


def log_exchange(user: str, reply: str, source: str = "", tools: list[str] | None = None,
                 path=None) -> None:
    from datetime import datetime

    path = path or LOG
    entry = {"t": datetime.now().astimezone().isoformat(timespec="seconds"), "source": source,
             "user": user, "reply": reply, "tools": (tools or [])[:8]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_log(path=None) -> list[dict]:
    try:
        lines = (path or LOG).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-5000:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def recall_conversation(search: str = "", days: int = 30) -> str:
    """Look up what the user and you said in earlier conversations (they're saved on the
    laptop). Use it when the user refers to something from before ("what did I ask you
    yesterday", "that site you told me about", "what was that game again") that isn't in
    the recent messages.

    Args:
        search: Words to look for; empty = the most recent exchanges.
        days: How far back to look.
    """
    from datetime import datetime, timedelta

    since = datetime.now().astimezone() - timedelta(days=max(1, days))
    words = [w for w in search.lower().split() if len(w) > 2]
    hits = []
    for e in read_log():
        try:
            if datetime.fromisoformat(e["t"]) < since:
                continue
        except (KeyError, ValueError):
            continue
        text = (e.get("user", "") + " " + e.get("reply", "") + " " + " ".join(e.get("tools", []))).lower()
        score = sum(w in text for w in words) if words else 1
        if score:
            hits.append((score, e))
    if not hits:
        return f"Nothing about {search!r} in the last {days} days." if search else "No past conversations saved yet."
    best = sorted(hits, key=lambda h: (h[0], h[1]["t"]), reverse=True)[:12]
    best.sort(key=lambda h: h[1]["t"])
    return "\n".join(f"[{e['t'][:16].replace('T', ' ')}] user: {e['user'][:300]} | you: {e['reply'][:300]}"
                     for _, e in best)
