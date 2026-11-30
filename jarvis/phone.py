"""Control Jarvis from a phone: on the same Wi-Fi, or from anywhere through Tailscale.

A small web server on the laptop serves a mobile page. The phone is paired by scanning a QR
code that carries a secret key; every API call must send that key. Yes/no questions for
requests made from the phone are answered on the phone.

Away from home the phone reaches the laptop through Tailscale, a free private network between
the user's own signed-in devices (addresses 100.64.0.0/10), so nothing is opened to the internet.
"""
from __future__ import annotations

import base64
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .settings import DATA

log = logging.getLogger("jarvis.phone")

TOKEN_FILE = DATA / "phone_token.txt"
PAGE_FILE = Path(__file__).with_name("phone_page.html")
LOCAL = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def load_token(path: Path = TOKEN_FILE) -> str:
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 20:
            return tok
    except OSError:
        pass
    return new_token(path)


def new_token(path: Path = TOKEN_FILE) -> str:
    tok = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tok, encoding="utf-8")
    return tok


def lan_ip() -> str:
    """This laptop's address on the local network (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


TAILNET = ipaddress.ip_network("100.64.0.0/10")


def is_tailscale(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.removeprefix("::ffff:"))
    except ValueError:
        return False
    return addr.version == 4 and addr in TAILNET


def tailscale_ip() -> str | None:
    """This laptop's Tailscale address, if Tailscale is installed and signed in."""
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family == socket.AF_INET and is_tailscale(a.address):
                    return a.address
    except Exception:
        pass
    return None


TAILSCALE_EXE = r"C:\Program Files\Tailscale\tailscale.exe"
_https_cache = {"t": 0.0, "host": None}


def tailscale_https_host(max_age: float = 60) -> str | None:
    """This laptop's https name (e.g. laptop.tailXXXX.ts.net) when `tailscale serve` is
    passing https to Jarvis, else None. HTTPS lets the phone page use the phone's mic."""
    import subprocess

    now = time.time()
    if now - _https_cache["t"] < max_age:
        return _https_cache["host"]
    host = None
    try:
        flags = 0x08000000  # CREATE_NO_WINDOW
        st = json.loads(subprocess.run([TAILSCALE_EXE, "status", "--json"], capture_output=True,
                                       timeout=5, creationflags=flags).stdout or b"{}")
        name = (st.get("Self") or {}).get("DNSName", "").rstrip(".")
        serve = json.loads(subprocess.run([TAILSCALE_EXE, "serve", "status", "--json"],
                                          capture_output=True, timeout=5,
                                          creationflags=flags).stdout or b"{}")
        if name and f"{name}:443" in json.dumps(serve):
            host = name
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    _https_cache.update(t=now, host=host)
    return host


def power() -> dict | None:
    """The laptop's battery, so the phone can warn before it sleeps on battery."""
    try:
        import psutil

        b = psutil.sensors_battery()
    except Exception:
        return None
    if b is None:
        return None  # a desktop PC: always plugged in
    return {"pct": int(round(b.percent)), "plugged": bool(b.power_plugged)}


def _qr(url: str) -> str:
    import qrcode
    import qrcode.image.svg

    return qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=12,
                      border=2).to_string(encoding="unicode")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys

        if isinstance(sys.exc_info()[1], ConnectionError):
            return  # the phone closed the page or lost Wi-Fi mid-answer: nothing to report
        log.exception("phone link request failed")


