"""The phone's Browser view (Jarvis's own Chrome tab on the phone), batched browser steps,
remembering used-up Gemini models, and starting with Windows."""
import base64
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from jarvis.context import ctx
from jarvis.tools import browser

from test_agents import _ref_in, _script, chrome, page  # noqa: F401  (pytest fixtures)


# ----------------------------------------------------------- several steps per model call
def test_a_reply_can_hold_several_steps():
    r = browser.parse_action('{"thought": "t", "actions": [{"action": "Type", "ref": 1, "text": "x"}, {"action": "click", "ref": 2}]}')
    assert [s["action"] for s in browser.expand(r)] == ["type", "click"]
    assert all(s["thought"] == "t" for s in browser.expand(r))
    # a bare list works too
    assert [s["action"] for s in browser.expand(browser.parse_action('[{"action": "scroll"}, {"action": "done"}]'))] == ["scroll", "done"]
    # done/read/look end a batch; at most 4 steps
    r = {"action": "batch", "actions": [{"action": "click", "ref": 1}, {"action": "read"}, {"action": "click", "ref": 2}]}
    assert [s["action"] for s in browser.expand(r)] == ["click", "read"]
    r = {"action": "batch", "actions": [{"action": "scroll"}] * 9}
    assert len(browser.expand(r)) == browser.MAX_BATCH
    assert browser.expand({"action": "batch", "actions": []})[0]["action"] == "invalid"
    assert browser.expand({"action": "batch", "actions": ["nope"]})[0]["action"] == "invalid"
    assert browser.expand({"action": "click", "ref": 3}) == [{"action": "click", "ref": 3}]


def test_batch_types_and_sends_with_one_call_but_still_asks(page):  # noqa: F811
    asked = []
    decide = _script(
        lambda p: {"action": "click", "ref": _ref_in(p, "Tom")},
        lambda p: {"thought": "type and send", "actions": [
            {"action": "type", "ref": _ref_in(p, "Type a message"), "text": "on my way"},
            {"action": "click", "ref": _ref_in(p, "Send"), "final": True, "confirm": "Send it to Tom?"},
            {"action": "done", "summary": "Sent."}]},
    )
    ctx.cancel.clear()
    result = browser.Task("x", decide=decide, confirm=lambda q, d: asked.append((q, d)) or True, page=page,
                          status=lambda t: None).run()
    assert result == "Sent."
    assert len(decide.seen) == 2  # 4 steps, 2 calls to the model
    assert asked == [("Send it to Tom?", "Message: on my way")]
    assert page.eval_on_selector_all("#sent li", "els => els.map(e => e.textContent)") == ["on my way"]


def test_batch_stops_at_a_failed_step(page):  # noqa: F811
    decide = _script(
        lambda p: {"actions": [{"action": "click", "ref": 999},
                               {"action": "type", "ref": _ref_in(p, "Type a message"), "text": "should not type"}]},
        {"action": "done", "summary": "ok"},
    )
    browser.Task("x", decide=decide, page=page, status=lambda t: None).run()
    assert "There is no element [999]" in decide.seen[1]
    assert page.text_content("#box") == ""


def test_no_after_batch_means_nothing_sent(page):  # noqa: F811
    decide = _script(lambda p: {"actions": [
        {"action": "type", "ref": _ref_in(p, "Type a message"), "text": "hi"},
        {"action": "press", "keys": "Enter"}]})
    r = browser.Task("x", decide=decide, confirm=lambda q, d: False, page=page, status=lambda t: None).run()
    assert r.startswith("Okay, I didn't do it")


# -------------------------------------------------------- remembering used-up models
def test_resting_models_are_remembered_across_restarts(tmp_path):
    from jarvis.gemini import Gemini

    f = tmp_path / "rest.json"
    s = {"models": ["a", "b"]}
    g = Gemini(s, None, f)
    g.rest("a", 3600)
    assert Gemini(s, None, f).available() == ["b"]
    f.write_text(json.dumps({"a": time.time() - 5, "b": "junk"}))
    assert Gemini(s, None, f).available() == ["a", "b"]  # expired or broken entries are dropped
    f.write_text("not json")
    assert Gemini(s, None, f).available() == ["a", "b"]


