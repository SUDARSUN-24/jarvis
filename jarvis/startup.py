"""Start Jarvis when you sign in to Windows, so the phone link survives a restart (Windows
updates restart laptops on their own). A shortcut in your Startup folder; the setting
"start_with_windows": false removes it again."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from .settings import ROOT

log = logging.getLogger("jarvis.startup")


def shortcut_path() -> Path:
    return (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            / "Startup" / "Jarvis.lnk")


def pythonw() -> Path:
    for p in (ROOT / ".venv" / "Scripts" / "pythonw.exe", Path(sys.prefix) / "Scripts" / "pythonw.exe",
              Path(sys.executable).with_name("pythonw.exe")):
        if p.exists():
            return p
    return Path(sys.executable)


def sync(enabled: bool, link: Path | None = None) -> str:
    """Make the Startup shortcut match the setting. Returns what happened."""
    link = link or shortcut_path()
    if not enabled:
        if link.exists():
            link.unlink()
            log.info("removed the start-with-Windows shortcut")
            return "removed"
        return "off"
    if link.exists():
        return "on"
    if not link.parent.exists():
        return "no startup folder"
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JLINK); "
        "$s.TargetPath = $env:JEXE; $s.Arguments = '-m jarvis'; $s.WorkingDirectory = $env:JDIR; "
        "$s.Description = 'Jarvis voice assistant'; $s.Save()"
    )
    env = dict(os.environ, JLINK=str(link), JEXE=str(pythonw()), JDIR=str(ROOT))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                       capture_output=True, text=True, timeout=30, creationflags=0x08000000)  # no window
    if r.returncode != 0 or not link.exists():
        log.warning("couldn't add the start-with-Windows shortcut: %s", (r.stderr or "").strip()[:200])
        return "failed"
    log.info("added the start-with-Windows shortcut")
    return "added"
