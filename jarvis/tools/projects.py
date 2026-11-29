"""Run the user's own projects: web apps start their dev server and open in the browser,
static sites open directly, Godot games launch."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from ..context import ctx

_NOISE = re.compile(r"\b(my|the|website|web site|site|web app|app|project|game|local(ly)?|server)\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", " ", s).strip().lower()


def project_dirs() -> list[Path]:
    out = []
    for folder in ctx.settings.get("project_folders", []) if ctx.settings else []:
        try:
            out += [d for d in Path(folder).iterdir() if d.is_dir() and not d.name.startswith(".")]
        except OSError:
            pass
    return out


def find_project(name: str) -> Path | None:
    """Best matching project folder for a (possibly misheard) name, or None."""
    from rapidfuzz import fuzz

    p = Path(name)
    if p.is_absolute() and p.is_dir():
        return p
    want = _norm(_NOISE.sub(" ", name))
    if not want:
        return None
    best, score = None, 0.0
    for d in project_dirs():
        have = _norm(d.name)
        s = max(fuzz.ratio(want, have), fuzz.token_set_ratio(want, have),
                fuzz.ratio(want.replace(" ", ""), have.replace(" ", "")))
        if s > score:
            best, score = d, s
    return best if score >= 70 else None


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def plan(folder: Path) -> dict:
    """Work out how to start a project: {"kind": web|static|godot|none, ...}."""
    if (folder / "project.godot").exists():
        return {"kind": "godot"}
    readme = ""
    for r in ("README.md", "readme.md", "README.txt"):
        if (folder / r).exists():
            readme = (folder / r).read_text(encoding="utf-8", errors="ignore")
            break
    pkg = folder / "package.json"
    scripts = {}
    if pkg.exists():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {}) or {}
        except ValueError:
            scripts = {}
    for name in ("dev", "start", "serve"):
        if name in scripts:
            script = scripts[name]
            m = (re.search(r"(?:-l|--port|-p)\s+(\d{2,5})", script)
                 or re.search(r"localhost:(\d{2,5})", readme))
            port = int(m.group(1)) if m else (5173 if "vite" in script
                                              else 8787 if "wrangler" in script else 3000)
            cmd = ("npm install; " if not (folder / "node_modules").exists() else "")
            cmd += "npm start" if name == "start" else f"npm run {name}"
            return {"kind": "web", "command": cmd, "port": port, "script": script}
    for page in ("index.html", "site/index.html", "public/index.html", "dist/index.html"):
        if (folder / page).exists():
            return {"kind": "static", "page": folder / page}
    if (folder / "manage.py").exists():
        return {"kind": "web", "command": "python manage.py runserver", "port": 8000, "script": ""}
    return {"kind": "none"}


def _godot_exe() -> str | None:
    custom = (ctx.settings or {}).get("custom_apps", {}) or {}
    for k, v in custom.items():
        if "godot" in k.lower() and Path(v).exists():
            return v
    return None


def run_project(name: str) -> str:
    """Run one of the user's own projects (from their project folders): start a web app's
    dev server and open it in the browser, open a static site, or launch a Godot game. Use
    this when the user asks to open, run, start or see the website/app/game of one of their
    projects that has no live URL. Names may be misheard ("say I'm library" = siam-library).

    Args:
        name: The project's folder name or what the user called it.
    """
    folder = find_project(name)
    if folder is None:
        names = ", ".join(d.name for d in project_dirs()) or "none found"
        return f"No project matches {name!r}. Projects: {names}."
    how = plan(folder)
    kind = how["kind"]
    if kind == "godot":
        exe = _godot_exe()
        if not exe:
            return f"{folder.name} is a Godot project, but I don't know where Godot is (custom_apps)."
        subprocess.Popen([exe, "--path", str(folder)])
        return f"Launched the {folder.name} Godot game."
    if kind == "static":
        os.startfile(str(how["page"]))
        return f"Opened {folder.name} ({how['page'].relative_to(folder)}) in the browser."
    if kind == "none":
        return f"I couldn't tell how to start {folder.name}: no package.json, index.html or Godot project."
    url = f"http://localhost:{how['port']}"
    from .web import open_website

    if _port_open(how["port"]):
        open_website(url)
        return f"Something is already running on {url}, so I opened it."
    if not ctx.ask_permission("commands", f"Start {folder.name} locally?",
                              f"{how['command']}   (in {folder})"):
        return "The user said no, so I didn't start it."
    subprocess.Popen(["powershell", "-NoExit", "-NoProfile", "-Command", how["command"]],
                     cwd=str(folder), creationflags=subprocess.CREATE_NEW_CONSOLE)
    deadline = time.time() + (180 if how["command"].startswith("npm install") else 45)
    while time.time() < deadline:
        if _port_open(how["port"]):
            open_website(url)
            return f"Started {folder.name} and opened {url}. Its server runs in its own window."
        time.sleep(1)
    return (f"Started {folder.name} in its own window, but {url} wasn't up yet. It may need "
            "longer, or it uses another port: check that window.")
