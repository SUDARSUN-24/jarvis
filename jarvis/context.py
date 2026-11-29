"""Shared state the tools need: settings, the HUD, the voice, a confirm() hook.

main.py fills this in at start-up. Tests swap in fakes.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger("jarvis")


class Context:
    def __init__(self):
        self.settings = None
        self.genai_client = None  # google.genai.Client
        self.gemini = None  # jarvis.gemini.Gemini: the model chain, shared by the brain and tools
        self.say: Callable[[str], None] = lambda text: None
        self.status: Callable[[str], None] = lambda text: None  # short HUD line
        self.confirm: Callable[[str, str], bool] = lambda question, detail="": False
        # say something on its own (not as a reply), e.g. when a screen watch spots its target
        self.announce: Callable[[str], None] = lambda text: None
        # set by "stop" / the stop hotkey / the phone's Stop button: long tasks (browser and
        # desktop agents) check it every step and stop
        self.cancel = threading.Event()

    def needs_confirm(self, kind: str) -> bool:
        if self.settings is None:
            return True
        return bool(self.settings.get("confirm", {}).get(kind, True))

    def ask_permission(self, kind: str, question: str, detail: str = "") -> bool:
        """Ask the user before a risky action, unless config turns that kind off."""
        if not self.needs_confirm(kind):
            return True
        return self.confirm(question, detail)


ctx = Context()


YES_WORDS = {
    "yes", "yeah", "yep", "yup", "ya", "yah", "sure", "ok", "okay", "confirm", "confirmed",
    "affirmative", "correct", "proceed", "go", "absolutely", "definitely", "aight", "bet",
    "fine", "please",
}
NO_WORDS = {"no", "nope", "nah", "cancel", "stop", "don't", "dont", "negative", "wait", "abort"}
YES_PHRASES = ("do it", "go ahead", "go for it", "send it", "sounds good", "of course", "why not")


def parse_yes_no(text: str) -> bool | None:
    """True for yes, False for no, None if unclear. 'No' wins over 'yes'."""
    t = text.lower().replace(",", " ").replace(".", " ").replace("!", " ").replace("?", " ")
    words = set(t.split())
    if words & NO_WORDS or "never mind" in t or "not now" in t:
        return False
    if words & YES_WORDS or any(p in t for p in YES_PHRASES):
        return True
    return None
