"""Skills test: sends real requests to Jarvis's brain (Gemini + tools) and shows which tools it
used, what it answered, and how long it took. Nothing risky is actually done: every yes/no
question gets the scripted answer, and the delete test uses a throwaway file.

  .venv\\Scripts\\python scripts\\skills_test.py            # all
  .venv\\Scripts\\python scripts\\skills_test.py slang news # only some
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from jarvis.brain import Brain  # noqa: E402
from jarvis.context import ctx  # noqa: E402
from jarvis.main import make_client  # noqa: E402
from jarvis.settings import load_settings  # noqa: E402

TMP = Path(tempfile.gettempdir()) / "jarvis_skills_test"
TMP.mkdir(exist_ok=True)
JUNK = TMP / "old_setup_installer.exe"

# name, request, confirm answer, tools we expect it to use (any one of them)
CASES = [
    ("battery", "how much battery have i got", None, {"quick", "system_status"}),
    ("news", "who won the most recent formula 1 race?", None, {"search_web"}),
    ("slang", "yo lowkey bored ngl, what game should i play on my laptop fr", None, {"list_apps"}),
    ("screen", "what's on my screen right now? keep it short", None, {"look_at_screen"}),
    ("files", "find my resume pdf, which one is the newest?", None, {"find_files"}),
    ("open-it", "open it", None, {"open_path"}),  # needs the previous answer
    ("weather-tell", "what's the weather in bangkok right now? will it rain tomorrow?", None, {"get_weather"}),
    ("reminder", "remind me to stretch in 2 minutes", None, {"set_reminder"}),
    ("cancel", "actually cancel that stretch reminder", None, {"cancel_reminder"}),
    ("delete-no", f"delete the file {JUNK}", False, {"delete_files"}),
    ("delete-yes", f"ok now delete {JUNK} for real", True, {"delete_files"}),
    ("app-missing", "open photoshop", None, {"open_app"}),
    ("memory", "remember that my favourite game genre is horror", None, {"remember"}),
    ("garbled", "jarvis open crome and serch weather bangkok", None, {"open_website"}),
]


def main(only: list[str]):
    s = load_settings()
    client = make_client(s)
    if client is None:
        sys.exit("No Gemini key in .env")
    ctx.settings, ctx.genai_client = s, client
    ctx.say = lambda t: None
    ctx.announce = lambda t: print(f"    [announce] {t}")
    brain = Brain(s, client)
    ctx.gemini = brain.gemini
    JUNK.write_bytes(b"fake installer")
    passed = 0
    ran = 0
    for name, text, answer, expect in CASES:
        if only and name not in only:
            continue
        ran += 1
        asked = []
        ctx.confirm = lambda q, d="", a=answer: asked.append(q) or bool(a)
        used = []
        t = time.time()
        try:
            reply = brain.ask(text, on_tool=lambda n, a: used.append(n))
        except Exception as e:
            reply = f"ERROR {e}"
        secs = time.time() - t
        ok = bool(set(used) & expect) and not reply.startswith("ERROR")
        if name == "delete-no":
            ok = ok and JUNK.exists() and bool(asked)
        if name == "delete-yes":
            ok = ok and not JUNK.exists() and bool(asked)
        passed += ok
        print(f"\n{'PASS' if ok else 'FAIL'} [{name}] {secs:.1f}s  you: {text}")
        print(f"    tools: {', '.join(used) or '-'}" + (f"   asked: {asked}" if asked else ""))
        print(f"    jarvis: {reply}")
    print(f"\n{passed}/{ran} skills passed.")
    if not only or "memory" in only:  # don't leave the test fact behind
        from jarvis.tools.memory import forget

        forget("favourite game genre is horror")


if __name__ == "__main__":
    main(sys.argv[1:])
