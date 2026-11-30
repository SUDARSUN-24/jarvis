"""The phone's Browser view: Jarvis's own Chrome tab, seen and used from the phone.

It talks to Chrome's DevTools port over its own connection (not Playwright's), so it keeps
working while a browser task is running, it never moves the laptop's mouse, and it works with
the Chrome window behind other windows. This is how you log in to Trello, Claude or WhatsApp
from your phone when you're away: you type the password yourself, Jarvis never does.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("jarvis.browserview")

KEYS = {  # name -> (key, code, Windows virtual key code, text)
    "enter": ("Enter", "Enter", 13, "\r"), "backspace": ("Backspace", "Backspace", 8, ""),
    "tab": ("Tab", "Tab", 9, ""), "esc": ("Escape", "Escape", 27, ""), "escape": ("Escape", "Escape", 27, ""),
    "space": (" ", "Space", 32, " "), "delete": ("Delete", "Delete", 46, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""), "right": ("ArrowRight", "ArrowRight", 39, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
}
MODS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}

# What kind of box has the keyboard focus (looking inside shadow roots and same-site frames),
# so the phone can hide what you type into a password box.
FOCUS_JS = r"""(() => {
  let el = document.activeElement;
  for (let i = 0; i < 10 && el; i++) {
    if (el.shadowRoot && el.shadowRoot.activeElement) { el = el.shadowRoot.activeElement; continue; }
    if (el.tagName === 'IFRAME') { try { el = el.contentDocument.activeElement; continue; } catch (e) { return 'text'; } }
    break;
  }
  if (!el || el === document.body) return '';
  if (el.tagName === 'INPUT') {
    const t = (el.type || 'text').toLowerCase();
    if (t === 'password') return 'password';
    return ['button', 'submit', 'checkbox', 'radio', 'range', 'color', 'file', 'image', 'reset'].includes(t) ? '' : 'text';
  }
  return (el.tagName === 'TEXTAREA' || el.isContentEditable) ? 'text' : '';
})()"""


class _Cdp:
    """One DevTools websocket: send a command, wait for its answer, skip events."""

    def __init__(self, ws_url: str):
        from websockets.sync.client import connect

        opts = dict(max_size=64 * 1024 * 1024, open_timeout=5, close_timeout=1, ping_interval=None)
        try:  # newer websockets: a plain connection, and never through a proxy (it's localhost)
            self.ws = connect(ws_url, proxy=None, legacy=True, **opts)
        except TypeError:
            self.ws = connect(ws_url, **opts)
        self.n = 0

    def call(self, method: str, params: dict | None = None, timeout: float = 10) -> dict:
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError(f"Chrome didn't answer {method}")
            msg = json.loads(self.ws.recv(timeout=left))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "DevTools error"))
                return msg.get("result") or {}

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class BrowserView:
    """The tab the phone is looking at. Everything goes through one lock: the HTTP server is
    threaded, and a DevTools connection answers one command at a time here."""

    def __init__(self, port: int | None = None, launch=None):
        from .tools import browser

        self.port = port or browser.CDP_PORT
        self.launch = launch if launch is not None else browser._launch
        self.lock = threading.RLock()
        self.cdp: _Cdp | None = None
        self.target: str | None = None
        self.phone_size: tuple[int, int] | None = None  # phone-shaped page, in CSS px
        self.used = 0.0
        threading.Thread(target=self._idle_watch, daemon=True, name="browserview").start()

    # ----- connection -----
    def _http(self, path: str, method: str = "GET"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method)
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read() or b"null")

    def _up(self) -> bool:
        try:
            self._http("/json/version")
            return True
        except OSError:
            return False

    def tabs(self) -> list[dict]:
        out = []
        for t in self._http("/json/list") or []:
            url = t.get("url", "")
            if t.get("type") == "page" and not url.startswith(("devtools://", "chrome-extension://")):
                out.append({"id": t["id"], "title": t.get("title") or url, "url": url,
                            "ws": t.get("webSocketDebuggerUrl")})
        return out

    def _ensure(self) -> _Cdp:
        if self.cdp is not None:
            return self.cdp
        if not self._up():
            self.launch()  # Jarvis's Chrome wasn't open: start it
        tabs = self.tabs()
        if not tabs:
            self._http("/json/new?about:blank", "PUT")
            tabs = self.tabs()
        tab = next((t for t in tabs if t["id"] == self.target), None) or tabs[0]
        if not tab.get("ws"):
            raise RuntimeError("Jarvis's browser tab is busy with another debugger.")
        self.cdp = _Cdp(tab["ws"])
        self.target = tab["id"]
        # Let the page think it has focus, so typing works with the window in the background.
        for method, params in (("Emulation.setFocusEmulationEnabled", {"enabled": True}),):
            try:
                self.cdp.call(method, params)
            except Exception:
                pass
        if self.phone_size:
            self._apply_size()
        return self.cdp

    def _drop(self) -> None:
        if self.cdp is not None:
            self.cdp.close()  # also ends the phone-size override: it belongs to this connection
        self.cdp = None

    def _call(self, method: str, params: dict | None = None, timeout: float = 10) -> dict:
        with self.lock:
            self.used = time.time()
            try:
                return self._ensure().call(method, params, timeout)
            except RuntimeError as e:  # DevTools refused the command: a real error
                if "closed" not in str(e).lower():
                    raise
            except Exception:
                pass
            self._drop()  # the tab closed or Chrome restarted: reconnect once
            return self._ensure().call(method, params, timeout)

    def _idle_watch(self) -> None:
        # Nobody looking for a while: let go, which also gives the page its normal size back.
        while True:
            time.sleep(15)
            with self.lock:
                if self.cdp is not None and time.time() - self.used > 90:
                    self._drop()

    def close(self) -> None:
        with self.lock:
            self._drop()

    # ----- what's on screen -----
    def _metrics(self) -> tuple[float, float]:
        m = self._call("Page.getLayoutMetrics")
        vp = m.get("cssVisualViewport") or m.get("visualViewport") or {}
        return float(vp.get("clientWidth") or 1280), float(vp.get("clientHeight") or 800)

    def info(self) -> dict:
        with self.lock:
            self._ensure()
            tabs = self.tabs()
            here = next((t for t in tabs if t["id"] == self.target), None) or {}
            w, h = self._metrics()
            return {"url": here.get("url", ""), "title": here.get("title", ""), "w": w, "h": h,
                    "phone": bool(self.phone_size), "focus": self.focus(),
                    "tabs": [{"id": t["id"], "title": t["title"][:80], "on": t["id"] == self.target}
                             for t in tabs][:12]}

    def frame(self, max_side: int = 1280, quality: int = 60) -> tuple[bytes, dict]:
        """A JPEG of the page (just the page, no Chrome toolbars) and what's open."""
        with self.lock:
            shot = self._call("Page.captureScreenshot", {"format": "jpeg", "quality": quality,
                                                         "fromSurface": True}, timeout=15)
            data = base64.b64decode(shot["data"])
            meta = self.info()
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            if max(im.size) > max_side:
                im.thumbnail((max_side, max_side))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=quality)
                data = buf.getvalue()
        except Exception:
            pass
        return data, meta

    def focus(self) -> str:
        try:
            r = self._call("Runtime.evaluate", {"expression": FOCUS_JS, "returnByValue": True}, timeout=3)
            return str((r.get("result") or {}).get("value") or "")
        except Exception:
            return ""

    # ----- using it -----
    def _xy(self, fx: float, fy: float) -> tuple[float, float]:
        w, h = self._metrics()
        return min(max(fx, 0.0), 1.0) * w, min(max(fy, 0.0), 1.0) * h

    def _mouse(self, kind: str, x: float, y: float, button: str = "none", clicks: int = 0, **extra) -> None:
        self._call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                "clickCount": clicks, **extra})

    def pointer(self, action: str, x: float, y: float, x2: float | None = None, y2: float | None = None,
                dx: float | None = None, dy: float | None = None) -> str:
        """The same gestures as the screen view, on the page. Returns the focused box's kind."""
        with self.lock:
            px, py = self._xy(x, y)
            if action in ("click", "double", "right"):
                button = "right" if action == "right" else "left"
                self._mouse("mouseMoved", px, py)
                for n in range(1, 3 if action == "double" else 2):
                    self._mouse("mousePressed", px, py, button, n)
                    self._mouse("mouseReleased", px, py, button, n)
                log.info("phone browser: %s", action)
            elif action == "swipe":
                w, h = self._metrics()
                # finger up = page moves up = scroll down
                self._mouse("mouseWheel", px, py, deltaX=-(dx or 0) * w, deltaY=-(dy or 0) * h)
            elif action == "drag":
                ex, ey = self._xy(x2 if x2 is not None else x, y2 if y2 is not None else y)
                self._mouse("mouseMoved", px, py)
                self._mouse("mousePressed", px, py, "left", 1)
                for i in range(1, 9):
                    self._mouse("mouseMoved", px + (ex - px) * i / 8, py + (ey - py) * i / 8, "left",
                                buttons=1)
                    time.sleep(0.02)
                self._mouse("mouseReleased", ex, ey, "left", 1)
            else:
                raise ValueError(f"unknown action {action!r}")
            time.sleep(0.15)  # let the page react before saying where the focus is
            return self.focus()

    def type_text(self, text: str) -> None:
        text = str(text or "")[:4000]
        if not text:
            return
        lines = text.split("\n")
        for n, line in enumerate(lines):
            if line:
                self._call("Input.insertText", {"text": line})
            if n < len(lines) - 1:
                self.press("shift+enter")
        log.info("phone browser: typed %d characters", len(text))  # never the text: it may be a password

    def press(self, keys: str) -> None:
        parts = [p.strip().lower() for p in str(keys or "").split("+") if p.strip()]
        if not parts:
            raise ValueError("no key")
        *mods, name = parts
        bits = 0
        for m in mods:
            if m not in MODS:
                raise ValueError(f"unknown key {m!r}")
            bits |= MODS[m]
        if name in KEYS:
            key, code, vk, text = KEYS[name]
        elif len(name) == 1 and name.isalnum():
            key, code, vk, text = name, ("Key" + name.upper()) if name.isalpha() else "Digit" + name, ord(name.upper()), name
        else:
            raise ValueError(f"unknown key {name!r}")
        if bits & ~8:  # with Ctrl/Alt the key types nothing
            text = ""
        down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code,
                "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": bits}
        if text:
            down["text"] = down["unmodifiedText"] = text
        self._call("Input.dispatchKeyEvent", down)
        self._call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code,
                                              "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk,
                                              "modifiers": bits})

    def go(self, url: str) -> str:
        from .tools.browser import safe_url

        url = str(url or "").strip()
        if " " in url or not any(c in url for c in ".:/"):  # words, not an address: search them
            target = "https://www.google.com/search?q=" + urllib.parse.quote(url)
        else:
            target = safe_url(url)
        if not target:
            raise ValueError("Only http and https addresses can be opened.")
        self._call("Page.navigate", {"url": target}, timeout=20)
        return target

    def nav(self, what: str) -> None:
        if what == "reload":
            self._call("Page.reload", {})
        elif what in ("back", "forward"):
            self._call("Runtime.evaluate", {"expression": f"history.{what}()"})
        else:
            raise ValueError(f"unknown {what!r}")

    def switch(self, tab_id: str) -> None:
        with self.lock:
            if not any(t["id"] == tab_id for t in self.tabs()):
                raise ValueError("That tab is gone.")
            self._drop()
            self.target = tab_id
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/activate/{tab_id}", timeout=3).close()
            except OSError:
                pass
            self._ensure()

    def new_tab(self, url: str = "") -> None:
        from .tools.browser import safe_url

        target = safe_url(url) if url else "about:blank"
        with self.lock:
            t = self._http("/json/new?" + urllib.parse.quote(target or "about:blank", safe=":/?=&%#"), "PUT")
            self._drop()
            self.target = t.get("id")
            self._ensure()

    def close_tab(self) -> None:
        with self.lock:
            tabs = self.tabs()
            if len(tabs) <= 1:
                raise ValueError("That's the last tab.")
            gone = self.target
            self._drop()
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/close/{gone}", timeout=3).close()
            self.target = next(t["id"] for t in tabs if t["id"] != gone)
            self._ensure()

    def set_phone_size(self, on: bool, w: int = 412, h: int = 800) -> None:
        with self.lock:
            self.phone_size = (max(320, min(int(w), 800)), max(480, min(int(h), 1400))) if on else None
            if self.cdp is not None:
                self._apply_size()

    def _apply_size(self) -> None:
        if self.phone_size:
            w, h = self.phone_size
            self.cdp.call("Emulation.setDeviceMetricsOverride",
                          {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": True})
            self.cdp.call("Emulation.setTouchEmulationEnabled", {"enabled": False})
        else:
            self.cdp.call("Emulation.clearDeviceMetricsOverride")