class PhoneLink:
    """Shared state between Jarvis and the phone page: the chat feed, status, pending yes/no."""

    def __init__(self, port: int = 8765, actions: dict | None = None, on_ask=None,
                 token_file: Path = TOKEN_FILE, name: str = "Jarvis", on_voice=None, browser_view=None):
        self.port = port
        self.actions = actions or {}  # name -> callable, for the quick buttons
        self.on_ask = on_ask or (lambda text, speak: None)
        self.on_voice = on_voice  # (audio file path, speak) -> the words heard
        self.token_file = token_file
        self.token = load_token(token_file)
        self.name = name
        self.messages: deque[dict] = deque(maxlen=200)
        self._id = 0
        self._lock = threading.Lock()
        self.state, self.status = "idle", ""
        self.pending: dict | None = None
        self._fails: dict[str, deque] = {}
        self.server: ThreadingHTTPServer | None = None
        self.last_seen = 0.0
        self.remote_enabled = True  # tap/scroll/type on the laptop from the phone's screen view
        self.touched = 0.0  # when the phone last used remote touch
        self._browser = browser_view  # Jarvis's Chrome tab on the phone (made when first used)

    @property
    def browser(self):
        if self._browser is None:
            from .browserview import BrowserView

            self._browser = BrowserView()
        return self._browser

    # ----- feed -----
    def add(self, who: str, text: str, via: str = "") -> None:
        with self._lock:
            self._id += 1
            self.messages.append({"id": self._id, "who": who, "text": text, "via": via,
                                  "t": time.strftime("%H:%M")})

    def set_status(self, state: str | None = None, status: str | None = None) -> None:
        if state is not None:
            self.state = state
        if status is not None:
            self.status = status

    def snapshot(self, after: int = 0) -> dict:
        with self._lock:
            msgs = [m for m in self.messages if m["id"] > after][-60:]
            pend = self.pending
        return {"name": self.name, "state": self.state, "status": self.status, "messages": msgs,
                "confirm": {k: pend[k] for k in ("id", "question", "detail")} if pend else None,
                "power": power()}

    # ----- yes / no from the phone -----
    def ask_confirm(self, question: str, detail: str, callback) -> str:
        """Show a yes/no on the phone; callback(bool) runs when it's answered."""
        cid = secrets.token_hex(4)
        with self._lock:
            self.pending = {"id": cid, "question": question, "detail": detail, "cb": callback}
        return cid

    def answer(self, cid: str, yes: bool) -> bool:
        with self._lock:
            pend = self.pending
            if not pend or pend["id"] != cid:
                return False
            self.pending = None
        pend["cb"](bool(yes))
        return True

    def clear_confirm(self) -> None:
        with self._lock:
            self.pending = None

    # ----- pairing -----
    def url(self, host: str | None = None) -> str:
        return f"http://{host or lan_ip()}:{self.port}/#k={self.token}"

    def reset_key(self) -> str:
        self.token = new_token(self.token_file)
        return self.token

    def https_url(self) -> str | None:
        host = tailscale_https_host()
        return f"https://{host}/#k={self.token}" if host else None

    def pair_page(self) -> str:
        home = self.url()
        ts = tailscale_ip()
        secure = self.https_url()
        if secure:
            away = AWAY_HTTPS.replace("{{QR}}", _qr(secure)).replace("{{URL}}", secure)
        elif ts:
            away_url = self.url(ts)
            away = AWAY_ON.replace("{{QR}}", _qr(away_url)).replace("{{URL}}", away_url)
        else:
            away = AWAY_OFF
        return (PAIR_HTML.replace("{{AWAY}}", away).replace("{{QR}}", _qr(home))
                .replace("{{URL}}", home).replace("{{IP}}", home.split("/")[2]))

    # ----- auth -----
    def check(self, ip: str, key: str) -> str:
        """'ok', 'bad' or 'locked' (5 wrong keys in a minute locks that address out)."""
        now = time.time()
        fails = self._fails.setdefault(ip, deque(maxlen=20))
        while fails and now - fails[0] > 60:
            fails.popleft()
        if len(fails) >= 5:
            return "locked"
        if key and hmac.compare_digest(key.encode(), self.token.encode()):
            self.last_seen = now
            return "ok"
        fails.append(now)
        return "bad"

    # ----- server -----
    def start(self) -> None:
        link = self

        class Handler(_Handler):
            pass

        Handler.link = link
        self.server = _Server(("0.0.0.0", self.port), Handler)
        self.port = self.server.server_address[1]  # the real port, if 0 was asked for
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True, name="phone").start()
        log.info("phone link on port %d", self.port)

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()


