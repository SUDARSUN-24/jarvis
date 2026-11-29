"""The browser agent, the desktop agent, and the phone's https proxy + voice handling.

The browser tests drive a real (headless) Chrome against local pages with a scripted
"model", so they check the plumbing and the yes/no rules without using Gemini quota.
"""
import json
import urllib.error
import urllib.request

import pytest

from jarvis.context import ctx
from jarvis.tools import browser, desktop


# ------------------------------------------------------------------ the yes/no rules
def _el(kind="button", label="", editable="", placeholder=""):
    return {"kind": kind, "label": label, "editable": editable, "placeholder": placeholder}


def test_final_actions_need_a_yes():
    ask = browser.needs_ok
    assert ask({"action": "click"}, _el(label="Send"), "", "web.whatsapp.com", False)
    assert ask({"action": "click"}, _el(label="Place order"), "", "shopee.co.th", False)
    assert ask({"action": "click"}, _el(label="Delete card"), "", "trello.com", False)
    assert ask({"action": "click", "final": True, "confirm": "Post it?"}, _el(label="Go"), "", "x.com", False) == "Post it?"
    # Enter in a message box sends it
    assert ask({"action": "type", "text": "hi", "enter": True}, _el("textbox", "Type a message", "rich"), "", "web.whatsapp.com", False)
    assert ask({"action": "press", "keys": "Enter"}, None, "textarea", "discord.com", False)


def test_ordinary_steps_just_run():
    ask = browser.needs_ok
    assert ask({"action": "click"}, _el(label="Add a card"), "", "trello.com", False) is None
    assert ask({"action": "click"}, _el("link", "Boards"), "", "trello.com", False) is None
    assert ask({"action": "type", "text": "Tom"}, _el("textbox", "Search", "rich"), "", "web.whatsapp.com", False) is None
    # Enter in a search box only searches
    assert ask({"action": "type", "text": "Tom", "enter": True}, _el("textbox", "", "rich", "Search or start a new chat"),
               "", "web.whatsapp.com", False) is None
    assert ask({"action": "press", "keys": "Enter"}, None, "input", "google.com", False) is None
    assert ask({"action": "scroll"}, None, "", "x.com", False) is None
    # a long chat preview that happens to contain "send" is not a Send button
    assert ask({"action": "click"}, _el("div", "Tom: can you send me the notes from today's lecture please, thanks a lot!!"),
               "", "web.whatsapp.com", False) is None


def test_ai_chat_prompt_is_pre_approved_but_not_deleting():
    ask = browser.needs_ok
    assert ask({"action": "press", "keys": "Enter"}, None, "rich", "claude.ai", True) is None
    assert ask({"action": "click"}, _el(label="Send message"), "", "claude.ai", True) is None
    assert ask({"action": "click"}, _el(label="Delete chat"), "", "claude.ai", True)
    assert ask({"action": "click"}, _el(label="Send message"), "", "claude.ai", False)  # not via ask_ai
    assert ask({"action": "click"}, _el(label="Send"), "", "web.whatsapp.com", True)  # not an AI site


def test_parse_action_and_keys():
    assert browser.parse_action('```json\n{"action": "Click", "ref": 3}\n```') == {"action": "click", "ref": 3}
    assert browser.parse_action('sure: {"action":"done","summary":"ok"} hope that helps')["action"] == "done"
    assert browser.parse_action("no json here")["action"] == "invalid"
    assert browser._keys("ctrl+a") == "Control+A"
    assert browser._keys("shift + enter") == "Shift+Enter"
    assert browser.safe_url("trello.com") == "https://trello.com"
    assert browser.safe_url("javascript:alert(1)") is None
    assert browser.safe_url("file:///C:/x") is None


# ------------------------------------------------------------- real Chrome, scripted model
CHAT = """<!doctype html><title>Chat</title>
<input id="search" placeholder="Search chats">
<div role="button" tabindex="0" id="tom" onclick="document.getElementById('hdr').textContent='Tom'">Tom</div>
<h2 id="hdr">No chat</h2>
<div id="box" contenteditable="true" aria-label="Type a message" style="border:1px solid;min-height:20px"></div>
<button aria-label="Send" onclick="var b=document.getElementById('box');
  var li=document.createElement('li');li.textContent=b.innerText;document.getElementById('sent').appendChild(li);b.innerText=''">&gt;</button>
<ul id="sent"></ul>
<div id="cover-test"><button id="under">Hidden under popup</button></div>
<div style="position:fixed;left:0;top:0;width:1px;height:1px"></div>
<iframe srcdoc="<button>Inside frame</button>"></iframe>
<div id="host"></div>
<script>document.getElementById('host').attachShadow({mode:'open'}).innerHTML='<button>In shadow</button>';
var u=document.getElementById('under').getBoundingClientRect(), o=document.createElement('div');
o.style='position:fixed;background:#fff;left:'+(u.left-5)+'px;top:'+(u.top-5)+'px;width:'+(u.width+10)+'px;height:'+(u.height+10)+'px';
document.body.appendChild(o);</script>"""


