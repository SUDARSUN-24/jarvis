"""Seeing the screen (via Gemini vision) and using the mouse and keyboard."""
from __future__ import annotations

import io
import json
import logging
import time

from ..context import ctx

log = logging.getLogger("jarvis.screen")

MAX_SIDE = 1600
_last: dict = {}  # the last screenshot's monitor geometry


def screenshot(max_side: int = MAX_SIDE, quality: int = 85) -> tuple[bytes, dict]:
    """JPEG bytes of the primary screen, and its geometry in physical pixels."""
    import mss
    from PIL import Image

    with getattr(mss, "MSS", mss.mss)() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    geo = {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}
    _last.update(geo)
    return buf.getvalue(), geo


def _vision(prompt: str, image: bytes, json_mode: bool = False) -> str:
    from google.genai import types

    if ctx.gemini is None:
        raise RuntimeError("Gemini isn't set up (no API key), so I can't see the screen.")
    cfg = types.GenerateContentConfig(response_mime_type="application/json") if json_mode else None
    parts = [types.Part.from_bytes(data=image, mime_type="image/jpeg"), prompt]
    resp = ctx.gemini.generate(parts, cfg)
    return (resp.text or "").strip()


def look_at_screen(question: str = "Describe what's on the screen.") -> str:
    """Take a screenshot and look at it. Use whenever the user mentions the screen, "this",
    "that", an error, a page or a game they're looking at, or wants advice on what's open.

    Args:
        question: What to find out, e.g. "what error is shown?", "summarise this article",
            "which of these laptops is the best deal?".
    """
    image, _ = screenshot()
    prompt = (
        "This is a screenshot of the user's Windows laptop. Ignore the small 'Jarvis' HUD panel "
        "if you see it. Answer precisely, reading any important text exactly. Question: " + question
    )
    return _vision(prompt, image)


def locate(target: str) -> dict:
    """Ask Gemini where an element is. Returns {found, x, y, label} in screen pixels."""
    image, geo = screenshot()
    prompt = (
        f'Find this on the screenshot: "{target}". Reply with JSON only: '
        '{"found": true, "point": [y, x], "label": "short name of the element"} where y and x '
        "are the centre of the element, normalised 0-1000 to the image height and width. "
        'If it is not visible reply {"found": false, "label": "what you see instead"}.'
    )
    data = parse_point(_vision(prompt, image, json_mode=True))
    if data.get("found"):
        y, x = data["point"]
        data["x"] = geo["left"] + round(x / 1000 * geo["width"])
        data["y"] = geo["top"] + round(y / 1000 * geo["height"])
    return data


def parse_point(text: str) -> dict:
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return {"found": False, "label": "couldn't read the vision answer"}
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        return {"found": False, "label": "couldn't read the vision answer"}
    pt = data.get("point")
    if data.get("found") and not (isinstance(pt, list) and len(pt) == 2):
        return {"found": False, "label": data.get("label", "no point given")}
    return data


def click_on(target: str, button: str = "left", double_click: bool = False) -> str:
    """Click something on the screen by describing it. Takes a fresh screenshot to find it.

    Args:
        target: What to click, e.g. "the blue Sign in button", "the search box",
            "the second YouTube video", "the X that closes the popup".
        button: left or right.
        double_click: Double-click (e.g. to open a desktop icon).
    """
    import pyautogui

    spot = locate(target)
    if not spot.get("found"):
        return f"I couldn't find {target} on the screen. I see: {spot.get('label', 'nothing like it')}."
    x, y = spot["x"], spot["y"]
    pyautogui.moveTo(x, y, duration=0.25)  # show the user where it will click
    label = spot.get("label") or target
    if not ctx.ask_permission("input", f"Click {label}?", f"Mouse is on it at ({x}, {y})."):
        return "The user said no, so I didn't click."
    pyautogui.click(x, y, clicks=2 if double_click else 1, button=button)
    return f"Clicked {label} at ({x}, {y})."


def type_text(text: str, press_enter: bool = False) -> str:
    """Type text into whatever has focus right now (click the box first if needed).

    Args:
        text: Exactly what to type. Any language and emoji work.
        press_enter: Press Enter afterwards (e.g. to send or search).
    """
    import pyautogui
    import pyperclip

    preview = text if len(text) <= 80 else text[:77] + "..."
    if not ctx.ask_permission("input", f"Type: {preview}?" + (" Then press Enter." if press_enter else ""), text):
        return "The user said no, so I didn't type anything."
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)  # pasting handles every language; typing key-by-key doesn't
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.3)
    if press_enter:
        pyautogui.press("enter")
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass
    return "Typed it" + (" and pressed Enter." if press_enter else ".")


