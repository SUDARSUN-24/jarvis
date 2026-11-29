"""Browsers and live web answers."""
from __future__ import annotations

import logging
import re
import subprocess
import urllib.parse
import webbrowser

from ..context import ctx

log = logging.getLogger("jarvis.web")

# Command names Windows registers under "App Paths", so `start <name> <url>` works.
BROWSERS = {
    "chrome": "chrome", "google chrome": "chrome",
    "edge": "msedge", "microsoft edge": "msedge",
    "firefox": "firefox", "brave": "brave", "opera": "opera",
}

_DOMAIN = re.compile(r"^(https?://)?([\w-]+\.)+[a-z]{2,}(:\d+)?(/\S*)?$", re.I)
_LOCAL = re.compile(r"^(https?://)?(localhost|127\.0\.0\.1|\[::1\]|\d{1,3}(\.\d{1,3}){3}|[\w-]+\.local)"
                    r"(:\d+)?(/\S*)?$", re.I)


def to_url(target: str) -> str:
    """A URL or domain becomes a URL; anything else becomes a Google search."""
    t = target.strip()
    if " " not in t and re.match(r"^https?://", t, re.I):
        return t  # already a full URL, whatever it is
    if " " not in t and _LOCAL.match(t):
        return "http://" + t  # local dev servers don't use https
    if " " not in t and _DOMAIN.match(t):
        return "https://" + t
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(t)


def open_website(target: str, browser: str = "", incognito: bool = False) -> str:
    """Open a website, a URL, or a Google search in a browser.

    Args:
        target: A URL or domain (youtube.com), or words to search for. For a YouTube
            search use https://www.youtube.com/results?search_query=<words>.
        browser: chrome, edge, firefox, brave or opera. Empty = the default browser.
        incognito: Open a private window.
    """
    url = to_url(target)
    name = BROWSERS.get(browser.strip().lower(), "") if browser else ""
    if browser and not name:
        return f"I don't know a browser called {browser}. Use chrome, edge, firefox, brave or opera."
    if not name and not incognito:
        webbrowser.open(url)
        return f"Opened {url} in the default browser."
    name = name or "msedge"
    exe = browser_exe(name)
    if not exe:
        return f"{browser or 'Edge'} doesn't seem to be installed."
    flag = {"msedge": "--inprivate", "firefox": "-private-window"}.get(name, "--incognito")
    subprocess.Popen([exe] + ([flag] if incognito else []) + [url])
    return f"Opened {url} in {browser or 'Edge'}{' (private)' if incognito else ''}."


def browser_exe(name: str) -> str | None:
    """Find a browser's .exe from the Windows 'App Paths' registry keys."""
    import winreg

    sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, sub) as key:
                path = winreg.QueryValue(key, None)
                if path:
                    return path.strip('"')
        except OSError:
            continue
    return None


def _gemini_search(query: str) -> str | None:
    """Google Search through Gemini. Only the search model gets free search on this tier,
    so if it's resting (quota used up) we return None and DuckDuckGo takes over."""
    from google.genai import types

    if ctx.gemini is None:
        return None
    search_model = ctx.settings.get("search_model", "gemini-2.5-flash")
    models = [m for m in ctx.gemini.available([search_model]) if m == search_model]
    if not models or ctx.gemini.status().get(search_model, "ready") != "ready":
        return None
    cfg = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
    prompt = (
        "Search the web and answer with current, specific facts (numbers, dates, names). "
        "Say how recent the information is when it matters. Question: " + query
    )
    try:
        resp = ctx.gemini.generate(prompt, cfg, models)
    except Exception as e:
        log.warning("grounded search failed: %s", str(e)[:200])
        return None
    if resp is None or not resp.text:
        return None
    sources = []
    try:
        meta = resp.candidates[0].grounding_metadata
        for chunk in (meta.grounding_chunks or [])[:5]:
            if chunk.web and chunk.web.title:
                sources.append(chunk.web.title)
    except (AttributeError, IndexError, TypeError):
        pass
    text = resp.text.strip()
    if sources:
        text += "\nSources: " + ", ".join(dict.fromkeys(sources))
    return text


def _ddg_search(query: str) -> str:
    from ddgs import DDGS

    results = DDGS().text(query, max_results=6)
    if not results:
        return "No web results found."
    lines = [f"- {r.get('title')}: {r.get('body')} ({r.get('href')})" for r in results]
    return "Web results (DuckDuckGo):\n" + "\n".join(lines)


def search_web(query: str) -> str:
    """Look something up on the live web: news, scores, prices, weather, release dates,
    anything recent or that you are not sure about. Returns facts with sources.

    Args:
        query: What to look up, as a clear search question.
    """
    try:
        answer = _gemini_search(query)
        if answer:
            return answer
    except Exception as e:
        log.warning("Gemini search failed, falling back to DuckDuckGo: %s", e)
    try:
        return _ddg_search(query)
    except Exception as e:
        return f"Web search failed: {e}"
