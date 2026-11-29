"""`python -m jarvis --check`: tests each part and prints PASS / FAIL with a fix."""
from __future__ import annotations

import time
import traceback

import numpy as np

results: list[tuple[bool, str, str]] = []


def step(name: str):
    def wrap(fn):
        def run(*a):
            t = time.time()
            try:
                info = fn(*a) or ""
                results.append((True, name, f"{info} ({time.time() - t:.1f}s)"))
                print(f"  PASS  {name}: {info}")
                return True
            except Exception as e:
                results.append((False, name, str(e)))
                print(f"  FAIL  {name}: {e}")
                if "--debug" in __import__("sys").argv:
                    traceback.print_exc()
                return False
        return run
    return wrap


def to_16k(pcm24: np.ndarray) -> np.ndarray:
    from scipy.signal import resample_poly

    return resample_poly(pcm24.astype(np.float32) / 32768.0, 2, 3).astype(np.float32)


def run_check(settings) -> int:
    from .audio import Transcriber
    from .context import ctx
    from .voice import Voice

    print("Jarvis self-check\n")
    ctx.settings = settings
    state: dict = {}

    @step("Gemini key")
    def gemini():
        if not settings.api_key:
            raise RuntimeError("no GEMINI_API_KEY in .env. Run setup.ps1 (free key: aistudio.google.com/apikey)")
        from .main import make_client

        client = make_client(settings)
        ctx.genai_client = client
        out = []
        for model in settings.models:
            t = time.time()
            try:
                client.models.generate_content(model=model, contents="Reply with just: OK")
                out.append(f"{model} ok {time.time() - t:.1f}s")
            except Exception as e:
                code = getattr(e, "code", "")
                why = ("daily free limit used up" if "PerDay" in str(e) else
                       "busy, try later" if code in (429, 503, 504) else str(e)[:60])
                out.append(f"{model} {why}")
        if not any(" ok " in o for o in out):
            raise RuntimeError("; ".join(out))
        return "\n          " + "\n          ".join(out)

    @step("Microphone")
    def mic():
        import sounddevice as sd

        dev = sd.query_devices(kind="input")
        rec = sd.rec(int(1.5 * 16000), samplerate=16000, channels=1, dtype="int16")
        sd.wait()
        rms = float(np.sqrt(np.mean(rec.astype(np.float32) ** 2)))
        note = " (very quiet: check the mic isn't muted)" if rms < 5 else ""
        return f"{dev['name']}, background level {rms:.0f}{note}"

    @step("Voice (text to speech)")
    def tts():
        v = Voice(settings.voice, settings.speech_rate)
        pcm = v.synthesize("Hey Jarvis. Open Chrome and search for the weather in Bangkok.")
        state["pcm"] = pcm
        return f"{settings.voice}, {pcm.size / 24000:.1f}s of audio"

    @step("Hearing (Whisper speech to text)")
    def stt():
        if "pcm" not in state:
            raise RuntimeError("skipped: needs the voice step")
        tr = Transcriber(settings.whisper_model, settings.whisper_language, settings.whisper_threads)
        text = tr.transcribe(to_16k(state["pcm"]))
        if "chrome" not in text.lower():
            raise RuntimeError(f"heard {text!r}")
        return f"model {settings.whisper_model}, heard {text!r}"

    @step("Wake word")
    def wake():
        if "pcm" not in state:
            raise RuntimeError("skipped: needs the voice step")
        import openwakeword
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        if settings.wake_word in openwakeword.MODELS:
            download_models(model_names=[settings.wake_word])
        m = Model(wakeword_models=[settings.wake_word], inference_framework="onnx")
        audio = (to_16k(state["pcm"]) * 32767).astype(np.int16)
        audio = np.concatenate([np.zeros(16000, np.int16), audio])
        best = 0.0
        for i in range(0, audio.size - 1280, 1280):
            best = max(best, max(m.predict(audio[i:i + 1280]).values()))
        if best < settings.wake_threshold:
            raise RuntimeError(f"score {best:.2f} is under the {settings.wake_threshold} threshold")
        return f"'{settings.wake_word}' score {best:.2f} (threshold {settings.wake_threshold})"

    @step("Apps and games")
    def apps():
        from .tools.apps import INDEX

        items = INDEX.build()
        games = [a.name for a in items if a.kind in ("steam", "epic")]
        return f"{len(items)} apps, {len(games)} games" + (f" ({', '.join(games[:5])})" if games else "")

    @step("Screen capture")
    def screen():
        from .tools.screen import screenshot

        img, geo = screenshot()
        return f"{geo['width']}x{geo['height']}, {len(img) // 1024} KB"

    @step("Web search (no key needed)")
    def search():
        from .tools.web import _ddg_search

        out = _ddg_search("today's date")
        return f"{out.count(chr(10))} results"

    for fn in (gemini, mic, tts, stt, wake, apps, screen, search):
        fn()
    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed.")
    return 1 if failed else 0
