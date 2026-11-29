"""Listening: always-on 'Hey Jarvis' wake word, recording until you stop talking, and
local Whisper speech-to-text. Audio never leaves the laptop at this stage."""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

log = logging.getLogger("jarvis.audio")

RATE = 16000
FRAME = 1280  # 80 ms, the chunk size openWakeWord expects

# Things Whisper "hears" in silence or noise. Treat these as nothing.
HALLUCINATIONS = {"", "you", "thank you", "thanks for watching", "thank you for watching",
                  "bye", "okay", ".", "uh", "um", "hmm", "so", "subtitles by the amara.org community"}


@dataclass
class CaptureRequest:
    start_timeout: float
    callback: Callable[[str], None]
    beep: bool = True
    keep_audio: bool = False  # after a wake word: keep what was said straight after it
    preroll: list = field(default_factory=list)  # audio from just before (holds "Hey Jarvis")
    done: threading.Event = field(default_factory=threading.Event)


WAKE_NAME = re.compile(r"\b(jarvis|jarvi|jarvas|jervis|javis|jarvez|jarviz|charvis|garvis)\b", re.I)
# Words Whisper should expect: the name, slang, and apps people name a lot.
HOTWORDS = ("Jarvis, lowkey, highkey, no cap, fr, ngl, bussin, rizz, mid, bet, sus, slay, vibe, "
            "bro, lofi, YouTube, Spotify, Discord, VS Code, Valorant")
MIN_SPEECH = 0.45  # seconds; shorter blips before a pause don't count as a request
_LEADING_WAKE = re.compile(r"^\W*((hey|hi|ok|okay|yo)\W+)?(jarvis|javis|jervis|jarvi)\b\W*", re.I)


def strip_wake(text: str) -> str:
    """'Hey Jarvis, open Spotify' -> 'open Spotify'; 'Hey Jarvis.' -> ''."""
    out = _LEADING_WAKE.sub("", text, count=1).strip()
    return out[:1].upper() + out[1:] if out else ""


def after_wake(text: str) -> str:
    """Keep only what was said after the last 'Jarvis': 'how are you Jarvis, open my resume'
    -> 'Open my resume'. Without the name in it, just tidy the start."""
    hits = list(WAKE_NAME.finditer(text))
    if not hits:
        return strip_wake(text)
    out = text[hits[-1].end():].lstrip(" ,.!?;:-'’s").strip()
    if len(re.sub(r"\W", "", out)) < 2:
        return ""
    return out[:1].upper() + out[1:]


def build_hotwords(settings) -> str:
    """The slang list plus the user's own words: project folder names, sites, extras."""
    words = [HOTWORDS, "Vercel, Netlify, GitHub, localhost, portfolio, README"]
    for folder in settings.get("project_folders", ["C:/Projects"]):
        try:
            names = sorted(d.name for d in Path(folder).iterdir()
                           if d.is_dir() and not d.name.startswith((".", "_")))
        except OSError:
            continue
        words += [re.sub(r"[-_]+", " ", n).title() for n in names[:30]]
    words += list(settings.get("my_sites", {}) or {})
    words += list(settings.get("extra_hotwords", []) or [])
    return ", ".join(dict.fromkeys(w for w in words if w))


SPEECH_ON = 0.5   # voice-detector probability that counts as talking
SPEECH_OFF = 0.35  # below this counts as a pause


VERIFY_FLOOR = 0.15  # wake scores between this and the threshold get a second opinion


class Transcriber:
    def __init__(self, model_name: str = "small", language: str | None = "en", threads: int = 8,
                 hotwords: str | None = None):
        self.model_name, self.language, self.threads = model_name, language, threads
        self.hotwords = hotwords or HOTWORDS
        self._model = None

    def load(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            log.info("loading Whisper %s", self.model_name)
            try:  # already downloaded: start without touching the internet
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                           cpu_threads=self.threads, local_files_only=True)
            except Exception:
                log.info("downloading Whisper %s once (~250-500 MB)", self.model_name)
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                           cpu_threads=self.threads)
        return self._model

    def transcribe(self, audio: np.ndarray) -> str:
        """audio: int16 or float32 mono at 16 kHz."""
        if audio.dtype == np.int16:
            audio = audio.astype(np.float32) / 32768.0
        model = self.load()
        segments, _info = model.transcribe(
            audio, language=self.language, beam_size=5, vad_filter=True,
            condition_on_previous_text=False, hotwords=self.hotwords,
        )
        text = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.7).strip()
        if text.lower().strip(" .!?,") in HALLUCINATIONS:
            return ""
        return text

    def quick(self, audio: np.ndarray) -> str:
        """Fast, rough transcription of a short clip (for checking the wake word)."""
        if audio.dtype == np.int16:
            audio = audio.astype(np.float32) / 32768.0
        segments, _ = self.load().transcribe(audio, beam_size=1, vad_filter=False, language=self.language,
                                             condition_on_previous_text=False, hotwords="Jarvis")
        return " ".join(s.text for s in segments)


