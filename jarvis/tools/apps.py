"""Opening apps and games (Start menu, Steam, Epic), closing them, switching windows."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz, process

log = logging.getLogger("jarvis.apps")

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class App:
    name: str
    kind: str  # "app" | "steam" | "epic" | "builtin"
    target: str  # AppID, steam id, epic URL, or a command

    def launch(self) -> None:
        if self.kind == "app":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{self.target}"])
        elif self.kind == "steam":
            os.startfile(f"steam://rungameid/{self.target}")
        elif self.kind == "epic":
            os.startfile(self.target)
        else:
            os.startfile(self.target)


BUILTINS = [
    App("Settings", "builtin", "ms-settings:"),
    App("File Explorer", "builtin", "explorer.exe"),
    App("Task Manager", "builtin", "taskmgr.exe"),
    App("Control Panel", "builtin", "control.exe"),
    App("Recycle Bin", "builtin", "shell:RecycleBinFolder"),
    App("Downloads folder", "builtin", str(Path.home() / "Downloads")),
    App("Command Prompt", "builtin", "cmd.exe"),
]
ALIASES = {
    "vscode": "visual studio code", "vs code": "visual studio code", "code": "visual studio code",
    "chrome": "google chrome", "explorer": "file explorer", "files": "file explorer",
    "my files": "file explorer", "terminal": "windows terminal", "cmd": "command prompt",
    "store": "microsoft store", "calc": "calculator", "edge": "microsoft edge",
    "ppt": "powerpoint", "insta": "instagram", "yt music": "youtube music",
}
SKIP_NAMES = re.compile(r"uninstall|readme|help|release notes|documentation|website|redistributable"
                        r"|steamworks common", re.I)


# ---------- index ----------

def _start_apps() -> list[App]:
    cmd = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                       capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
    data = json.loads(r.stdout or "[]")
    if isinstance(data, dict):
        data = [data]
    return [App(d["Name"], "app", d["AppID"]) for d in data
            if d.get("Name") and d.get("AppID") and not SKIP_NAMES.search(d["Name"])]


def steam_libraries() -> list[Path]:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return []
    libs = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        for m in re.finditer(r'"path"\s+"(.+?)"', vdf.read_text(encoding="utf-8", errors="ignore")):
            libs.append(Path(m.group(1).replace("\\\\", "\\")))
    return list(dict.fromkeys(libs))


def parse_acf(text: str) -> tuple[str, str] | None:
    appid = re.search(r'"appid"\s+"(\d+)"', text)
    name = re.search(r'"name"\s+"(.+?)"', text)
    return (appid.group(1), name.group(1)) if appid and name else None


def _steam_games() -> list[App]:
    games = []
    for lib in steam_libraries():
        for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
            parsed = parse_acf(acf.read_text(encoding="utf-8", errors="ignore"))
            if parsed and not SKIP_NAMES.search(parsed[1]) and parsed[0] != "228980":
                games.append(App(parsed[1], "steam", parsed[0]))
    return games


def _epic_games() -> list[App]:
    folder = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Epic/EpicGamesLauncher/Data/Manifests"
    games = []
    for item in folder.glob("*.item"):
        try:
            d = json.loads(item.read_text(encoding="utf-8", errors="ignore"))
        except ValueError:
            continue
        if d.get("DisplayName") and d.get("AppName"):
            url = (f"com.epicgames.launcher://apps/{d.get('CatalogNamespace', '')}%3A"
                   f"{d.get('CatalogItemId', '')}%3A{d['AppName']}?action=launch&silent=true")
            games.append(App(d["DisplayName"], "epic", url))
    return games


def _desktop_shortcuts() -> list[App]:
    """Shortcuts on your Desktop (including a OneDrive Desktop) and the Public Desktop."""
    from .files import known_folder

    folders = {known_folder("desktop"), Path.home() / "Desktop",
               Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"}
    apps = []
    for folder in filter(None, folders):
        if folder.exists():
            for f in folder.iterdir():
                if f.suffix.lower() in (".lnk", ".url", ".exe") and not SKIP_NAMES.search(f.stem):
                    apps.append(App(f.stem, "builtin", str(f)))
    return apps


def _custom_apps() -> list[App]:
    """Apps you add yourself in config.json: "custom_apps": {"Godot": "C:/path/Godot.exe"}."""
    from ..context import ctx

    custom = (ctx.settings or {}).get("custom_apps", {}) or {}
    return [App(name, "builtin", path) for name, path in custom.items()]


class AppIndex:
    def __init__(self):
        self._apps: list[App] = []
        self._built = 0.0
        self._lock = threading.Lock()

    def build(self) -> list[App]:
        apps: list[App] = []
        for source in (_custom_apps, _steam_games, _epic_games, _start_apps, _desktop_shortcuts):
            try:
                apps += source()
            except Exception as e:
                log.warning("app source %s failed: %s", source.__name__, e)
        apps += BUILTINS
        seen, unique = set(), []
        for a in apps:  # games first, so a Steam game wins over its Start-menu shortcut
            if a.name.lower() not in seen:
                seen.add(a.name.lower())
                unique.append(a)
        with self._lock:
            self._apps, self._built = unique, time.time()
        log.info("indexed %d apps and games", len(unique))
        return unique

    def apps(self) -> list[App]:
        if not self._apps or time.time() - self._built > 600:
            self.build()
        return self._apps

    def set(self, apps: list[App]) -> None:  # for tests
        self._apps, self._built = apps, time.time()


INDEX = AppIndex()


def match_app(query: str, apps: list[App]) -> tuple[App | None, list[str]]:
    """Best match for a spoken app name, plus close alternatives when unsure."""
    q = query.lower().strip()
    for word in ("the app", "app", "the game", "game", "please"):
        q = re.sub(rf"\b{word}\b", "", q).strip()
    q = ALIASES.get(q, q)
    by_name = {a.name.lower(): a for a in apps}
    if q in by_name:
        return by_name[q], []
    # Whole-name similarity (catches typos: "discrod") or all words present ("visual studio").
    # Not partial matching: that turned "photoshop" into "Photos".
    hits = process.extract(q, list(by_name), scorer=_app_score, limit=4)
    if not hits or hits[0][1] < 85:
        return None, [h[0] for h in hits if h[1] >= 60]
    return by_name[hits[0][0]], []


def _app_score(a: str, b: str, **kwargs) -> float:
    return max(fuzz.ratio(a, b), fuzz.token_set_ratio(a, b))


# ---------- tools ----------

def open_app(name: str) -> str:
    """Open an installed app or game (Steam and Epic games included), or a Windows tool
    like Settings, File Explorer, Task Manager or the Recycle Bin.

    Args:
        name: The app or game name as the user said it, e.g. "spotify", "vs code", "valorant".
    """
    app, maybe = match_app(name, INDEX.apps())
    if app is None:
        hint = f" Close matches: {', '.join(maybe)}." if maybe else ""
        return f"I couldn't find an app or game called {name}.{hint}"
    app.launch()
    label = {"steam": " (Steam)", "epic": " (Epic Games)"}.get(app.kind, "")
    return f"Launched {app.name}{label}."


def list_apps(contains: str = "", games_only: bool = False) -> str:
    """List installed apps and games, to recommend something or find the exact name.

    Args:
        contains: Optional words the name must contain.
        games_only: Only Steam and Epic games.
    """
    apps = INDEX.apps()
    if games_only:
        apps = [a for a in apps if a.kind in ("steam", "epic")]
    if contains:
        apps = [a for a in apps if contains.lower() in a.name.lower()]
    if not apps:
        return "Nothing matched."
    names = sorted(f"{a.name}{' [game]' if a.kind in ('steam', 'epic') else ''}" for a in apps)
    return f"{len(names)} found: " + "; ".join(names[:150])


PROTECTED_PROCS = {"explorer.exe", "csrss.exe", "winlogon.exe", "svchost.exe", "dwm.exe",
                   "lsass.exe", "system", "python.exe", "pythonw.exe", "services.exe", "smss.exe"}


def _windows():
    import pygetwindow as gw

    return [w for w in gw.getAllWindows()
            if w.title.strip() and w.title not in ("Program Manager", "Jarvis HUD") and w.visible]


def close_app(name: str) -> str:
    """Close an app or window politely (it can still ask to save unsaved work).

    Args:
        name: The app name or part of the window title, e.g. "chrome", "notepad".
    """
    import psutil

    wins = _windows()
    titles = [w.title for w in wins]
    hit = process.extractOne(name, titles, scorer=fuzz.partial_ratio) if titles else None
    if hit and hit[1] >= 85:
        closed = [w for w in wins if fuzz.partial_ratio(name.lower(), w.title.lower()) >= 85]
        for w in closed:
            try:
                w.close()
            except Exception:
                pass
        return f"Closed {len(closed)} window(s): " + "; ".join(w.title for w in closed[:5])
    q = name.lower().replace(" ", "")
    exes = {p.info["name"] for p in psutil.process_iter(["name"])
            if p.info["name"] and q in p.info["name"].lower().replace(" ", "")}
    exes = {e for e in exes if e.lower() not in PROTECTED_PROCS}
    if not exes:
        return f"Nothing called {name} is open."
    for exe in exes:
        subprocess.run(["taskkill", "/IM", exe], capture_output=True, creationflags=NO_WINDOW)
    return f"Asked {', '.join(exes)} to close."


def list_open_windows() -> str:
    """List the windows that are open right now."""
    titles = [w.title for w in _windows()]
    return "Open windows: " + "; ".join(titles) if titles else "No windows are open."


def switch_to_window(name: str) -> str:
    """Bring an open window to the front.

    Args:
        name: Part of the window title or the app name.
    """
    wins = _windows()
    hit = process.extractOne(name, [w.title for w in wins], scorer=fuzz.partial_ratio) if wins else None
    if not hit or hit[1] < 70:
        return f"No open window matches {name}."
    win = wins[hit[2]]
    try:
        if win.isMinimized:
            win.restore()
        win.minimize()  # Windows blocks a background app from just stealing focus;
        win.restore()   # minimize + restore gets around that.
        win.activate()
    except Exception:
        pass
    return f"Switched to {win.title}."