@pytest.fixture(scope="module")
def chrome():
    from playwright.sync_api import sync_playwright

    if not browser.chrome_path():
        pytest.skip("Chrome isn't installed")
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        yield b
        b.close()


@pytest.fixture
def page(chrome):
    p = chrome.new_page()
    p.set_content(CHAT)
    p.wait_for_timeout(300)
    yield p
    p.close()


def _ref(obs, label):
    return next(it["ref"] for it in obs["items"] if it["label"] == label)


def test_observe_numbers_what_you_can_use(page):
    obs = browser.observe(page)
    labels = [it["label"] for it in obs["items"]]
    assert "Tom" in labels and "Send" in labels and "Type a message" in labels
    assert "Inside frame" in labels  # iframes
    assert "In shadow" in labels  # web components
    assert "Hidden under popup" not in labels  # covered: can't really be clicked
    box = next(it for it in obs["items"] if it["label"] == "Type a message")
    assert box["editable"] == "rich"
    assert "No chat" in obs["text"]
    assert "[" in browser.describe(obs)


def _script(*steps):
    """A fake model that plays back these steps; each may be a function of the page
    observation (to look up refs)."""
    it = iter(steps)
    seen = []

    def decide(prompt, image, models):
        seen.append(prompt)
        s = next(it)
        return s(prompt) if callable(s) else s

    decide.seen = seen
    return decide


def _ref_in(prompt, label):
    for line in prompt.splitlines():
        if line.startswith("[") and f'"{label}"' in line:
            return int(line[1:line.index("]")])
    raise AssertionError(f"{label} not on the page:\n{prompt}")


def _send_flow(page, answer):
    asked = []

    def confirm(q, d):
        asked.append((q, d))
        return answer

    decide = _script(
        lambda p: {"action": "click", "ref": _ref_in(p, "Tom")},
        lambda p: {"action": "type", "ref": _ref_in(p, "Type a message"), "text": "see you at 6 🙂"},
        lambda p: {"action": "click", "ref": _ref_in(p, "Send"), "final": True,
                   "confirm": 'Send "see you at 6 🙂" to Tom?'},
        {"action": "done", "success": True, "summary": "Sent it to Tom."},
    )
    ctx.cancel.clear()
    result = browser.Task("send Tom a message", decide=decide, confirm=confirm, page=page,
                          status=lambda t: None).run()
    sent = page.eval_on_selector_all("#sent li", "els => els.map(e => e.textContent)")
    return result, sent, asked, decide


def test_message_is_sent_only_after_yes(page):
    result, sent, asked, _ = _send_flow(page, True)
    assert result == "Sent it to Tom."
    assert sent == ["see you at 6 🙂"]
    assert asked == [('Send "see you at 6 🙂" to Tom?', "Message: see you at 6 🙂")]
    assert page.text_content("#hdr") == "Tom"


def test_no_means_nothing_is_sent(page):
    result, sent, asked, _ = _send_flow(page, False)
    assert sent == []
    assert len(asked) == 1
    assert result.startswith("Okay, I didn't do it")


def test_send_button_asks_even_if_model_forgets(page):
    asked = []
    decide = _script(
        lambda p: {"action": "type", "ref": _ref_in(p, "Type a message"), "text": "hi"},
        lambda p: {"action": "click", "ref": _ref_in(p, "Send")},  # no "final" flag
        {"action": "done", "summary": "ok"},
    )
    browser.Task("x", decide=decide, confirm=lambda q, d: asked.append(q) or False, page=page,
                 status=lambda t: None).run()
    assert len(asked) == 1
    assert page.eval_on_selector_all("#sent li", "els => els.length") == 0


def test_bad_refs_and_bad_replies_are_survivable(page):
    decide = _script(
        {"action": "click", "ref": 999},
        {"action": "invalid", "raw": "?"},
        {"action": "done", "summary": "gave up nicely"},
    )
    result = browser.Task("x", decide=decide, page=page, status=lambda t: None).run()
    assert result == "gave up nicely"
    assert "There is no element [999]" in decide.seen[1]


def test_stop_cancels_between_steps(page):
    def decide(prompt, image, models):
        ctx.cancel.set()  # the user says "stop" while it's working
        return {"action": "scroll", "direction": "down"}

    ctx.cancel.clear()
    result = browser.Task("x", decide=decide, page=page, status=lambda t: None).run()
    ctx.cancel.clear()
    assert result.startswith("Stopped")


def test_ask_user_and_login_end_the_task(page):
    r = browser.Task("x", decide=_script({"action": "ask_user", "question": "Which Tom?"}), page=page,
                     status=lambda t: None).run()
    assert "Which Tom?" in r
    r = browser.Task("x", decide=_script({"action": "login_needed", "site": "Trello"}), page=page,
                     status=lambda t: None).run()
    assert "log in to Trello" in r


