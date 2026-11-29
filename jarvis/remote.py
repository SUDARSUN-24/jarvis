"""Remote touch from the phone: the phone sends positions as fractions (0-1) of the screen
picture it shows, and these turn them into real mouse and keyboard actions on the laptop.

Unlike Jarvis's own click/type tools these don't ask "are you sure?": the person on the
phone is doing it themselves, like any remote-desktop app. Every action is logged.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("jarvis.remote")

ACTIONS = ("click", "double", "right", "move", "scroll", "drag", "swipe")
WHEEL_PER_PX = 1.2  # browsers scroll about 100 px for one 120-unit wheel notch


def _geo() -> dict:
    import mss

    with getattr(mss, "MSS", mss.mss)() as sct:
        m = sct.monitors[1]  # the primary screen, the one the phone sees
    return {"left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"]}


def to_screen(x: float, y: float, geo: dict) -> tuple[int, int]:
    """Fractions of the picture -> real pixels. Kept 2 px away from the edges: pyautogui's
    fail-safe aborts if the mouse touches a corner."""
    x = min(max(float(x), 0.0), 1.0)
    y = min(max(float(y), 0.0), 1.0)
    px = geo["left"] + round(x * (geo["width"] - 1))
    py = geo["top"] + round(y * (geo["height"] - 1))
    px = min(max(px, geo["left"] + 2), geo["left"] + geo["width"] - 3)
    py = min(max(py, geo["top"] + 2), geo["top"] + geo["height"] - 3)
    return px, py


def _dpi_scale() -> float:
    """Windows display scaling (1.0 = 100%, 1.5 = 150%)."""
    try:
        import ctypes

        return max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96)
    except Exception:
        return 1.0


def _wheel(amount: int, horizontal: bool = False) -> None:
    """Turn the mouse wheel where the pointer is. pyautogui's hscroll is vertical on Windows,
    so this sends the event itself. Vertical: + scrolls up. Horizontal: + scrolls right."""
    import ctypes

    flag = 0x1000 if horizontal else 0x0800  # MOUSEEVENTF_HWHEEL / MOUSEEVENTF_WHEEL
    ctypes.windll.user32.mouse_event(flag, 0, 0, int(amount), 0)


_carry = {"v": 0.0, "h": 0.0, "t": 0.0}


def notches(v: float, h: float, now: float | None = None) -> tuple[int, int]:
    """Round wheel amounts to whole notches (120 units), carrying the rest to the next swipe
    step. Older apps ignore anything smaller than a notch; browsers don't mind either way."""
    now = time.monotonic() if now is None else now
    if now - _carry["t"] > 1.0:  # a new swipe starts clean
        _carry["v"] = _carry["h"] = 0.0
    _carry["t"] = now
    out = []
    for k, val in (("v", v), ("h", h)):
        total = _carry[k] + val
        n = int(total / 120)  # towards zero, so a change of direction cancels what's left
        _carry[k] = total - n * 120
        out.append(n * 120)
    return out[0], out[1]


def swipe_wheel(dx: float, dy: float, geo: dict, scale: float = 1.0) -> tuple[int, int]:
    """A finger swipe (fractions of the picture) -> (vertical, horizontal) wheel units, so the
    page follows the finger like a touchscreen: finger down scrolls up, finger left scrolls right."""
    dx = min(max(float(dx or 0), -3.0), 3.0)
    dy = min(max(float(dy or 0), -3.0), 3.0)
    v = round(dy * geo["height"] / scale * WHEEL_PER_PX)
    h = round(-dx * geo["width"] / scale * WHEEL_PER_PX)
    return v, h


def pointer(action: str, x: float, y: float, amount: int = 0, x2: float | None = None,
            y2: float | None = None, dx: float | None = None, dy: float | None = None) -> str:
    import pyautogui

    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    geo = _geo()
    px, py = to_screen(x, y, geo)
    if action == "swipe":  # many of these per finger movement: log at debug level only
        v, h = notches(*swipe_wheel(dx, dy, geo, _dpi_scale()))
        log.debug("phone swipe at (%d, %d): %d / %d", px, py, v, h)
        if tuple(pyautogui.position()) != (px, py):  # the wheel goes to whatever is under the mouse
            pyautogui.moveTo(px, py, _pause=False)
        if v:
            _wheel(v)
        if h:
            _wheel(h, horizontal=True)
        return "ok"
    log.info("phone %s at (%d, %d)", action, px, py)
    if action == "click":
        pyautogui.click(px, py)
    elif action == "double":
        pyautogui.doubleClick(px, py)
    elif action == "right":
        pyautogui.rightClick(px, py)
    elif action == "move":
        pyautogui.moveTo(px, py)
    elif action == "scroll":
        clicks = max(-30, min(30, int(amount or 0)))
        pyautogui.moveTo(px, py)
        pyautogui.scroll(clicks * 120)  # Windows counts 120 per wheel notch
    elif action == "drag":
        if x2 is None or y2 is None:
            raise ValueError("drag needs an end point")
        ex, ey = to_screen(x2, y2, geo)
        pyautogui.moveTo(px, py)
        pyautogui.mouseDown()
        try:
            pyautogui.moveTo(ex, ey, duration=0.35)
        finally:
            pyautogui.mouseUp()
    return "ok"


def type_text(text: str) -> str:
    """Type into whatever has focus. Pasting handles every language and emoji."""
    import pyautogui
    import pyperclip

    text = text[:2000]
    log.info("phone typed %d characters", len(text))
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.25)
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass
    return "ok"


def press(keys: str) -> str:
    import pyautogui

    from .tools.screen import normalise_keys

    combo = normalise_keys(keys)
    bad = [k for k in combo if k not in pyautogui.KEYBOARD_KEYS]
    if not combo or bad:
        raise ValueError(f"unknown key(s): {', '.join(bad) or keys}")
    log.info("phone pressed %s", "+".join(combo))
    pyautogui.hotkey(*combo)
    return "ok"
