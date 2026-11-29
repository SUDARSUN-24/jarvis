"""Fast tests that need no mic, no network and no API key: python -m pytest"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.context import ctx, parse_yes_no
from jarvis.settings import DEFAULTS, Settings


@pytest.fixture(autouse=True)
def settings():
    ctx.settings = Settings(dict(DEFAULTS))
    ctx.confirm = lambda q, d="": False
    yield ctx.settings


# ---------- every tool must be valid for Gemini ----------

def test_all_tools_build_gemini_declarations():
    from google import genai
    from google.genai import types

    from jarvis.tools import ALL_TOOLS

    client = genai.Client(api_key="test-key")
    names = set()
    for fn in ALL_TOOLS:
        decl = types.FunctionDeclaration.from_callable(client=client._api_client, callable=fn)
        assert decl.name == fn.__name__
        assert decl.description, f"{fn.__name__} needs a docstring"
        names.add(decl.name)
    assert len(names) == len(ALL_TOOLS)


def test_run_tool_never_raises():
    from jarvis.tools import run_tool

    assert "no tool" in run_tool("nope", {})
    assert "bad arguments" in run_tool("set_volume", {"wrong": 1})


# ---------- the brain's tool loop, with a fake Gemini ----------

class FakeModels:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def generate_content(self, model, contents, config):
        self.calls.append(list(contents))
        return self.script.pop(0)


def fake_response(text=None, call=None):
    from google.genai import types

    part = (types.Part.from_function_call(name=call[0], args=call[1]) if call
            else types.Part.from_text(text=text))
    content = types.Content(role="model", parts=[part])
    return SimpleNamespace(candidates=[SimpleNamespace(content=content)],
                           function_calls=[SimpleNamespace(name=call[0], args=call[1])] if call else [],
                           text=text)


def test_brain_runs_tool_then_answers(tmp_path, monkeypatch):
    from jarvis import brain as brain_mod
    from jarvis.tools import memory

    monkeypatch.setattr(memory, "PATH", tmp_path / "memory.json")
    models = FakeModels([fake_response(call=("remember", {"note": "likes valorant"})),
                         fake_response(text="Got it, Valorant it is.")])
    b = brain_mod.Brain(ctx.settings, SimpleNamespace(models=models))
    seen = []
    reply = b.ask("save this: i like valorant", on_tool=lambda n, a: seen.append(n))
    assert reply == "Got it, Valorant it is."
    assert seen == ["remember"]
    assert memory.load_notes() == ["likes valorant"]
    # history keeps the request and the reply as text, with a short tool log
    roles = [c.role for c in b.turns[0]]
    assert roles == ["user", "model"]
    assert "remember" in b.turns[0][1].parts[0].text and "Valorant it is" in b.turns[0][1].parts[0].text
    models.script.append(fake_response(text="Sure."))
    b.ask("thanks")
    assert len(models.calls[-1]) == 3


def test_brain_sticks_to_fallback_for_rest_of_request():
    from jarvis.brain import Brain

    class Overloaded(Exception):
        code = 503

    used = []
    first, second = ctx.settings.models[0], ctx.settings.models[1]
    script = {second: [fake_response(call=("list_reminders", {})), fake_response(text="No reminders.")]}

    class Models:
        def generate_content(self, model, contents, config):
            used.append(model)
            if model == first:
                raise Overloaded("busy")
            return script[model].pop(0)

    b = Brain(ctx.settings, SimpleNamespace(models=Models()))
    assert b.ask("any reminders?") == "No reminders."
    # main model tried once, then every later step stays on the fallback
    assert used == [first, second, second]
    assert b.gemini.status()[first].startswith("resting")


def test_brain_without_key_explains():
    from jarvis.brain import Brain

    assert "API key" in Brain(ctx.settings, None).ask("hi")


def test_system_prompt_has_time_and_slang():
    from jarvis.brain import system_prompt

    p = system_prompt(ctx.settings)
    assert datetime.now().strftime("%Y") in p and "slang" in p


# ---------- yes / no ----------

@pytest.mark.parametrize("text,expected", [
    ("Yes.", True), ("yeah go ahead", True), ("Sure, do it", True), ("bet", True), ("okay", True),
    ("No.", False), ("nah", False), ("no don't", False), ("cancel", False), ("never mind", False),
    ("yes, no wait", False), ("what?", None), ("", None),
])
def test_parse_yes_no(text, expected):
    assert parse_yes_no(text) is expected


def test_stop_phrases():
    from jarvis.main import STOP_PHRASES

    assert STOP_PHRASES.match("Stop.") and STOP_PHRASES.match("never mind")
    assert not STOP_PHRASES.match("stop the music on spotify")


# ---------- apps ----------

def test_match_app():
    from jarvis.tools.apps import App, match_app

    apps = [App("Google Chrome", "app", "c"), App("Visual Studio Code", "app", "v"),
            App("Spotify", "app", "s"), App("Valorant", "epic", "x"), App("Discord", "app", "d"),
            App("Photos", "app", "p"), App("Notepad", "app", "n"), App("Notepad++", "app", "n2")]
    assert match_app("visual studio", apps)[0].name == "Visual Studio Code"
    assert match_app("notepad", apps)[0].name == "Notepad"
    assert match_app("spotfy", apps)[0].name == "Spotify"
    assert match_app("chrome", apps)[0].name == "Google Chrome"
    assert match_app("vs code", apps)[0].name == "Visual Studio Code"
    assert match_app("open the spotify app", apps)[0].name == "Spotify"
    assert match_app("valorant game", apps)[0].name == "Valorant"
    assert match_app("discrod", apps)[0].name == "Discord"
    assert match_app("photoshop", apps)[0] is None


def test_parse_acf():
    from jarvis.tools.apps import parse_acf

    text = '"AppState"\n{\n\t"appid"\t\t"730"\n\t"name"\t\t"Counter-Strike 2"\n}'
    assert parse_acf(text) == ("730", "Counter-Strike 2")


# ---------- files ----------

def make_files(root: Path):
    (root / "sub").mkdir()
    (root / "report final.pdf").write_bytes(b"x" * 10)
    (root / "sub" / "holiday.jpg").write_bytes(b"x" * 20)
    (root / "setup_v2.exe").write_bytes(b"x" * 30)


def test_find_files(tmp_path):
    from jarvis.tools.files import find_files

    make_files(tmp_path)
    assert "report final.pdf" in find_files("report", str(tmp_path))
    assert "holiday.jpg" in find_files("", str(tmp_path), file_type="image")
    out = find_files("", str(tmp_path), sort="largest")
    assert out.index("setup_v2.exe") < out.index("report final.pdf")
    assert "No files matched" in find_files("nothing-like-this", str(tmp_path))


def test_delete_needs_yes(tmp_path, monkeypatch):
    import send2trash

    from jarvis.tools.files import delete_files

    make_files(tmp_path)
    trashed = []
    monkeypatch.setattr(send2trash, "send2trash", lambda p: trashed.append(p))
    target = str(tmp_path / "setup_v2.exe")
    ctx.confirm = lambda q, d="": False
    assert "nothing was deleted" in delete_files([target])
    assert trashed == []
    asked = []
    ctx.confirm = lambda q, d="": asked.append(q) or True
    assert "Moved 1 item" in delete_files([target])
    assert trashed == [target] and "setup_v2.exe" in asked[0]


def test_delete_refuses_protected_and_relative(tmp_path):
    from jarvis.tools.files import delete_files

    ctx.confirm = lambda q, d="": pytest.fail("must not even ask")
    assert "refused" in delete_files([r"C:\Windows\System32\drivers"])
    assert "refused" in delete_files([str(Path.home())])
    assert "refused" in delete_files(["C:\\"])
    assert "not a full path" in delete_files(["notes.txt"])
    assert "doesn't exist" in delete_files([str(tmp_path / "ghost.txt")])


def test_move_never_overwrites(tmp_path):
    from jarvis.tools.files import move_files

    make_files(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "report final.pdf").write_text("keep me")
    out = move_files([str(tmp_path / "report final.pdf"), str(tmp_path / "setup_v2.exe")], str(dest))
    assert "Moved 1" in out and "already exists" in out
    assert (dest / "report final.pdf").read_text() == "keep me"


# ---------- reminders ----------

def test_parse_when():
    from jarvis.tools.reminders import parse_when

    now = datetime(2026, 11, 29, 12, 0)
    assert parse_when("in 10 minutes", now) == now + timedelta(minutes=10)
    assert parse_when("in an hour", now) == now + timedelta(hours=1)
    assert parse_when("2026-11-29T18:30:00", now) == datetime(2026, 11, 29, 18, 30)
    with pytest.raises(ValueError):
        parse_when("whenever", now)


def test_reminder_store(tmp_path):
    from jarvis.tools.reminders import ReminderStore

    s = ReminderStore(tmp_path / "r.json")
    now = datetime(2026, 11, 29, 12, 0)
    s.add("drink water", now - timedelta(minutes=1), "daily")
    s.add("call mum", now + timedelta(hours=1))
    s.add("pizza", now - timedelta(seconds=5))
    due = s.pop_due(now)
    assert sorted(r["message"] for r in due) == ["drink water", "pizza"]
    left = {r["message"]: r for r in s.pending()}
    assert set(left) == {"drink water", "call mum"}  # the daily one comes back tomorrow
    assert datetime.fromisoformat(left["drink water"]["due"]) > now
    assert [r["message"] for r in s.cancel("mum")] == ["call mum"]


def test_set_reminder_rejects_past(monkeypatch, tmp_path):
    from jarvis.tools import reminders

    monkeypatch.setattr(reminders, "STORE", reminders.ReminderStore(tmp_path / "r.json"))
    assert "in the past" in reminders.set_reminder("x", "2020-01-01T10:00:00")
    assert "set for" in reminders.set_reminder("stretch", "in 5 minutes")


# ---------- web, screen, voice ----------

def test_to_url():
    from jarvis.tools.web import to_url

    assert to_url("youtube.com") == "https://youtube.com"
    assert to_url("https://x.com/a?b=1&c=2") == "https://x.com/a?b=1&c=2"
    assert to_url("best pizza near me").startswith("https://www.google.com/search?q=best+pizza")


def test_parse_point():
    from jarvis.tools.screen import parse_point

    assert parse_point('{"found": true, "point": [500, 250], "label": "OK"}')["point"] == [500, 250]
    assert parse_point('```json\n[{"found": true, "point": [1, 2]}]\n```')["point"] == [1, 2]
    assert parse_point('{"found": true}')["found"] is False
    assert parse_point("garbage")["found"] is False


def test_normalise_keys():
    from jarvis.tools.screen import normalise_keys

    assert normalise_keys("Control + Shift + T") == ["ctrl", "shift", "t"]
    assert normalise_keys("windows+d") == ["win", "d"]


def test_clean_for_speech():
    from jarvis.voice import clean_for_speech

    out = clean_for_speech("**Done!** See [the docs](https://x.com) 🚀\n- item one")
    assert out == "Done! See the docs item one"


@pytest.mark.parametrize("heard,expected", [
    ("Hey Jarvis, open Spotify.", "Open Spotify."), ("Hey Jarvis.", ""), ("Jarvis", ""),
    ("yo jarvis what's good", "What's good"), ("Open Chrome", "Open Chrome"),
    ("Tell Jarvis's friend hi", "Tell Jarvis's friend hi"),
])
def test_strip_wake(heard, expected):
    from jarvis.audio import strip_wake

    assert strip_wake(heard) == expected


def test_daily_quota_rests_model_until_reset_and_skips_it_next_time():
    from jarvis.brain import Brain

    class Quota(Exception):
        code = 429

    used = []
    first, second = ctx.settings.models[0], ctx.settings.models[1]

    class Models:
        def generate_content(self, model, contents, config):
            used.append(model)
            if model == first:
                raise Quota("quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
            return fake_response(text="from backup")

    b = Brain(ctx.settings, SimpleNamespace(models=Models()))
    assert b.ask("hi") == "from backup"
    assert b.ask("hi again") == "from backup"
    assert used == [first, second, second]  # the tired model isn't even tried the 2nd time


def test_next_quota_reset_is_8am_utc():
    from datetime import datetime, timezone

    from jarvis.gemini import next_quota_reset

    before = datetime(2026, 11, 29, 7, 0, tzinfo=timezone.utc)
    after = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)
    assert next_quota_reset(before) == datetime(2026, 11, 29, 8, tzinfo=timezone.utc).timestamp()
    assert next_quota_reset(after) == datetime(2026, 11, 30, 8, tzinfo=timezone.utc).timestamp()


def test_calls_from_another_model_get_a_signature():
    from google.genai import types

    from jarvis.gemini import SKIP_SIGNATURE, Gemini

    c = types.Content(role="model", parts=[types.Part.from_function_call(name="x", args={})])
    Gemini.sign_calls([c])
    assert c.parts[0].thought_signature == SKIP_SIGNATURE


def test_watch_screen_announces_when_it_happens(monkeypatch):
    import threading

    from jarvis.tools import screen

    answers = iter(['{"happened": false, "note": "34%"}', '{"happened": true, "note": "Download complete"}'])
    monkeypatch.setattr(screen, "screenshot", lambda: (b"img", {}))
    monkeypatch.setattr(screen, "_vision", lambda prompt, image, json_mode=False: next(answers))
    monkeypatch.setattr(screen.time, "time", lambda: 0)  # never hits the deadline
    said, done = [], threading.Event()
    ctx.gemini = object()
    ctx.announce = lambda t: (said.append(t), done.set())
    real_wait = threading.Event.wait
    monkeypatch.setattr(threading.Event, "wait", lambda self, t=None: real_wait(self, 0.01 if t == 10 else t))
    assert "Watching" in screen.watch_screen("the download finishes", 10, 5)
    assert done.wait(3)
    assert "Download complete" in said[0]
    assert "wasn't watching" in screen.stop_watching()
    ctx.gemini = None


@pytest.mark.parametrize("text,fact", [
    ("remember that my favourite game genre is horror", "My favourite game genre is horror"),
    ("Hey Jarvis, remember I'm vegetarian.", "I'm vegetarian"),
    ("please remember my exam is on friday", "My exam is on friday"),
    ("remember to call mum at 6", None),  # that's a reminder
    ("do you remember what I said?", None),
    ("open chrome", None),
])
def test_remember_request(text, fact):
    from jarvis.brain import remember_request

    assert remember_request(text) == fact


# ---------- instant local commands ----------

@pytest.fixture
def fake_actions(monkeypatch):
    from jarvis import quick
    from jarvis.tools import apps

    did = []
    launched = []

    class FakeApp(apps.App):
        def launch(self):
            launched.append(self.name)

    apps.INDEX.set([FakeApp("Spotify", "app", "s"), FakeApp("Google Chrome", "app", "c"),
                    FakeApp("Discord", "app", "d")])
    monkeypatch.setattr(quick.system, "set_volume", lambda v: did.append(("volume", v)) or f"Volume {v}")
    monkeypatch.setattr(quick.system, "media_control", lambda a: did.append(("media", a)))
    monkeypatch.setattr(quick.system, "power", lambda a: did.append(("power", a)) or f"power {a}")
    monkeypatch.setattr(quick.system, "set_brightness", lambda n: did.append(("brightness", n)) or "ok")
    monkeypatch.setattr(quick.reminders, "set_reminder",
                        lambda msg, when, repeat="none": did.append(("timer", when)) or "Reminder x set for ...")
    monkeypatch.setattr(quick.apps, "close_app", lambda name: did.append(("close", name)) or "Closed 1 window(s)")
    monkeypatch.setattr(quick.weather, "get_weather", lambda place, days=1: (
        "Bangkok, Thailand now (2026-11-29 17:45 local): 31°C, feels like 35°C, cloudy, humidity 50%"))
    yield did, launched
    apps.INDEX.set([])


@pytest.mark.parametrize("said,action", [
    ("volume 30", ("volume", "30")), ("Set the volume to 30%", ("volume", "30")),
    ("turn it up", ("volume", "up")), ("mute", ("volume", "mute")),
    ("next song", ("media", "next")), ("pause", ("media", "pause")),
    ("lock my laptop", ("power", "lock")), ("close my laptop", ("power", "sleep")),
    ("go to sleep", ("power", "sleep")), ("brightness 70", ("brightness", 70)),
    ("set a timer for 10 minutes", ("timer", "in 10 minutes")), ("timer 1 hour", ("timer", "in 1 hours")),
    ("close discord", ("close", "discord")),
])
def test_quick_actions(fake_actions, said, action):
    from jarvis.quick import handle

    did, _ = fake_actions
    assert handle(said)
    assert did == [action]


def test_quick_open_only_when_sure(fake_actions):
    from jarvis.quick import handle

    _, launched = fake_actions
    assert handle("Hey Jarvis, open Spotify please") == "Opening Spotify."
    assert handle("play spotify") == "Opening Spotify."
    for not_simple in ("open youtube", "open chrome and search for cats", "play some lofi",
                       "open my downloads folder", "who won the race last night",
                       "delete the old installers"):
        assert handle(not_simple) is None, not_simple
    assert launched == ["Spotify", "Spotify"]


def test_quick_time_and_weather(fake_actions):
    from jarvis.quick import handle

    assert handle("what time is it?").startswith("It's ")
    assert handle("what's the weather in bangkok") == "In Bangkok it's 31 degrees and cloudy, feels like 35."


def test_quick_reply_skips_gemini_and_is_remembered(fake_actions):
    from jarvis.brain import Brain

    class NoCalls:
        def generate_content(self, **kw):
            pytest.fail("Gemini should not be called for a simple command")

    b = Brain(ctx.settings, SimpleNamespace(models=NoCalls()))
    assert b.ask("volume 40") == "Volume 40"
    assert b.turns[-1][0].parts[0].text == "volume 40"


@pytest.mark.parametrize("heard,expected", [
    ("How are you Jarvis, open my resume.", "Open my resume."),
    ("Hey Jarvis open my portfolio", "Open my portfolio"),
    ("Hey Jarvis.", ""), ("Okay, can he Jarvis?", ""), ("Jarvis's", ""),
    ("Open Spotify", "Open Spotify"),
])
def test_after_wake(heard, expected):
    from jarvis.audio import after_wake

    assert after_wake(heard) == expected


def test_local_urls_open_directly():
    from jarvis.tools.web import to_url

    assert to_url("http://localhost:3000") == "http://localhost:3000"
    assert to_url("localhost:5173/admin") == "http://localhost:5173/admin"
    assert to_url("127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert to_url("sudasun.vercel.app") == "https://sudasun.vercel.app"


def test_hotwords_include_project_names(tmp_path):
    from jarvis.audio import build_hotwords

    (tmp_path / "siam-library").mkdir()
    (tmp_path / "canteenflow").mkdir()
    words = build_hotwords({"project_folders": [str(tmp_path)], "my_sites": {"portfolio": "x"}})
    assert "Siam Library" in words and "Canteenflow" in words and "Vercel" in words


def test_prompt_knows_sites_and_projects(tmp_path):
    from jarvis.brain import system_prompt

    (tmp_path / "siam-library").mkdir()
    s = Settings(dict(DEFAULTS, my_sites={"portfolio": "https://me.vercel.app"},
                      project_folders=[str(tmp_path)]))
    p = system_prompt(s)
    assert "https://me.vercel.app" in p and "siam-library" in p


def test_run_project_matches_misheard_names_and_plans_start(tmp_path, monkeypatch):
    import json as _json

    from jarvis.tools import projects

    (tmp_path / "siam-library").mkdir()
    (tmp_path / "siam-library" / "package.json").write_text(
        _json.dumps({"scripts": {"dev": "next dev", "start": "next start"}}))
    (tmp_path / "tuk-tuk-rush").mkdir()
    (tmp_path / "tuk-tuk-rush" / "package.json").write_text(_json.dumps({"scripts": {"dev": "vite"}}))
    (tmp_path / "portfolio").mkdir()
    (tmp_path / "portfolio" / "index.html").write_text("<h1>hi</h1>")
    monkeypatch.setattr(ctx, "settings", Settings(dict(DEFAULTS, project_folders=[str(tmp_path)])))
    assert projects.find_project("say I'm library website").name == "siam-library"
    assert projects.find_project("zebra app") is None
    p = projects.plan(tmp_path / "siam-library")
    assert p["command"] == "npm install; npm run dev" and p["port"] == 3000
    assert projects.plan(tmp_path / "tuk-tuk-rush")["port"] == 5173
    assert projects.plan(tmp_path / "portfolio")["kind"] == "static"
    # Saying no starts nothing.
    monkeypatch.setattr(projects, "_port_open", lambda port: False)
    monkeypatch.setattr(ctx, "ask_permission", lambda *a: False)
    started = []
    monkeypatch.setattr(projects.subprocess, "Popen", lambda *a, **k: started.append(a))
    assert "said no" in projects.run_project("siam library")
    assert started == []


# ---------- conversation memory ----------

def test_conversation_survives_restart_and_can_be_recalled(tmp_path, fake_actions):
    from jarvis.brain import Brain
    from jarvis.tools import memory

    hist, logf = tmp_path / "history.json", tmp_path / "conversations.jsonl"
    b = Brain(ctx.settings, None, history_file=hist, log_file=logf)
    b.ask("volume 40", source="voice")
    b2 = Brain(ctx.settings, None, history_file=hist, log_file=logf)  # "restart"
    assert len(b2.turns) == 1
    assert b2.turns[0][0].parts[0].text.startswith("[said earlier, ")
    assert b2.turns[0][0].parts[0].text.endswith("volume 40")
    b2.reset()
    assert Brain(ctx.settings, None, history_file=hist).turns == []  # fresh start sticks
    rows = memory.read_log(logf)
    assert rows[0]["user"] == "volume 40" and rows[0]["source"] == "voice"
    old = memory.LOG
    memory.LOG = logf
    try:
        assert "volume 40" in memory.recall_conversation("volume")
        assert "Nothing about" in memory.recall_conversation("pizza")
    finally:
        memory.LOG = old


# ---------- phone link ----------

@pytest.fixture
def phone(tmp_path):
    from jarvis.phone import PhoneLink

    asked = []
    link = PhoneLink(0, actions={"mute": lambda: "Muted."}, token_file=tmp_path / "tok.txt",
                     on_ask=lambda t, speak: asked.append((t, speak)))
    link.start()
    yield link, asked
    link.stop()


def _call(link, path, key=None, body=None):
    import json as _json
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"http://127.0.0.1:{link.port}{path}",
                                 data=_json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Key": key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_phone_needs_the_key(phone):
    import json as _json

    link, asked = phone
    assert _call(link, "/")[0] == 200  # the page itself holds no secrets
    assert _call(link, "/api/state")[0] == 401
    assert _call(link, "/api/ask", "wrong", {"text": "hi"})[0] == 401
    assert asked == []
    code, body = _call(link, "/api/ask", link.token, {"text": "open spotify", "speak": True})
    assert code == 200 and asked == [("open spotify", True)]
    link.add("jarvis", "Opening Spotify.")
    state = _json.loads(_call(link, "/api/state?after=0", link.token)[1])
    assert state["messages"][-1]["text"] == "Opening Spotify."
    assert _json.loads(_call(link, "/api/action", link.token, {"name": "mute"})[1])["result"] == "Muted."
    assert b"<svg" in _call(link, "/pair")[1]  # pairing QR, from the laptop itself


def test_phone_knows_tailscale_addresses(phone):
    import json as _json

    from jarvis.phone import is_tailscale

    assert is_tailscale("100.64.12.34") and is_tailscale("::ffff:100.64.0.9")
    assert not is_tailscale("192.168.1.20") and not is_tailscale("100.128.0.1")
    assert not is_tailscale("nonsense")
    link, _ = phone
    assert _json.loads(_call(link, "/api/state", link.token)[1])["remote"] is False  # loopback
    assert "Anywhere" in link.pair_page()


def test_phone_locks_out_key_guessing(phone):
    link, _ = phone
    for _ in range(5):
        assert _call(link, "/api/state", "guess")[0] == 401
    assert _call(link, "/api/state", link.token)[0] == 429  # even the right key, for a minute


def test_phone_answers_yes_no(phone):
    import json as _json

    link, _ = phone
    got = []
    cid = link.ask_confirm("Delete 3 files?", "a.txt", got.append)
    state = _json.loads(_call(link, "/api/state", link.token)[1])
    assert state["confirm"]["question"] == "Delete 3 files?"
    assert _json.loads(_call(link, "/api/confirm", link.token, {"id": "nope", "yes": True})[1])["ok"] is False
    assert _json.loads(_call(link, "/api/confirm", link.token, {"id": cid, "yes": True})[1])["ok"] is True
    assert got == [True] and link.pending is None


def test_remote_touch_maps_taps_to_real_pixels():
    from jarvis.remote import to_screen

    geo = {"left": 0, "top": 0, "width": 1920, "height": 1200}
    assert to_screen(0.5, 0.5, geo) == (960, 600)
    assert to_screen(0, 0, geo) == (2, 2)  # never the corner: that trips pyautogui's fail-safe
    assert to_screen(1.5, -1, geo) == (1917, 2)
    assert to_screen(0.25, 0.75, {"left": -1920, "top": 0, "width": 1920, "height": 1080}) == (-1440, 809)


def test_phone_remote_touch_endpoints(phone, monkeypatch):
    from jarvis import remote

    link, _ = phone
    did = []
    monkeypatch.setattr(remote, "pointer", lambda *a: did.append(("pointer",) + a))
    monkeypatch.setattr(remote, "type_text", lambda t: did.append(("type", t)))
    monkeypatch.setattr(remote, "press", lambda k: did.append(("key", k)))
    assert _call(link, "/api/pointer", None, {"action": "click", "x": .5, "y": .5})[0] == 401
    assert _call(link, "/api/pointer", link.token, {"action": "click", "x": .5, "y": .25})[0] == 200
    assert _call(link, "/api/type", link.token, {"text": "hello"})[0] == 200
    assert _call(link, "/api/key", link.token, {"keys": "enter"})[0] == 200
    assert _call(link, "/api/pointer", link.token,
                 {"action": "swipe", "x": .5, "y": .5, "dx": 0, "dy": -.1})[0] == 200
    assert did == [("pointer", "click", .5, .25, 0, None, None, None, None), ("type", "hello"),
                   ("key", "enter"), ("pointer", "swipe", .5, .5, 0, None, None, 0.0, -.1)]
    link.remote_enabled = False
    assert _call(link, "/api/pointer", link.token, {"action": "click", "x": .5, "y": .5})[0] == 403
    assert len(did) == 4


def test_remote_swipe_follows_the_finger():
    from jarvis.remote import swipe_wheel

    geo = {"left": 0, "top": 0, "width": 1920, "height": 1200}
    assert swipe_wheel(0, -0.25, geo) == (-360, 0)  # finger up a quarter: page scrolls down 300 px
    assert swipe_wheel(0, 0.25, geo, 1.5) == (240, 0)  # 150% scaling: fewer wheel units
    assert swipe_wheel(-0.1, 0, geo) == (0, 230)  # finger left: page scrolls right
    assert swipe_wheel(0, 99, geo)[0] == 4320  # clamped


def test_remote_swipe_sends_whole_notches():
    from jarvis.remote import notches

    assert notches(70, 0, now=100) == (0, 0)  # less than a notch: kept for the next step
    assert notches(70, 0, now=100.1) == (120, 0)  # 140 so far: one notch, 20 carried
    assert notches(-250, 0, now=100.2) == (-120, 0)  # 20 - 250 = -230
    assert notches(0, -130, now=100.3) == (0, -120)
    assert notches(100, 0, now=105) == (0, 0)  # a second later the leftovers are dropped


def test_remote_rejects_bad_input():
    from jarvis import remote

    with pytest.raises(ValueError):
        remote.pointer("explode", .5, .5)
    with pytest.raises(ValueError):
        remote.press("ctrl+notakey")
