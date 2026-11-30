"""Settings: defaults merged with config.json, plus the Gemini key from .env."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG_FILE = ROOT / "config.json"

DEFAULTS: dict = {
    "assistant_name": "Jarvis",
    "user_name": "",
    # Tried in order; each model has its own free daily quota (some only 20 requests a day),
    # so a long chain lasts all day. Measured 2026-11-29 with a tool call: 3-flash-preview
    # 1.9 s, flash-lite-latest 1.0 s, 3.1-flash-lite-preview 2.5 s, 4-hydrogen 4.5 s.
    # 2.5 Flash goes last: it's the only one with free Google Search, so save it for that.
    # gemini-flash-latest (3.8) was overloaded and timing out, so it's left out.
    "models": ["gemini-3-flash-preview", "gemini-3.5-flash", "gemini-flash-lite-latest",
               "gemini-3.1-flash-lite-preview", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite",
               "gemini-4-hydrogen", "gemini-2.5-flash"],
    "search_model": "gemini-2.5-flash",
    "wake_word": "hey_jarvis",
    "wake_threshold": 0.5,
    "barge_in_threshold": 0.75,
    "hotkey": "ctrl+alt+j",
    "stop_hotkey": "ctrl+alt+x",
    "whisper_model": "small",
    # "en" is ~2x faster than auto-detect, and auto-detect heard Thai-accented English as Thai.
    # Set "th" to speak Thai, or None to auto-detect (slower).
    "whisper_language": "en",
    "whisper_threads": 8,  # fastest on the i9-13900H in testing (default 4.7 s, 8 = 3.4 s)
    "voice": "en-GB-RyanNeural",
    "speech_rate": "+8%",
    "follow_up": "question",  # "question" | "always" | "never"
    "follow_up_seconds": 6,
    "silence_seconds": 0.9,
    "start_timeout_seconds": 6,
    "max_listen_seconds": 25,
    # "send" = the final step of a browser or desktop task: sending a message, posting, buying,
    # deleting. The steps before it (clicking around, typing a draft) don't ask.
    "confirm": {"delete": True, "power": True, "input": True, "commands": True, "send": True},
    "stay_awake_on_charger": True,  # keep the laptop awake while Jarvis runs and it's plugged in
    "start_with_windows": True,  # a Startup-folder shortcut, so Jarvis is back after a restart
    "search_folders": [
        "~/Desktop", "~/Documents", "~/Downloads", "~/Pictures", "~/Videos", "~/Music",
        "C:/Projects",
    ],
    "history_turns": 20,  # recent exchanges Gemini sees; older ones via recall_conversation
    "my_sites": {},  # name -> URL of your own websites, e.g. {"portfolio": "https://..."}
    "project_folders": ["C:/Projects"],  # project names here are taught to speech recognition
    "extra_hotwords": [],  # more words it should expect to hear (names, places, jargon)
    "phone_enabled": True,  # control Jarvis from a phone on the same Wi-Fi
    "phone_port": 8765,
    "phone_remote_touch": True,  # tap, scroll and type on the laptop from the phone's screen view
    "hud_position": None,  # [x, y]; None = top-right corner
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings(dict):
    """A dict with attribute access: settings.model == settings["model"]."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e

    @property
    def api_key(self) -> str:
        return os.environ.get("GEMINI_API_KEY", "").strip()

    def save_user_value(self, key: str, value) -> None:
        """Persist one value into config.json (e.g. the HUD position)."""
        self[key] = value
        current = {}
        if CONFIG_FILE.exists():
            try:
                current = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
        current[key] = value
        CONFIG_FILE.write_text(json.dumps(current, indent=2), encoding="utf-8")


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    DATA.mkdir(exist_ok=True)
    user = {}
    if CONFIG_FILE.exists():
        try:
            user = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except ValueError as e:
            raise SystemExit(f"config.json is not valid JSON: {e}") from e
    return Settings(_merge(DEFAULTS, user))
