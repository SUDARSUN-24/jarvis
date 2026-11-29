"""Instant answers for simple, unambiguous commands, without asking Gemini.

They're faster (no network round trip) and save the free Gemini quota for the hard stuff.
Anything this doesn't clearly recognise goes to the brain as normal.
"""
from __future__ import annotations

import re
from datetime import datetime

from .tools import apps, reminders, system, weather

_FILLER = re.compile(r"\b(please|pls|plz|can you|could you|would you|for me|jarvis|hey|yo|bro|"
                     r"real quick|right now|now)\b", re.I)


def _clean(text: str) -> str:
    t = _FILLER.sub(" ", text.lower())
    t = re.sub(r"[^\w\s%:+'-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _open(t: str) -> str | None:
    m = re.fullmatch(r"(?:open|launch|start|run|play)(?: up)?(?: the| my)? (.+?)(?: app| game)?", t)
    if not m or re.search(r"\b(and|then|search|website|site|on youtube|tab|file|folder)\b|\.", m.group(1)):
        return None
    app, _ = apps.match_app(m.group(1), apps.INDEX.apps())
    if app is None:
        return None  # not an installed app: maybe a website; let the brain decide
    app.launch()
    return f"Opening {app.name}."


def _close(t: str) -> str | None:
    m = re.fullmatch(r"(?:close|quit|exit|kill)(?: the| my)? (.+?)(?: app| game| window)?", t)
    if not m or m.group(1) in ("laptop", "computer", "pc", "it", "this", "that", "everything"):
        return None
    result = apps.close_app(m.group(1))
    return None if result.startswith("Nothing called") else "Closed it."


def _volume(t: str) -> str | None:
    if t in ("mute", "unmute", "mute the sound", "unmute the sound"):
        system.set_volume("mute")
        return "Done."
    m = re.fullmatch(r"(?:set |turn )?(?:the )?(?:volume|sound)(?: to| at)? (\d{1,3})(?: ?%| percent)?", t)
    if m:
        return system.set_volume(m.group(1))
    if re.fullmatch(r"(?:turn (?:it|the volume|the sound) |volume |sound )(up|down)|(louder|quieter)", t):
        system.set_volume("up" if ("up" in t or "louder" in t) else "down")
        return "Done."
    return None


def _brightness(t: str) -> str | None:
    m = re.fullmatch(r"(?:set |turn )?(?:the )?(?:screen )?brightness(?: to| at)? (\d{1,3})(?: ?%| percent)?", t)
    return system.set_brightness(int(m.group(1))) if m else None


def _media(t: str) -> str | None:
    table = {"pause": "pause", "pause the music": "pause", "pause music": "pause", "resume": "play",
             "play music": "play", "resume the music": "play", "next song": "next", "skip": "next",
             "skip this song": "next", "skip song": "next", "next track": "next",
             "previous song": "previous", "last song": "previous", "previous track": "previous"}
    action = table.get(t)
    if not action:
        return None
    system.media_control(action)
    return "Done."


def _power(t: str) -> str | None:
    if re.fullmatch(r"lock(?: the| my)?(?: laptop| computer| pc| screen)?", t):
        return system.power("lock")
    if re.fullmatch(r"(?:go to sleep|sleep|put (?:the |my )?(?:laptop|computer|pc) to sleep|"
                    r"close (?:the |my )?(?:laptop|computer|pc))", t):
        return system.power("sleep")
    return None


def _time(t: str) -> str | None:
    now = datetime.now()
    if re.fullmatch(r"(?:what time is it|what's the time|whats the time|time|the time|"
                    r"tell me the time|what is the time)", t):
        return f"It's {now:%I:%M %p}.".replace(" 0", " ")
    if re.fullmatch(r"(?:what's the date|whats the date|what is the date|what day is it|"
                    r"what's today's date|today's date|what's today)", t):
        return f"It's {now:%A, %d %B}.".replace(" 0", " ")
    return None


def _battery(t: str) -> str | None:
    if not re.fullmatch(r"(?:how much |what's (?:my |the )?|whats (?:my |the )?)?battery"
                        r"(?: level| percentage| left)?(?: have i got| do i have| left)?", t):
        return None
    import psutil

    b = psutil.sensors_battery()
    if b is None:
        return "I can't read the battery on this computer."
    state = "and charging" if b.power_plugged else "on battery"
    return f"You're at {b.percent:.0f} percent, {state}."


def _timer(t: str) -> str | None:
    m = re.fullmatch(r"(?:set )?(?:a )?timer (?:for )?(\d+|a|an|one) ?(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
    if not m:
        return None
    n = "1" if m.group(1) in ("a", "an", "one") else m.group(1)
    unit = {"s": "seconds", "m": "minutes", "h": "hours"}[m.group(2)[0]]
    result = reminders.set_reminder("Your timer is done", f"in {n} {unit}")
    return f"Timer set for {n} {unit if n != '1' else unit[:-1]}." if "set for" in result else None


def _weather(t: str) -> str | None:
    m = re.fullmatch(r"(?:what's |whats |what is |how's |hows )?(?:the )?weather (?:like )?(?:in|for|at) "
                     r"([a-z][a-z .'-]+?)(?: today)?", t)
    if not m:
        return None
    report = weather.get_weather(m.group(1))
    first = report.splitlines()[0]
    hit = re.search(r"^(.+?) now \(.+?\): (-?\d+)°C, feels like (-?\d+)°C, ([^,]+)", first)
    if not hit:
        return None
    place, temp, feels, sky = hit.groups()
    city = place.split(",")[0]
    extra = f", feels like {feels}" if abs(int(feels) - int(temp)) >= 3 else ""
    return f"In {city} it's {temp} degrees and {sky}{extra}."


HANDLERS = (_time, _battery, _volume, _brightness, _media, _power, _timer, _weather, _close, _open)


def handle(text: str) -> str | None:
    """A spoken reply if this was a simple command we've already done, else None."""
    t = _clean(text)
    if not t or len(t.split()) > 9:
        return None
    for h in HANDLERS:
        try:
            reply = h(t)
        except Exception:
            reply = None
        if reply:
            return reply
    return None