# ------------------------------------------------------------------- start with Windows
def test_start_with_windows_shortcut(tmp_path):
    from jarvis import startup

    link = tmp_path / "Jarvis.lnk"
    assert startup.sync(False, link) == "off"
    assert startup.sync(True, link) == "added" and link.exists()
    assert startup.sync(True, link) == "on"
    assert startup.sync(False, link) == "removed" and not link.exists()


# ------------------------------------------------------- the Browser view, real Chrome
FORM = """<!doctype html><meta name=viewport content="width=device-width"><title>Login</title><style>input,button{display:block;margin:10px;width:200px;height:40px}
.tall{height:3000px}</style><input id=u placeholder=user><input id=p type=password placeholder=pass>
<button onclick="document.title='ok '+u.value+' '+p.value.length">Go</button><div class=tall></div>"""


@pytest.fixture(scope="module")
def cdp_chrome():
    exe = browser.chrome_path()
    if not exe:
        pytest.skip("Chrome isn't installed")
    prof = Path(tempfile.mkdtemp())
    url = "data:text/html;base64," + base64.b64encode(FORM.encode()).decode()
    proc = subprocess.Popen([exe, "--headless=new", f"--user-data-dir={prof}", "--remote-debugging-port=0",
                             "--no-first-run", "--window-size=800,600", url])
    port_file = prof / "DevToolsActivePort"
    for _ in range(80):
        if port_file.exists() and port_file.read_text().strip():
            break
        time.sleep(0.25)
    port = int(port_file.read_text().splitlines()[0])
    yield port
    proc.kill()


@pytest.fixture
def view(cdp_chrome):
    from jarvis.browserview import BrowserView

    def no_launch():
        raise AssertionError("shouldn't launch")

    bv = BrowserView(port=cdp_chrome, launch=no_launch)
    yield bv
    bv.close()


def _js(bv, expr):
    return bv._call("Runtime.evaluate", {"expression": expr, "returnByValue": True})["result"].get("value")


def test_browser_view_taps_types_and_hides_passwords(view, caplog):
    caplog.set_level("INFO")
    jpg, meta = view.frame(1280, 60)
    assert jpg[:2] == b"\xff\xd8" and meta["title"] == "Login" and meta["tabs"]
    w, h = meta["w"], meta["h"]
    rect = lambda sel: _js(view, f"(() => {{const r = document.querySelector('{sel}').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]}})()")  # noqa: E731
    x, y = rect("#u")
    assert view.pointer("click", x / w, y / h) == "text"
    view.type_text("sun")
    x, y = rect("#p")
    assert view.pointer("click", x / w, y / h) == "password"
    view.type_text("s3cret-pw")
    x, y = rect("button")
    assert view.pointer("click", x / w, y / h) == ""
    time.sleep(0.2)
    assert view.info()["title"] == "ok sun 9"
    assert "s3cret-pw" not in caplog.text  # only "typed 9 characters" is logged
    view.pointer("swipe", 0.5, 0.5, dx=0, dy=-0.4)
    time.sleep(0.3)
    assert _js(view, "scrollY") > 50
    view.set_phone_size(True, 390, 700)
    assert view.info()["w"] == 390 and view.info()["phone"] is True
    view.set_phone_size(False)
    assert view.info()["w"] != 390
    with pytest.raises(ValueError):
        view.go("javascript:alert(1)")
    with pytest.raises(ValueError):
        view.press("hyper+q")


def test_browser_view_keys(view):
    _js(view, "document.title='Login'; window.k=[]; addEventListener('keydown', e => k.push(e.key))")
    view.press("enter")
    view.press("ctrl+a")
    view.press("backspace")
    assert _js(view, "k") == ["Enter", "a", "Backspace"]


