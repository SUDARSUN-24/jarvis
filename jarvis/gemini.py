"""Talking to Gemini on the free tier: a chain of models, each with its own free quota.
When one model's quota runs out (or it's overloaded) it rests and the next one takes over."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger("jarvis.gemini")

# Gemini 3 models refuse tool calls without a "thought signature". Calls made by another
# model (after a switch) don't have one; Google documents this value to skip the check.
SKIP_SIGNATURE = b"skip_thought_signature_validator"


def next_quota_reset(now: datetime | None = None) -> float:
    """Daily free quotas reset at midnight Pacific time (08:00 UTC in winter)."""
    now = now or datetime.now(timezone.utc)
    reset = now.replace(hour=8, minute=0, second=0, microsecond=0)
    if reset <= now:
        reset += timedelta(days=1)
    return reset.timestamp()


def rest_seconds(err: Exception) -> float | None:
    """How long a model should rest after this error, or None if it's not a capacity error."""
    code = getattr(err, "code", None)
    msg = str(err)
    if code == 429:
        if "PerDay" in msg:
            return next_quota_reset() - time.time()
        m = re.search(r"retry in ([\d.]+)s", msg)
        return float(m.group(1)) + 1 if m else 60
    if code in (500, 503, 504):
        return 30  # overloaded or too slow right now
    return None


class Gemini:
    def __init__(self, settings, client, rest_file=None):
        """rest_file: where resting models are remembered, so a restart doesn't spend a call
        on each used-up model again (None = in memory only, as in tests)."""
        self.s = settings
        self.client = client
        self._rest: dict[str, float] = {}
        self._lock = threading.Lock()
        self.rest_file = rest_file
        if rest_file:
            try:
                now = time.time()
                saved = json.loads(rest_file.read_text(encoding="utf-8"))
                self._rest = {m: float(t) for m, t in saved.items() if float(t) > now}
            except (OSError, ValueError, AttributeError, TypeError):
                pass

    @property
    def models(self) -> list[str]:
        return list(dict.fromkeys(self.s.get("models") or []))

    def available(self, prefer: list[str] | None = None) -> list[str]:
        """Models not resting, preferred ones first. If all are resting, try them anyway."""
        order = list(dict.fromkeys((prefer or []) + self.models))
        now = time.time()
        ready = [m for m in order if self._rest.get(m, 0) <= now]
        return ready or sorted(order, key=lambda m: self._rest.get(m, 0))

    def rest(self, model: str, seconds: float) -> None:
        with self._lock:
            self._rest[model] = time.time() + seconds
            saved = {m: t for m, t in self._rest.items() if t > time.time()}
        log.info("resting %s for %.0f s", model, seconds)
        if self.rest_file:
            try:
                self.rest_file.write_text(json.dumps(saved), encoding="utf-8")
            except OSError:
                pass

    def status(self) -> dict[str, str]:
        now = time.time()
        return {m: ("ready" if self._rest.get(m, 0) <= now
                    else f"resting {int(self._rest[m] - now)} s") for m in self.models}

    @staticmethod
    def sign_calls(contents) -> None:
        for c in contents if isinstance(contents, list) else []:
            for p in getattr(c, "parts", None) or []:
                if getattr(p, "function_call", None) and not getattr(p, "thought_signature", None):
                    p.thought_signature = SKIP_SIGNATURE

    def generate(self, contents, config=None, models: list[str] | None = None):
        """Try each model in turn. `models` is consumed: a failing model is removed from it,
        so a caller passing the same list again sticks with the one that worked."""
        models = models if models is not None else self.available()
        last = None
        while models:
            model = models[0]
            self.sign_calls(contents)
            for attempt in range(2):
                try:
                    return self.client.models.generate_content(model=model, contents=contents, config=config)
                except Exception as e:
                    last = e
                    code = getattr(e, "code", None)
                    log.warning("%s failed: %s", model, str(e)[:160])
                    if code in (401, 403):
                        raise  # bad key: another model won't help
                    wait = rest_seconds(e)
                    if wait is not None:
                        self.rest(model, wait)
                        break
                    if code == 400 or code == 404:
                        break  # this model can't do this request: try the next
                    if attempt == 0:
                        time.sleep(1)  # network blip: one quick retry
            models.pop(0)
        if last is None:
            raise RuntimeError("no Gemini models configured")
        raise last
