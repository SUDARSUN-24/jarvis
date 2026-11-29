"""End-to-end listening test without a human: streams synthetic speech into Jarvis's real
Listener in real time (as a microphone would), with room noise, and checks that it wakes on
"Hey Jarvis", stops recording when you stop talking, and transcribes the command.

  .venv\\Scripts\\python scripts\\pipeline_test.py
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.audio import FRAME, Listener, Transcriber  # noqa: E402
from jarvis.settings import load_settings  # noqa: E402
from jarvis.voice import Voice  # noqa: E402
from scripts.hearing_test import add_noise, norm, to_16k, wer  # noqa: E402

CASES = [
    ("en-US-GuyNeural", "Open Chrome and search for the weather in Bangkok."),
    ("en-GB-RyanNeural", "Remind me to call mum at six thirty tonight."),
    ("en-IN-NeerjaNeural", "Delete the old installers in my downloads folder."),
    ("en-US-AriaNeural", "Lowkey I'm bored, what should I play?"),
    ("th-TH-NiwatNeural", "Put my laptop to sleep."),
    ("en-US-GuyNeural", "Bro, open Discord, fr."),
    ("en-IN-PrabhatNeural", "Hey Jarvis, open Spotify."),  # one breath, no pause after the name
    ("en-GB-SoniaNeural", "Hey Jarvis, what's the time?"),
]
ONE_BREATH = "Hey Jarvis, "


def run():
    s = load_settings()
    stt = Transcriber(s.whisper_model, s.whisper_language, s.whisper_threads)
    stt.load()
    rng = np.random.default_rng(1)
    results = []
    for voice, command in CASES:
        v = Voice(voice, "+0%")
        try:
            if command.startswith(ONE_BREATH):
                wake = np.zeros(0, np.float32)
                cmd = to_16k(v.synthesize(command))
                command = command[len(ONE_BREATH):]
            else:
                wake = to_16k(v.synthesize("Hey Jarvis!"))
                cmd = to_16k(v.synthesize(command))
        except Exception as e:
            print(f"SKIP     voice {voice} couldn't make audio ({type(e).__name__})")
            continue
        gap = np.zeros(int(16000 * (0 if wake.size == 0 else 1.0)), np.float32)
        tail = np.zeros(int(16000 * 3.0), np.float32)
        lead = np.zeros(int(16000 * 1.5), np.float32)
        stream = np.concatenate([lead, wake, gap, cmd, tail])
        stream = add_noise(stream + 1e-4, 25, rng)  # a quiet room
        pcm = (stream * 32767 * 0.6).astype(np.int16)

        got: dict = {}
        woke = threading.Event()
        done = threading.Event()
        lst = Listener(s, stt, on_text=lambda t: (got.setdefault("text", t), done.set()),
                       on_wake=woke.set)
        lst.load_wake_word()
        threading.Thread(target=lst._run, daemon=True).start()
        t0 = time.time()
        end_of_speech = None
        for i in range(0, pcm.size - FRAME, FRAME):  # real-time feed, like a microphone
            lst._frames.put(pcm[i:i + FRAME].copy())
            if end_of_speech is None and i >= (lead.size + wake.size + gap.size + cmd.size):
                end_of_speech = time.time()
            time.sleep(FRAME / 16000)
            if done.is_set():
                break
        while not done.is_set() and time.time() - t0 < 30:
            lst._frames.put(np.zeros(FRAME, np.int16))
            time.sleep(FRAME / 16000)
        latency = (time.time() - end_of_speech) if end_of_speech and done.is_set() else None
        text = got.get("text", "")
        acc = 100 * (1 - wer(norm(command), norm(text)))
        results.append((woke.is_set(), acc, latency))
        lat = f"{latency:.1f}s" if latency is not None else "-"
        print(f"{'WOKE' if woke.is_set() else 'NO WAKE':8} {acc:5.0f}%  reply-ready {lat:>5}  "
              f"[{voice.split('-')[1]}] {command!r} -> {text!r}")
    woke_n = sum(r[0] for r in results)
    print(f"\nWoke {woke_n}/{len(results)}, average accuracy "
          f"{np.mean([r[1] for r in results]):.0f}%, average time from end of speech to text "
          f"{np.mean([r[2] for r in results if r[2] is not None] or [0]):.1f}s")


if __name__ == "__main__":
    run()
