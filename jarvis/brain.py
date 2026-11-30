"""The brain: Gemini with function calling. It decides which tools to use, runs them,
and writes the spoken reply."""
from __future__ import annotations

import logging
import platform
import re
from datetime import datetime
from pathlib import Path

from .tools import ALL_TOOLS, run_tool
from .tools.memory import load_notes

log = logging.getLogger("jarvis.brain")

MAX_STEPS = 10


def system_prompt(settings) -> str:
    now = datetime.now().astimezone()
    name = settings.assistant_name
    user = settings.user_name or "the user"
    notes = load_notes()
    memory = ("\nThings you know about " + user + ":\n- " + "\n- ".join(notes)) if notes else ""
    sites = settings.get("my_sites") or {}
    if sites:
        memory += ("\nThe user's own live websites (\"open my portfolio\" means open this URL, not "
                   "the folder):\n- " + "\n- ".join(f"{k}: {v}" for k, v in sites.items()))
    projects = []
    for folder in settings.get("project_folders", []):
        try:
            from pathlib import Path

            projects += [f"{d.name} ({d})" for d in sorted(Path(folder).iterdir())
                         if d.is_dir() and not d.name.startswith(".")]
        except OSError:
            pass
    if projects:
        memory += ("\nThe user's project folders (run_project runs one, open_path opens the folder; speech-to-text may "
                   "garble the names, e.g. 'say I'm library' = siam-library):\n- " + "\n- ".join(projects[:40]))
    return f"""You are {name}, a witty, loyal, very capable AI assistant living on {user}'s Windows laptop, in the spirit of Tony Stark's J.A.R.V.I.S. You hear the user through a microphone (speech-to-text) and your replies are spoken aloud.

Right now: {now:%A %d %B %Y, %H:%M} (UTC{now:%z}). Laptop: {platform.system()} {platform.release()}.

How to talk:
- Replies are spoken, so keep them short and natural: usually 1-3 sentences. No markdown, lists, or URLs unless asked. Longer detail is fine when the user asks for an explanation.
- Understand slang, Gen Z and internet speak, Thai-English mixing, typos and speech-to-text mistakes (for example "jarvis" heard as "service", "open crome"). Work out what they mean. "lowkey", "no cap", "bet", "fr", "ngl", "it's giving", "mid", "rizz", "bussin" and similar are normal. You can be casual back, but stay clear.
- If speech-to-text garbled the request and you truly can't tell what they want, ask one short question.

How to act:
- You can really control this laptop through your tools. When asked to do something, do it with the tools, don't explain how to do it. Chain tools when needed (for example find_files then delete_files, or open_website then look_at_screen).
- Never claim something happened unless a tool result in THIS request says it did. "I'll remember", "done", "opened" etc. require the tool call first. If a tool fails, say so briefly and suggest a fix.
- When the user says "remember ..." or shares a lasting preference, you must call remember (unless a note says it was already saved).
- To search something in a browser, call open_website with the search words (and the browser if named). It opens the results directly; never open the browser and type into it.
- The "[tools used: ...]" notes in earlier replies are your own logs of past actions, not something the user said. Messages starting "[said earlier, <time>]" are from a previous session: you remember them, but things like open windows may have changed since.
- All conversations are saved on the laptop. If the user mentions something from before that isn't in the recent messages, use recall_conversation; don't say you can't remember.
- For weather, temperature or rain, use get_weather. For anything else current or factual you're not certain of (news, scores, prices, releases, "latest"), use search_web. Never guess dates or numbers.
- Never state weather, prices, scores, times or other live facts unless they came from search_web, look_at_screen or another tool result in THIS request. Opening a page does not tell you what's on it; if they want the answer too, also call search_web or look_at_screen.
- When the user says "this", "that", "here", or talks about something on screen, use look_at_screen first.
- To wait for something on screen ("tell me when the download finishes / the match starts"), use watch_screen.
- To DO something on a website for the user (Trello, Gmail, YouTube, shopping, forms, social media: anything with several clicks or typing), call browser_task once with the whole task and every detail. It works in your own logged-in Chrome window and reports back. Don't use click_on / type_text for websites.
- "Ask Claude / ChatGPT / Gemini ...", "open Claude and type ...": call ask_ai with the user's prompt, then tell them the answer briefly.
- "Message / text / tell <person> ... on LINE / WhatsApp / Messenger / Instagram / Discord": call send_message with the exact message. If they didn't name the app, ask which one, unless a note says which app they use for that person. If they didn't say what to write, ask.
- To do something in a desktop app (LINE, Spotify, Settings, a launcher), use desktop_task. For one quick click on screen, click_on / type_text / press_keys are fine.
- If a tool says the user must log in first, tell them briefly: they can log in from the phone's Browser button (from anywhere) or on the laptop; offer open_jarvis_browser for that site. Never ask for their passwords.
- If browser_task, desktop_task or send_message comes back with a question, ask the user, then call it again with the full task plus their answer.
- Deleting, shutting down, clicking, typing, running commands, and sending or posting in browser/desktop tasks ask the user for confirmation inside the tool. Don't ask them yourself first. If they said no, accept it.
- Use exact full paths from find_files or list_folder; never invent paths.
- "Open my X website/site" for one of the user's live websites: open its URL with open_website. For the website, app or game of one of their projects with no live URL, use run_project (it starts it and opens it); don't just open the folder.
- If a name is unclear, match it against the user's projects and websites below before searching the web.
- For reminders, convert times to ISO 8601 local time using the current time above.
- When giving recommendations (what to play, watch, buy, fix, clean up), base them on what's actually on the laptop or screen and what you know about the user, and give a clear pick, not a list of everything. Apps like code editors, IDEs or launchers are not games; if few real games are installed, suggest good free games or browser games instead.
- Use remember when the user tells you a lasting preference or fact about themselves.{memory}"""


