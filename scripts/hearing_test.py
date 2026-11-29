"""Hearing test: speaks test phrases in several accents (with and without background noise),
runs them through Jarvis's speech-to-text, and scores how much it got right.

  .venv\\Scripts\\python scripts\\hearing_test.py              # default model
  .venv\\Scripts\\python scripts\\hearing_test.py --model base small
  .venv\\Scripts\\python scripts\\hearing_test.py --record      # test YOUR voice with the mic

Synthetic voices are cleaner than a real person in a room, so treat the score as a best
case and use --record to test the real thing.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.audio import Transcriber  # noqa: E402
from jarvis.voice import Voice  # noqa: E402

PHRASES = [
    "open chrome and search for the weather in bangkok",
    "close spotify",
    "put my laptop to sleep",
    "remind me to call mum at six thirty tonight",
    "delete the old installers in my downloads folder",
    "what's on my screen right now",
    "click the blue sign in button",
    "open youtube and play some lofi music",
    "turn the volume down to thirty percent",
    "set a timer for ten minutes",
    "what's the latest news about the iphone",
    "find the pdf i downloaded yesterday",
    "open visual studio code",
    "how much battery do i have left",
    "yo jarvis what's good",
    "no cap that was bussin",
    "lowkey i'm kinda bored ngl what should i play",
    "bro open discord fr",
    "this song is mid skip it",
    "it's giving main character energy",
    "can you type hello everyone and press enter",
    "who won the football match last night",
    "move all the screenshots on my desktop into a new folder",
    "scroll down a bit",
    "shut down the laptop",
    "yes go ahead",
    "nah cancel that",
    "what's the price of bitcoin today",
    "open my canteenflow project folder",
    "recommend me a good movie for tonight",
]
VOICES = ["en-US-GuyNeural", "en-GB-RyanNeural", "en-IN-NeerjaNeural", "en-US-AriaNeural",
          "th-TH-NiwatNeural"]  # the Thai voice reads English with a Thai accent

NUM = {"6:30": "six thirty", "6.30": "six thirty", "630": "six thirty", "10": "ten",
       "30": "thirty", "6": "six"}


def norm(text: str) -> list[str]:
    t = text.lower().replace("%", " percent").replace("-", " ")
    t = re.sub(r"[^\w\s']", " ", t)
    words = []
    for w in t.split():
        words += NUM.get(w, w).split()
    fix = {"lo": "lo", "fi": "fi", "mom": "mum", "visual": "visual"}
    words = [fix.get(w, w) for w in words]
    return " ".join(words).replace("lo fi", "lofi").replace("lo-fi", "lofi").split()


def wer(ref: list[str], hyp: list[str]) -> float:
    d = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, d[0] = d[0], i
        for j, h in enumerate(hyp, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r != h))
            prev, d[j] = d[j], cur
    return d[len(hyp)] / max(1, len(ref))


def to_16k(pcm24: np.ndarray) -> np.ndarray:
    from scipy.signal import resample_poly

    return resample_poly(pcm24.astype(np.float32) / 32768.0, 2, 3).astype(np.float32)


def add_noise(audio: np.ndarray, snr_db: float, rng) -> np.ndarray:
    """Room-like noise: pink-ish hiss plus a low hum, at the given signal-to-noise ratio."""
    white = rng.standard_normal(audio.size).astype(np.float32)
    pink = np.cumsum(white)
    pink -= np.convolve(pink, np.ones(200) / 200, mode="same")
    hum = np.sin(2 * np.pi * 120 * np.arange(audio.size) / 16000).astype(np.float32) * 0.5
    noise = pink + hum
    p_sig = np.mean(audio ** 2)
    p_noise = np.mean(noise ** 2)
    noise *= np.sqrt(p_sig / (p_noise * 10 ** (snr_db / 10)))
    return np.clip(audio + noise, -1, 1).astype(np.float32)


def synth_all(voices, cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    out = {}
    for v in voices:
        tts = Voice(v, "+0%")
        for i, p in enumerate(PHRASES):
            f = cache / f"{v}_{i}.npy"
            if f.exists():
                out[(v, i)] = np.load(f)
                continue
            for _ in range(3):
                try:
                    pcm = to_16k(tts.synthesize(p))
                    np.save(f, pcm)
                    out[(v, i)] = pcm
                    break
                except Exception as e:
                    print(f"  (tts retry {v}: {e})")
                    time.sleep(1)
    return out


def run(models, voices, noise_levels):
    cache = Path(__file__).resolve().parent.parent / "data" / "hearing_cache"
    print("Making test audio...")
    clips = synth_all(voices, cache)
    rng = np.random.default_rng(0)
    for model in models:
        tr = Transcriber(model)
        tr.load()
        print(f"\n=== Whisper model: {model} ===")
        for snr in noise_levels:
            label = "clean" if snr is None else f"noise {snr} dB"
            per_voice = {}
            misses = []
            t0 = time.time()
            n = 0
            for (v, i), audio in clips.items():
                a = audio if snr is None else add_noise(audio, snr, rng)
                heard = tr.transcribe(a)
                n += 1
                e = wer(norm(PHRASES[i]), norm(heard))
                per_voice.setdefault(v, []).append(e)
                if e > 0.2:
                    misses.append((v, PHRASES[i], heard, e))
            secs = (time.time() - t0) / max(1, n)
            allw = [x for xs in per_voice.values() for x in xs]
            acc = 100 * (1 - np.mean(allw))
            print(f"\n[{label}] word accuracy {acc:.1f}%, {secs:.2f}s per phrase")
            for v, xs in per_voice.items():
                print(f"   {v:24s} {100 * (1 - np.mean(xs)):5.1f}%")
            for v, ref, heard, e in misses[:12]:
                print(f"   miss ({v.split('-')[1]}): '{ref}' -> '{heard}'")


def record_mode(model):
    import sounddevice as sd

    tr = Transcriber(model)
    tr.load()
    print("Read each line out loud after the beep (4 seconds each). Ctrl+C to stop.\n")
    errs = []
    for p in PHRASES[:12] + PHRASES[14:20]:
        print(f"Say: {p}")
        sd.play(np.sin(np.linspace(0, 2 * np.pi * 80, 2400)).astype(np.float32) * 0.2, 24000)
        sd.wait()
        rec = sd.rec(int(4.5 * 16000), samplerate=16000, channels=1, dtype="int16")
        sd.wait()
        heard = tr.transcribe(rec[:, 0])
        e = wer(norm(p), norm(heard))
        errs.append(e)
        print(f"  heard: {heard!r}  ({100 * (1 - e):.0f}%)\n")
    print(f"Your word accuracy: {100 * (1 - np.mean(errs)):.1f}%")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", nargs="+", default=["small"])
    ap.add_argument("--voices", nargs="+", default=VOICES)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--quick", action="store_true", help="clean audio only (about 4x faster)")
    a = ap.parse_args()
    if a.record:
        record_mode(a.model[0])
    else:
        run(a.model, a.voices, [None] if a.quick else [None, 10])