class _Handler(BaseHTTPRequestHandler):
    link: PhoneLink
    server_version = "Jarvis"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep keys and noise out of the log
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _client(self) -> tuple[str, bool]:
        """(the phone's address, came through the Tailscale https proxy?). `tailscale serve`
        connects from 127.0.0.1, so a proxied request must never count as the laptop itself:
        it carries forwarding headers, and anything with them is treated as remote."""
        ip = self.client_address[0]
        fwd = self.headers.get("X-Forwarded-For") or ""
        if ip in LOCAL and (fwd or self.headers.get("Tailscale-User-Login") or self.headers.get("Forwarded")):
            return (fwd.split(",")[0].strip() or "proxied"), True
        return ip, False

    def _authed(self) -> bool:
        verdict = self.link.check(self._client()[0], self.headers.get("X-Key", ""))
        if verdict == "ok":
            return True
        self._json({"error": "locked" if verdict == "locked" else "bad key"},
                   429 if verdict == "locked" else 401)
        return False

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/pair":
            ip, proxied = self._client()
            if proxied or ip not in LOCAL:
                return self._json({"error": "only from the laptop"}, 403)
            return self._send(200, self.link.pair_page().encode(), "text/html; charset=utf-8")
        if u.path == "/api/state":
            if not self._authed():
                return
            try:
                after = int((parse_qs(u.query).get("after") or ["0"])[0] or 0)
            except ValueError:
                after = 0
            snap = self.link.snapshot(after)
            ip, proxied = self._client()
            snap["remote"] = proxied or is_tailscale(ip)  # away: send lighter pictures
            snap["voice"] = self.link.on_voice is not None
            return self._json(snap)
        if u.path == "/api/screen":
            if not self._authed():
                return
            from .tools.screen import screenshot

            q = parse_qs(u.query)
            try:
                side = min(max(int((q.get("max") or ["1600"])[0]), 480), 2400)
                quality = min(max(int((q.get("q") or ["80"])[0]), 30), 90)
            except ValueError:
                side, quality = 1600, 80
            try:
                jpg, _ = screenshot(side, quality)
            except Exception as e:
                return self._json({"error": str(e)}, 500)
            return self._send(200, jpg, "image/jpeg")
        if u.path == "/api/browser/frame":
            if not self._authed():
                return
            if not self.link.remote_enabled:
                return self._json({"error": "remote touch is switched off"}, 403)
            q = parse_qs(u.query)
            try:
                side = min(max(int((q.get("max") or ["1280"])[0]), 480), 2400)
                quality = min(max(int((q.get("q") or ["60"])[0]), 30), 90)
            except ValueError:
                side, quality = 1280, 60
            try:
                jpg, meta = self.link.browser.frame(side, quality)
            except Exception as e:
                log.warning("browser view failed: %s", str(e)[:160])
                return self._json({"error": f"Couldn't show Jarvis's browser: {str(e).splitlines()[0][:120]}"}, 500)
            info = base64.b64encode(json.dumps(meta, ensure_ascii=False).encode()).decode()
            return self._send(200, jpg, "image/jpeg", {"X-Info": info})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        # Read the body before answering, even a refusal: replying with it unread makes
        # Windows reset the connection.
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        path = urlparse(self.path).path
        if n > (VOICE_MAX if path == "/api/voice" else 20_000):
            self.close_connection = True
            return self._json({"error": "too big"}, 413)
        raw = self.rfile.read(n) if n > 0 else b""
        if not self._authed():
            return
        if path == "/api/voice":
            return self._voice(raw)
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        if path == "/api/ask":
            text = str(body.get("text", "")).strip()[:2000]
            if not text:
                return self._json({"error": "empty"}, 400)
            self.link.on_ask(text, bool(body.get("speak")))
            return self._json({"ok": True})
        if path == "/api/confirm":
            ok = self.link.answer(str(body.get("id", "")), bool(body.get("yes")))
            return self._json({"ok": ok})
        if path in ("/api/pointer", "/api/type", "/api/key"):
            if not self.link.remote_enabled:
                return self._json({"error": "remote touch is switched off"}, 403)
            from . import remote

            try:
                if path == "/api/pointer":
                    num = lambda k: None if body.get(k) is None else float(body[k])  # noqa: E731
                    remote.pointer(str(body.get("action", "click")), num("x"), num("y"),
                                   int(body.get("amount") or 0), num("x2"), num("y2"),
                                   num("dx"), num("dy"))
                elif path == "/api/type":
                    remote.type_text(str(body.get("text", "")))
                else:
                    remote.press(str(body.get("keys", "")))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                log.exception("remote touch failed")
                return self._json({"error": str(e)}, 500)
            self.link.touched = time.time()
            return self._json({"ok": True})
        if path.startswith("/api/browser/"):
            return self._browser_post(path.rsplit("/", 1)[1], body)
        if path == "/api/action":
            fn = self.link.actions.get(str(body.get("name", "")))
            if not fn:
                return self._json({"error": "unknown action"}, 400)
            try:
                result = fn()
            except Exception as e:
                log.exception("phone action failed")
                return self._json({"error": str(e)}, 500)
            return self._json({"ok": True, "result": str(result or "Done.")})
        self._json({"error": "not found"}, 404)

    def _browser_post(self, what: str, body: dict):
        """Using Jarvis's own Chrome tab from the phone (see browserview.py)."""
        if not self.link.remote_enabled:
            return self._json({"error": "remote touch is switched off"}, 403)
        bv = self.link.browser
        num = lambda k: None if body.get(k) is None else float(body[k])  # noqa: E731
        try:
            if what == "pointer":
                focus = bv.pointer(str(body.get("action", "click")), num("x") or 0, num("y") or 0,
                                   num("x2"), num("y2"), num("dx"), num("dy"))
                self.link.touched = time.time()
                return self._json({"ok": True, "focus": focus})
            if what == "type":
                bv.type_text(str(body.get("text", "")))
            elif what == "key":
                bv.press(str(body.get("keys", "")))
            elif what == "go":
                return self._json({"ok": True, "url": bv.go(str(body.get("url", ""))[:2000])})
            elif what == "nav":
                bv.nav(str(body.get("what", "")))
            elif what == "tab":
                if body.get("new"):
                    bv.new_tab(str(body.get("url", "")))
                elif body.get("close"):
                    bv.close_tab()
                else:
                    bv.switch(str(body.get("id", "")))
            elif what == "size":
                bv.set_phone_size(bool(body.get("phone")), int(body.get("w") or 412), int(body.get("h") or 800))
            elif what == "close":
                bv.close()
            else:
                return self._json({"error": "not found"}, 404)
        except (ValueError, TypeError) as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:
            log.warning("browser view %s failed: %s", what, str(e)[:160])
            return self._json({"error": str(e).splitlines()[0][:160] if str(e) else type(e).__name__}, 500)
        self.link.touched = time.time()
        return self._json({"ok": True})

    def _voice(self, raw: bytes):
        """A recording from the phone's mic (webm/ogg from Android, mp4 from iPhone)."""
        if self.link.on_voice is None:
            return self._json({"error": "voice isn't available"}, 400)
        if len(raw) < 500:
            return self._json({"error": "too short"}, 400)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/aac": ".aac",
               "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-m4a": ".m4a"}.get(ctype, ".webm")
        speak = self.headers.get("X-Speak") == "1"
        folder = DATA / "phone_voice"
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / f"clip-{secrets.token_hex(4)}{ext}"
        try:
            f.write_bytes(raw)
            text = self.link.on_voice(str(f), speak)
        except Exception as e:
            log.exception("phone voice failed")
            return self._json({"error": f"couldn't understand the recording: {str(e)[:80]}"}, 500)
        finally:
            try:
                f.unlink()
            except OSError:
                pass
        return self._json({"ok": True, "text": text})