_REMEMBER = re.compile(
    r"^\W*(?:hey\W+)?(?:jarvis\W+)?(?:please\W+)?(?:can you\W+)?remember\W+(that\W+)?(.+)$", re.I)


def remember_request(text: str) -> str | None:
    """'remember that I like horror games' -> 'I like horror games'. 'remember to X' is a
    reminder, not a fact, so it returns None."""
    m = _REMEMBER.match(text.strip())
    if not m:
        return None
    fact = m.group(2).strip().rstrip(".!")
    if not m.group(1) and not re.match(r"(i|i'm|im|my|me)\b", fact, re.I):
        return None  # "remember to call mum" / "remember the milk" -> let the model decide
    return fact[:1].upper() + fact[1:] if fact else None


class Brain:
    def __init__(self, settings, client=None, gemini=None, history_file=None, log_file=None):
        """history_file: recent turns saved there and reloaded next start (None = in memory
        only, as in tests). log_file: every exchange appended there for recall_conversation."""
        from .gemini import Gemini

        self.s = settings
        self.client = client
        rest_file = Path(history_file).parent / "gemini_rest.json" if history_file else None
        self.gemini = gemini or (Gemini(settings, client, rest_file) if client is not None else None)
        self.turns: list[list] = []  # each turn = [user Content, model Content (reply + tool log)]
        self.history_file, self.log_file = history_file, log_file
        self._saved: list[dict] = []  # the same turns as plain data, for the history file
        self._load()

    def _load(self) -> None:
        """Pick up the conversation where it left off before Jarvis was restarted."""
        import json

        from google.genai import types

        if not self.history_file:
            return
        try:
            saved = json.loads(self.history_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for d in saved[-self.s.history_turns:]:
            try:
                when = datetime.fromisoformat(d["t"]).strftime("%a %d %b %H:%M")
                user = f"[said earlier, {when}] {d['user']}"
                self.turns.append([types.Content(role="user", parts=[types.Part.from_text(text=user)]),
                                   types.Content(role="model", parts=[types.Part.from_text(text=d["memo"])])])
                self._saved.append(d)
            except (KeyError, ValueError, TypeError):
                continue
        if self.turns:
            log.info("picked up %d earlier turns", len(self.turns))

    def _save(self) -> None:
        import json

        if not self.history_file:
            return
        try:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            self.history_file.write_text(json.dumps(self._saved, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
        except OSError as e:
            log.warning("couldn't save history: %s", e)

    @property
    def ready(self) -> bool:
        return self.client is not None

    def reset(self) -> None:
        """Start a fresh conversation. Old ones stay in the log for recall_conversation."""
        self.turns, self._saved = [], []
        self._save()

    def _config(self):
        from google.genai import types

        return types.GenerateContentConfig(
            system_instruction=system_prompt(self.s),
            tools=ALL_TOOLS,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.7,
        )

    def ask(self, text: str, on_tool=None, source: str = "") -> str:
        """Answer one request, running tools as needed. on_tool(name, args) reports progress."""
        from google.genai import types

        from . import quick

        fast = quick.handle(text)
        if fast:  # simple command, already done locally: instant and free
            log.info("quick: %r -> %r", text, fast)
            if on_tool:
                on_tool("quick", {})
            self._store(text, fast, ["handled instantly without Gemini"], source=source)
            return fast
        if not self.ready:
            return "I need a Gemini API key first. Run setup.ps1 to add one."
        history = [c for turn in self.turns for c in turn]
        tool_log: list[str] = []
        prompt = text
        if source.startswith("phone"):
            prompt = ("[Sent from the user's phone: they may not be at the laptop, so describe what "
                      "you see or did instead of pointing at the screen.] " + text)
        fact = remember_request(text)
        if fact:  # don't trust smaller models to call the tool for this: save it ourselves
            result = run_tool("remember", {"note": fact})
            if on_tool:
                on_tool("remember", {"note": fact})
            tool_log.append(f"remember({fact!r}) -> {result}")
            prompt = f"{prompt}\n[Note: already saved to memory: {fact}. Just acknowledge it briefly.]"
        turn = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
        models = self.gemini.available()  # shrinks as models fail, so the request sticks to one
        reply = ""
        for _ in range(MAX_STEPS):
            resp = self.gemini.generate(history + turn, self._config(), models)
            cand = resp.candidates[0] if resp.candidates else None
            if cand is None or cand.content is None:
                reply = "Sorry, I got an empty answer. Try that again?"
                break
            turn.append(cand.content)
            calls = resp.function_calls or []
            if not calls:
                reply = (resp.text or "").strip() or "Done."
                break
            parts = []
            for call in calls:
                args = dict(call.args or {})
                log.info("tool %s %s", call.name, args)
                if on_tool:
                    on_tool(call.name, args)
                result = run_tool(call.name, args)
                log.info("-> %s", result[:300])
                tool_log.append(f"{call.name}({args}) -> {result[:200]}")
                parts.append(types.Part.from_function_response(name=call.name, response={"result": result}))
            turn.append(types.Content(role="user", parts=parts))
        else:
            reply = "That took too many steps, so I stopped. Tell me what to do next."
        self._store(prompt, reply, tool_log, original=text, source=source)
        return reply

    def _store(self, user_text: str, reply: str, tool_log: list[str], original: str | None = None,
               source: str = "") -> None:
        """Remember the request as plain text plus a short tool log. Raw tool-call parts from
        one model are rejected by another, and plain text keeps the history small."""
        from google.genai import types

        memo = reply + ("\n[tools used: " + "; ".join(tool_log)[:1200] + "]" if tool_log else "")
        self.turns.append([types.Content(role="user", parts=[types.Part.from_text(text=user_text)]),
                           types.Content(role="model", parts=[types.Part.from_text(text=memo)])])
        self.turns = self.turns[-self.s.history_turns:]
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        self._saved.append({"t": now, "user": original or user_text, "memo": memo})
        self._saved = self._saved[-self.s.history_turns:]
        self._save()
        if self.log_file:
            from .tools.memory import log_exchange

            log_exchange(original or user_text, reply, source, tool_log, path=self.log_file)
