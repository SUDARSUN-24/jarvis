"""Weather from Open-Meteo: free, no key, exact current conditions and forecast."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

WMO = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle",
    57: "freezing drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain",
    67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers", 85: "snow showers",
    86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail",
    99: "thunderstorms with heavy hail",
}


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-assistant"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def get_weather(place: str, days: int = 1) -> str:
    """Current weather and forecast for a city. Use this (not search_web) for any weather,
    temperature, rain or "should I bring an umbrella" question.

    Args:
        place: City or town, e.g. "Bangkok", "Chiang Mai", "London". If the user didn't say
            one, use the city you know they live in, or ask.
        days: Days of forecast, 1-7 (1 = today only).
    """
    q = urllib.parse.urlencode({"name": place.split(",")[0].strip(), "count": 1, "format": "json"})
    geo = _get(f"https://geocoding-api.open-meteo.com/v1/search?{q}").get("results") or []
    if not geo:
        return f"I couldn't find a place called {place}."
    g = geo[0]
    days = max(1, min(int(days), 7))
    params = urllib.parse.urlencode({
        "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto",
        "forecast_days": days,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
                   "wind_speed_10m,precipitation",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,uv_index_max",
    })
    d = _get(f"https://api.open-meteo.com/v1/forecast?{params}")
    c = d["current"]
    where = ", ".join(x for x in (g.get("name"), g.get("country")) if x)
    out = [f"{where} now ({c['time'].replace('T', ' ')} local): {c['temperature_2m']:.0f}°C, "
           f"feels like {c['apparent_temperature']:.0f}°C, {WMO.get(c['weather_code'], 'unknown')}, "
           f"humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']:.0f} km/h"]
    daily = d.get("daily", {})
    for i, day in enumerate(daily.get("time", [])):
        out.append(f"{day}: {WMO.get(daily['weather_code'][i], '?')}, "
                   f"{daily['temperature_2m_min'][i]:.0f}-{daily['temperature_2m_max'][i]:.0f}°C, "
                   f"rain chance {daily['precipitation_probability_max'][i]}%, "
                   f"UV {daily['uv_index_max'][i]:.0f}")
    return "\n".join(out)