def test_ask_ai_and_send_message_pick_the_right_place(monkeypatch):
    calls = []
    monkeypatch.setattr(browser, "_run", lambda goal, url="", ai_ok=False: calls.append((goal, url, ai_ok)) or "ok")
    monkeypatch.setattr(browser.WORKER, "run", lambda fn: "")
    browser.ask_ai("what project should I do?", "Claude")
    assert calls[-1][1] == "https://claude.ai/new" and calls[-1][2] is True
    assert "what project should I do?" in calls[-1][0]
    browser.ask_ai("hi", "chat gpt")
    assert calls[-1][1] == "https://chatgpt.com/"
    assert "don't know" in browser.ask_ai("hi", "nosuchbot")
    browser.send_message("Mum", "on my way", "WhatsApp")
    assert calls[-1][1] == "https://web.whatsapp.com/" and calls[-1][2] is False
    assert "on my way" in calls[-1][0]
    seen = {}
    monkeypatch.setattr(desktop, "desktop_task", lambda task, app="", message="": seen.update(app=app, message=message) or "ok")
    browser.send_message("Ploy", "สวัสดี", "line")
    assert seen == {"app": "LINE", "message": "สวัสดี"}


# -------------------------------------------------------------------- desktop agent
def test_desktop_enter_in_a_chat_asks_but_search_doesnt():
    assert desktop.needs_ok_desktop({"action": "press", "keys": "enter"})
    assert desktop.needs_ok_desktop({"action": "type", "text": "hi", "enter": True})
    assert desktop.needs_ok_desktop({"action": "type", "text": "Ploy", "enter": True, "search": True}) is None
    assert desktop.needs_ok_desktop({"action": "click", "label": "Send"})
    assert desktop.needs_ok_desktop({"action": "click", "label": "Ploy"}) is None


def test_desktop_task_runs_and_asks_before_sending():
    did, asked = [], []
    steps = iter([
        {"action": "click", "point": [50, 100], "label": "search box"},
        {"action": "type", "text": "Ploy", "search": True, "enter": True},
        {"action": "type", "text": "on my way"},
        {"action": "press", "keys": "enter", "final": True, "confirm": "Send it to Ploy?"},
        {"action": "done", "summary": "Sent."},
    ])
    ctx.cancel.clear()
    result = desktop.run_task("msg", decide=lambda p, i, m: next(steps),
                              confirm=lambda q, d: asked.append((q, d)) or True,
                              shoot=lambda: (b"jpg", {"left": 0, "top": 0, "width": 2000, "height": 1000}),
                              do=lambda s, g: did.append(s["action"]) or "ok")
    assert result == "Sent."
    assert did == ["click", "type", "type", "press"]
    assert asked == [("Send it to Ploy?", "Message: on my way")]
    assert desktop._point({"point": [500, 250]}, {"left": 0, "top": 0, "width": 2000, "height": 1000}) == (500, 500)


# ----------------------------------------------------- phone: https proxy and voice
@pytest.fixture
def phone(tmp_path):
    from jarvis.phone import PhoneLink

    heard = []

    def on_voice(path, speak):
        with open(path, "rb") as f:
            heard.append((f.read()[:4], speak))
        return "add a card to trello"

    link = PhoneLink(0, token_file=tmp_path / "tok.txt", on_voice=on_voice)
    link.start()
    yield link, heard
    link.stop()


def _get(link, path, headers=None, data=None):
    req = urllib.request.Request(f"http://127.0.0.1:{link.port}{path}", data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_proxied_requests_are_never_the_laptop(phone):
    link, _ = phone
    assert _get(link, "/pair")[0] == 200  # really from the laptop
    # through `tailscale serve` the connection is also from 127.0.0.1, but it's the phone
    assert _get(link, "/pair", {"X-Forwarded-For": "100.101.102.103"})[0] == 403
    assert _get(link, "/pair", {"Tailscale-User-Login": "someone@example.com"})[0] == 403
    code, body = _get(link, "/api/state", {"X-Key": link.token, "X-Forwarded-For": "100.101.102.103"})
    assert code == 200 and json.loads(body)["remote"] is True
    code, body = _get(link, "/api/state", {"X-Key": link.token})
    assert json.loads(body)["remote"] is False and json.loads(body)["voice"] is True


def test_phone_voice_upload(phone):
    link, heard = phone
    clip = b"\x1aE\xdf\xa3" + b"\0" * 2000  # webm magic + padding
    code, body = _get(link, "/api/voice", {"X-Key": link.token, "Content-Type": "audio/webm", "X-Speak": "1"}, clip)
    assert code == 200 and json.loads(body)["text"] == "add a card to trello"
    assert heard == [(b"\x1aE\xdf\xa3", True)]
    assert _get(link, "/api/voice", {"X-Key": "wrong", "Content-Type": "audio/webm"}, clip)[0] == 401
    assert _get(link, "/api/voice", {"X-Key": link.token}, b"x" * 10)[0] == 400