# ---------------------------------------------------------- the phone server's routes
class FakeView:
    def __init__(self):
        self.calls = []

    def frame(self, side, quality):
        return b"\xff\xd8jpeg", {"url": "https://trello.com/", "title": "Boards | Trello", "w": 390, "h": 700,
                                "phone": True, "focus": "", "tabs": [{"id": "A", "title": "Trello ✓", "on": True}]}

    def pointer(self, *a):
        self.calls.append(("pointer",) + a)
        return "password"

    def type_text(self, text):
        self.calls.append(("type", text))

    def press(self, keys):
        self.calls.append(("key", keys))

    def go(self, url):
        self.calls.append(("go", url))
        return "https://" + url

    def nav(self, what):
        self.calls.append(("nav", what))

    def switch(self, tid):
        self.calls.append(("tab", tid))

    def new_tab(self, url=""):
        self.calls.append(("new", url))

    def close_tab(self):
        self.calls.append(("close_tab",))

    def set_phone_size(self, on, w, h):
        self.calls.append(("size", on, w, h))

    def close(self):
        self.calls.append(("close",))


@pytest.fixture
def link(tmp_path):
    from jarvis.phone import PhoneLink

    fake = FakeView()
    lk = PhoneLink(0, token_file=tmp_path / "tok.txt", browser_view=fake)
    lk.start()
    yield lk, fake
    lk.stop()


def _call(lk, path, body=None, key=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{lk.port}{path}", data=data,
                                 headers={"X-Key": lk.token if key is None else key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_phone_routes_for_the_browser_view(link):
    lk, fake = link
    code, body, headers = _call(lk, "/api/browser/frame?max=900&q=50")
    assert code == 200 and body.startswith(b"\xff\xd8")
    info = json.loads(base64.b64decode(headers["X-Info"]).decode())
    assert info["tabs"][0]["title"] == "Trello ✓"
    code, body, _ = _call(lk, "/api/browser/pointer", {"action": "click", "x": 0.5, "y": 0.25})
    assert code == 200 and json.loads(body)["focus"] == "password"
    assert _call(lk, "/api/browser/type", {"text": "pw"})[0] == 200
    assert _call(lk, "/api/browser/key", {"keys": "enter"})[0] == 200
    assert json.loads(_call(lk, "/api/browser/go", {"url": "trello.com"})[1])["url"] == "https://trello.com"
    _call(lk, "/api/browser/nav", {"what": "back"})
    _call(lk, "/api/browser/tab", {"id": "A"})
    _call(lk, "/api/browser/tab", {"new": True})
    _call(lk, "/api/browser/tab", {"close": True})
    _call(lk, "/api/browser/size", {"phone": True, "w": 390, "h": 700})
    _call(lk, "/api/browser/close", {})
    assert [c[0] for c in fake.calls] == ["pointer", "type", "key", "go", "nav", "tab", "new", "close_tab", "size", "close"]
    assert _call(lk, "/api/browser/nope", {})[0] == 404


def test_browser_view_needs_the_key_and_remote_touch(link):
    lk, fake = link
    assert _call(lk, "/api/browser/frame", key="wrong")[0] == 401
    assert _call(lk, "/api/browser/type", {"text": "x"}, key="wrong")[0] == 401
    lk.remote_enabled = False
    assert _call(lk, "/api/browser/frame")[0] == 403
    assert _call(lk, "/api/browser/pointer", {"action": "click", "x": 0, "y": 0})[0] == 403
    assert fake.calls == []


def test_state_reports_the_battery(link):
    from jarvis import phone

    lk, _ = link
    state = json.loads(_call(lk, "/api/state")[1])
    assert "power" in state
    p = phone.power()
    assert p is None or (0 <= p["pct"] <= 100 and isinstance(p["plugged"], bool))