VOICE_MAX = 6_000_000  # about 3 minutes of phone audio

PAIR_HTML ="""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Connect your phone</title>
<style>
:root{--bg:#05080d;--card:#0b1520;--line:#12324a;--fg:#e6f6ff;--dim:#8fb3c9;--acc:#22d3ee}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,Segoe UI,sans-serif;
min-height:100vh;padding:16px;box-sizing:border-box}
h1{margin:8px 0 2px;font-size:22px;color:var(--acc);letter-spacing:.12em;text-align:center}
.top{text-align:center;color:var(--dim);margin-bottom:16px}
.cards{display:flex;flex-wrap:wrap;gap:16px;justify-content:center}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;width:400px;
max-width:100%;box-sizing:border-box;text-align:center}
h2{margin:0;font-size:18px}.tag{color:var(--dim);font-size:14px}
.qr{background:#fff;border-radius:12px;padding:10px;display:inline-block;margin:14px 0}
.qr svg{width:240px;height:240px;display:block}
ol{text-align:left;color:var(--dim);padding-left:20px;margin:8px 0}code{color:var(--fg);word-break:break-all;font-size:13px}
a{color:var(--acc)}
.warn{color:#fbbf24;font-size:14px;max-width:820px;margin:16px auto 0}
</style></head><body>
<h1>J.A.R.V.I.S</h1><div class="top">Connect your phone</div>
<div class="cards">
<div class="card"><h2>At home</h2><div class="tag">Phone on the same Wi-Fi as this laptop</div>
<div class="qr">{{QR}}</div>
<ol><li>Connect your phone to the <b>same Wi-Fi</b>.</li>
<li>Scan the code with the camera and open the link.</li>
<li>Browser menu &rarr; <b>Add to Home screen</b>.</li></ol>
<details><summary style="color:var(--dim);cursor:pointer">Show the link</summary><code>{{URL}}</code></details>
</div>
{{AWAY}}
</div>
<p class="warn">These links control your laptop. Don't share them or the QR codes. To cancel old
links, delete data\\phone_token.txt and restart Jarvis. If the phone can't connect at home, check
{{IP}} is reachable on your Wi-Fi. Nothing works while the laptop is asleep. On the charger it stays awake, even with the lid shut.</p>
</body></html>"""