class Listener:
    """Owns the microphone. Runs on its own thread.

    on_wake(): called when 'Hey Jarvis' is heard (before recording starts).
    on_text(text): called with what was said after the wake word or hotkey.
    """

    def __init__(self, settings, transcriber: Transcriber, on_text, on_wake=None,
                 on_state=None, is_speaking=None, on_barge_in=None):
        self.s = settings
        self.stt = transcriber
        self.on_text = on_text
        self.on_wake = on_wake or (lambda: None)
        self.on_state = on_state or (lambda state: None)
        self.is_speaking = is_speaking or (lambda: False)
        self.on_barge_in = on_barge_in or (lambda: None)
        self.muted = False
        self.wake_enabled = True
        self.level = 0.0  # mic loudness 0..1 for the HUD
        self._frames: queue.Queue[np.ndarray] = queue.Queue(maxsize=400)
        self._pending: CaptureRequest | None = None
        self._lock = threading.Lock()
        self._oww = None
        self._vad = None  # Silero voice detector: tells talking from noise far better than loudness
        self._levels: deque[float] = deque(maxlen=75)  # recent loudness, for the energy fallback
        self._noise = 150.0
        self._stream = None
        self._last_wake = 0.0
        self._recent: deque[np.ndarray] = deque(maxlen=25)  # last 2 s, for wake checks
        self._suspect = 0  # frames left before a borderline wake score is double-checked
        self._last_verify = 0.0

    # ----- set-up -----
    def load_wake_word(self):
        import openwakeword
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        name = self.s.wake_word
        if name in openwakeword.MODELS:
            download_models(model_names=[name])
        self._oww = Model(wakeword_models=[name], inference_framework="onnx")
        log.info("wake word ready: %s", name)
        try:
            from openwakeword.vad import VAD

            self._vad = VAD()
            log.info("voice detector ready")
        except Exception as e:
            log.warning("voice detector unavailable, using loudness instead: %s", e)

    def start(self):
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                                      blocksize=FRAME, callback=self._on_audio)
        self._stream.start()
        threading.Thread(target=self._run, daemon=True, name="listener").start()

    def _on_audio(self, indata, frames, t, status):
        try:
            self._frames.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    # ----- requests from other threads -----
    def request_capture(self, callback=None, start_timeout: float | None = None, beep: bool = True):
        """Record the next thing the user says (hotkey, follow-up, or a yes/no question)."""
        req = CaptureRequest(start_timeout or self.s.start_timeout_seconds,
                             callback or self.on_text, beep)
        with self._lock:
            self._pending = req
        return req

    # ----- main loop -----
    def _drain(self):
        while not self._frames.empty():
            try:
                self._frames.get_nowait()
            except queue.Empty:
                break

    def _rms(self, frame: np.ndarray) -> float:
        return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))

    def _run(self):
        while True:
            frame = self._frames.get()
            rms = self._rms(frame)
            self.level = min(1.0, rms / 4000)
            with self._lock:
                req, self._pending = self._pending, None
            if req:
                self._capture(req)
                continue
            if self.muted or not self.wake_enabled or self._oww is None:
                continue
            speaking = self.is_speaking()
            if not speaking:  # the quiet moments (20th percentile) = the room's background level
                self._levels.append(rms)
                self._noise = float(np.percentile(self._levels, 20))
            self._recent.append(frame)
            score = max(self._oww.predict(frame).values(), default=0.0)
            threshold = self.s.barge_in_threshold if speaking else self.s.wake_threshold
            fire = score >= threshold
            if not fire and not speaking:
                if score >= VERIFY_FLOOR and self._suspect == 0 and time.time() - self._last_verify > 1.5:
                    self._suspect = 5  # let the word finish (~0.4 s), then check it
                elif self._suspect:
                    self._suspect -= 1
                    if self._suspect == 0:
                        self._last_verify = time.time()
                        fire = self._verify()
            if fire and time.time() - self._last_wake > 1.5:
                self._last_wake = time.time()
                self._suspect = 0
                self._oww.reset()
                if speaking:
                    self.on_barge_in()
                self.on_wake()
                # Hand over the last 2 s too: if the command came straight after the name
                # ("Hey Jarvis open my resume"), its first words are already in there.
                self._capture(CaptureRequest(self.s.start_timeout_seconds, self.on_text,
                                             keep_audio=True, preroll=list(self._recent)))
                self._recent.clear()

    def _verify(self) -> bool:
        """Second opinion for a borderline wake score: did Whisper hear 'Jarvis'?"""
        try:
            heard = self.stt.quick(np.concatenate(list(self._recent)))
        except Exception as e:
            log.debug("wake verify failed: %s", e)
            return False
        ok = bool(WAKE_NAME.search(heard))
        log.info("wake double-check heard %r -> %s", heard.strip(), "wake" if ok else "ignore")
        return ok

    def _capture(self, req: CaptureRequest):
        """Record until a pause in speech, then transcribe and hand over the text."""
        text = ""
        try:
            if not req.keep_audio:
                self._drain()  # throw away anything said before the hotkey / question
            if req.beep:
                from .voice import chime

                chime("start")
                if not req.keep_audio:
                    time.sleep(0.2)
                    self._drain()  # don't record the beep
            self.on_state("listening")
            preroll = req.preroll
            for _round in range(2):
                audio = self._record(req.start_timeout, MIN_SPEECH if req.keep_audio and not preroll
                                     else 0.0, preroll)
                if audio is None:
                    break
                self.on_state("transcribing")
                heard = self.stt.transcribe(audio)
                text = after_wake(heard) if preroll else strip_wake(heard)
                if text or not req.keep_audio:
                    break
                preroll = []  # that was just "Hey Jarvis": now listen for the request itself
                self.on_state("listening")
        except Exception as e:
            log.error("capture failed: %s", e)
        finally:
            if self._oww is not None:
                self._oww.reset()
            self._drain()
        log.info("heard: %r", text)
        try:
            req.callback(text)
        except Exception as e:
            log.error("capture callback failed: %s", e)
        finally:
            req.done.set()

    def _speech_prob(self, frame: np.ndarray, rms: float) -> float:
        """0..1: how likely this 80 ms frame is someone talking."""
        if self._vad is not None:
            try:
                return float(self._vad.predict(frame, 640))
            except Exception:
                pass
        level = min(max(self._noise * 3.0, 350.0), 1500.0)  # fallback: loudness vs. the room
        return 1.0 if rms > level else 0.0

    def _record(self, start_timeout: float, min_speech: float = 0.0,
                preroll: list | None = None) -> np.ndarray | None:
        pre = deque(maxlen=8)  # keep ~0.6 s before speech starts so the first word isn't cut
        chunks: list[np.ndarray] = list(preroll or [])
        started = bool(chunks)
        silence = 0.0
        waited = 0.0
        total = 0.0
        step = FRAME / RATE
        if self._vad is not None:
            self._vad.reset_states()
            for f in chunks[-6:]:  # let the detector hear the lead-in so it's in step
                self._vad.predict(f, 640)
        while True:
            try:
                frame = self._frames.get(timeout=1.0)
            except queue.Empty:
                return None
            rms = self._rms(frame)
            self.level = min(1.0, rms / 4000)
            total += step
            p = self._speech_prob(frame, rms)
            if not started:
                pre.append(frame)
                waited += step
                if p >= SPEECH_ON:
                    started = True
                    chunks.extend(pre)
                elif waited > start_timeout:
                    return None
                continue
            chunks.append(frame)
            silence = silence + step if p < SPEECH_OFF else 0.0
            if silence >= self.s.silence_seconds:
                spoken = len(chunks) * step - silence
                if spoken < min_speech and total < start_timeout:
                    # a click or the tail of "Jarvis", not a request: keep waiting
                    started, chunks, silence = False, [], 0.0
                    pre.clear()
                    continue
                break
            if total > self.s.max_listen_seconds:
                break
        return np.concatenate(chunks) if chunks else None
