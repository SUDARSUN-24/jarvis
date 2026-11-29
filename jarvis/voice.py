"""Speaking: Microsoft's free neural voices via edge-tts, with Windows' built-in voice as backup."""
from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import threading

import numpy as np
import sounddevice as sd

log = logging.getLogger("jarvis.voice")

SAMPLE_RATE = 24000


def clean_for_speech(text: str) -> str:
    """Drop markdown, links and emoji so the voice doesn't read symbols aloud."""
    t = re.sub(r"```.*?```", " (code is on the screen) ", text, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)            # [label](url) -> label
    t = re.sub(r"https?://\S+", "the link on screen", t)
    t = re.sub(r"[*_#`>|~]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", t)  # emoji
    return re.sub(r"\s+", " ", t).strip()


def chime(kind: str = "start") -> None:
    """A short beep: rising when listening starts, falling when it stops."""
    freqs = {"start": (660, 990), "stop": (880, 550), "alert": (880, 880)}[kind]
    sr, dur = 24000, 0.09
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    tone = np.concatenate([np.sin(2 * np.pi * f * t) for f in freqs])
    env = np.minimum(1, np.minimum(np.arange(tone.size), np.arange(tone.size)[::-1]) / 300)
    try:
        sd.play((tone * env * 0.25).astype(np.float32), sr)
    except Exception as e:
        log.debug("chime failed: %s", e)


class Voice:
    def __init__(self, voice: str = "en-GB-RyanNeural", rate: str = "+8%"):
        self.voice, self.rate = voice, rate
        self.speaking = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._stop.set()
        try:
            sd.stop()
        except Exception:
            pass

    async def _edge(self, text: str) -> bytes:
        import edge_tts

        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, self.voice, rate=self.rate).stream():
            if chunk["type"] == "audio":
                audio += chunk["data"]
        return bytes(audio)

    def synthesize(self, text: str) -> np.ndarray:
        import miniaudio

        mp3 = asyncio.run(self._edge(text))
        if not mp3:
            raise RuntimeError("edge-tts returned no audio")
        dec = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16,
                               nchannels=1, sample_rate=SAMPLE_RATE)
        return np.frombuffer(dec.samples, dtype=np.int16)

    def say(self, text: str) -> None:
        """Speak and block until done (or stop() is called)."""
        text = clean_for_speech(text)
        if not text:
            return
        with self._lock:
            self._stop.clear()
            self.speaking.set()
            try:
                try:
                    pcm = self.synthesize(text)
                except Exception as e:
                    log.warning("online voice failed (%s), using the Windows voice", e)
                    self._say_offline(text)
                    return
                if self._stop.is_set():
                    return
                sd.play(pcm, SAMPLE_RATE)
                duration = pcm.size / SAMPLE_RATE
                waited = 0.0
                while waited < duration + 0.3 and not self._stop.is_set():
                    sd.sleep(50)
                    waited += 0.05
                sd.stop()
            finally:
                self.speaking.clear()

    def _say_offline(self, text: str) -> None:
        safe = text.replace("'", "''")
        cmd = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis."
               f"SpeechSynthesizer; $s.Speak('{safe}')")
        proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", cmd],
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        while proc.poll() is None:
            if self._stop.is_set():
                proc.kill()
                break
            self._stop.wait(0.1)