AWAY_ON = """<div class="card"><h2>Anywhere</h2><div class="tag">4G, school, any Wi-Fi, through Tailscale</div>
<div class="qr">{{QR}}</div>
<ol><li>Open the <b>Tailscale</b> app on your phone and make sure it's <b>Connected</b>.</li>
<li>Scan the code and open the link. It works at home too.</li>
<li>Add it to your Home screen as well (e.g. "Jarvis anywhere").</li></ol>
<details><summary style="color:var(--dim);cursor:pointer">Show the link</summary><code>{{URL}}</code></details>
</div>"""

AWAY_HTTPS = """<div class="card"><h2>Anywhere</h2><div class="tag">4G, school, any Wi-Fi: secure, with voice</div>
<div class="qr">{{QR}}</div>
<ol><li>Open the <b>Tailscale</b> app on your phone and make sure it's <b>Connected</b>.</li>
<li>Scan the code and open the link. It works at home too, and the mic button works here.</li>
<li>Add it to your Home screen (e.g. "Jarvis"). It replaces older Anywhere links.</li></ol>
<details><summary style="color:var(--dim);cursor:pointer">Show the link</summary><code>{{URL}}</code></details>
</div>"""

AWAY_OFF ="""<div class="card"><h2>Anywhere</h2><div class="tag">4G, school, any Wi-Fi</div>
<ol><li>On this laptop, open <b>Tailscale</b> (system tray) and <b>Log in</b>.</li>
<li>On your phone, install <b>Tailscale</b> from the Play Store or App Store and log in with the
<b>same account</b>.</li>
<li>Reopen this page (right-click Jarvis &rarr; Connect phone) and a second QR code appears here.</li></ol>
<p class="tag">Tailscale is free for personal use and only links your own devices: nothing is
opened to the internet.</p></div>"""