KEY_NAMES = {"control": "ctrl", "windows": "win", "window": "win", "escape": "esc",
             "return": "enter", "del": "delete", "page down": "pagedown", "page up": "pageup",
             "spacebar": "space", "cmd": "win", "super": "win", "option": "alt"}


def normalise_keys(keys: str) -> list[str]:
    parts = [p.strip().lower() for p in keys.replace(" + ", "+").split("+") if p.strip()]
    return [KEY_NAMES.get(p, p) for p in parts]


def press_keys(keys: str, times: int = 1) -> str:
    """Press a key or a shortcut, e.g. "enter", "ctrl+t", "alt+tab", "win+d", "f5", "space".

    Args:
        keys: The key or keys joined with +.
        times: How many times to press it.
    """
    import pyautogui

    combo = normalise_keys(keys)
    bad = [k for k in combo if k not in pyautogui.KEYBOARD_KEYS]
    if bad:
        return f"Unknown key(s): {', '.join(bad)}."
    if not ctx.ask_permission("input", f"Press {'+'.join(combo)}" + (f" {times} times?" if times > 1 else "?")):
        return "The user said no."
    for _ in range(max(1, min(times, 50))):
        pyautogui.hotkey(*combo)
        time.sleep(0.05)
    return f"Pressed {'+'.join(combo)}" + (f" {times} times." if times > 1 else ".")


_watch = {"stop": None, "goal": ""}


def watch_screen(goal: str, check_every_seconds: int = 20, max_minutes: int = 15) -> str:
    """Keep an eye on the screen in the background and speak up when something happens,
    e.g. "the download finishes", "the match starts", "a new message arrives in Discord",
    "the render reaches 100%". Only one watch runs at a time.

    Args:
        goal: What to wait for, in plain words.
        check_every_seconds: How often to look, 10-120.
        max_minutes: Give up after this long, 1-60.
    """
    import threading

    if ctx.gemini is None:
        return "I need the Gemini key to watch the screen."
    if _watch["stop"] is not None:
        _watch["stop"].set()
    stop = threading.Event()
    _watch.update(stop=stop, goal=goal)
    every = max(10, min(int(check_every_seconds), 120))
    deadline = time.time() + max(1, min(int(max_minutes), 60)) * 60
    prompt = (f'Look at this screenshot. Has this happened yet: "{goal}"? Reply with JSON only: '
              '{"happened": true or false, "note": "one short sentence about what you see"}')

    def loop():
        while not stop.wait(every):
            if time.time() > deadline:
                ctx.announce(f"I stopped watching for {goal}; it didn't happen in time.")
                break
            try:
                image, _ = screenshot()
                data = json.loads(_vision(prompt, image, json_mode=True).strip("` \njson"))
            except Exception as e:
                log.warning("screen watch check failed: %s", e)
                continue
            if isinstance(data, dict) and data.get("happened"):
                ctx.announce(f"Heads up: {goal}. {data.get('note', '')}".strip())
                break
        if _watch["stop"] is stop:
            _watch.update(stop=None, goal="")

    threading.Thread(target=loop, daemon=True, name="screen-watch").start()
    return f"Watching the screen for: {goal} (every {every}s, up to {max_minutes} min)."


def stop_watching() -> str:
    """Stop watching the screen."""
    if _watch["stop"] is None:
        return "I wasn't watching anything."
    _watch["stop"].set()
    goal = _watch["goal"]
    _watch.update(stop=None, goal="")
    return f"Stopped watching for {goal}."


def scroll(direction: str = "down", amount: int = 5) -> str:
    """Scroll the window under the mouse.

    Args:
        direction: up, down, left or right.
        amount: How far, 1-30 (5 is about half a page).
    """
    import pyautogui

    amount = max(1, min(int(amount), 30)) * 120  # Windows counts 120 per wheel notch
    d = direction.lower()
    if d in ("up", "down"):
        pyautogui.scroll(amount if d == "up" else -amount)
    elif d in ("left", "right"):
        pyautogui.hscroll(-amount if d == "left" else amount)
    else:
        return "Direction must be up, down, left or right."
    return f"Scrolled {d}."
