"""Direct Open-Meteo Geocoding & Weather Forecast client for BENNIE Atmosphere."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ATTRIBUTION = "Weather data by Open-Meteo.com"

_WMO_MAP: Dict[int, Tuple[str, str]] = {
    0: ("Clear sky", "clear"),
    1: ("Mainly clear", "clear"),
    2: ("Partly cloudy", "cloudy"),
    3: ("Overcast", "cloudy"),
    45: ("Fog", "fog"),
    48: ("Depositing rime fog", "fog"),
    51: ("Light drizzle", "rain"),
    53: ("Moderate drizzle", "rain"),
    55: ("Dense drizzle", "rain"),
    56: ("Light freezing drizzle", "rain"),
    57: ("Dense freezing drizzle", "rain"),
    61: ("Slight rain", "rain"),
    63: ("Moderate rain", "rain"),
    65: ("Heavy rain", "rain"),
    66: ("Light freezing rain", "rain"),
    67: ("Heavy freezing rain", "rain"),
    71: ("Slight snow fall", "snow"),
    73: ("Moderate snow fall", "snow"),
    75: ("Heavy snow fall", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Slight rain showers", "rain"),
    81: ("Moderate rain showers", "rain"),
    82: ("Violent rain showers", "rain"),
    85: ("Slight snow showers", "snow"),
    86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm with slight hail", "storm"),
    99: ("Thunderstorm with heavy hail", "storm"),
}


def wmo_code_info(code: Optional[int]) -> Tuple[str, str]:
    """Return (condition_label, theme_key) for a WMO weather code."""
    if code is None:
        return ("Unknown", "cloudy")
    return _WMO_MAP.get(int(code), ("Cloudy", "cloudy"))


def _wind_dir_label(deg: Optional[float]) -> Optional[str]:
    if deg is None:
        return None
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((float(deg) + 22.5) // 45) % 8]


class OpenMeteoClient:
    """Async Open-Meteo client with Recall caching, bounded retries, and deterministic insights."""

    _cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _CACHE_TTL_S = 600.0

    async def geocode(self, location: str) -> Optional[Dict[str, Any]]:
        loc = " ".join(str(location or "").split()).strip()
        if not loc:
            return None
        candidates = [loc]
        if "," in loc:
            candidates.append(loc.split(",")[0].strip())

        for cand in candidates:
            for attempt in range(2):
                try:
                    async with httpx.AsyncClient(timeout=10.0) as hc:
                        resp = await hc.get(
                            GEOCODE_URL,
                            params={"name": cand, "count": 3, "language": "en", "format": "json"},
                        )
                    resp.raise_for_status()
                    results = resp.json().get("results") or []
                    if results:
                        top = results[0]
                        parts = [top.get("name"), top.get("admin1"), top.get("country")]
                        display = ", ".join(str(p) for p in parts if p)
                        return {
                            "name": top.get("name") or cand,
                            "display_name": display or cand,
                            "country": top.get("country") or "",
                            "admin1": top.get("admin1") or "",
                            "latitude": top["latitude"],
                            "longitude": top["longitude"],
                            "timezone": top.get("timezone") or "auto",
                        }
                    break
                except Exception:
                    if attempt == 0:
                        await asyncio.sleep(0.35)
                        continue
        return None

    async def fetch_city_weather(self, location: str) -> Dict[str, Any]:
        norm_key = " ".join(str(location or "").lower().split()).strip()
        now = time.monotonic()
        cached = OpenMeteoClient._cache.get(norm_key)
        if cached and (now - cached[0]) < self._CACHE_TTL_S:
            return dict(cached[1], cached=True)

        geo = await self.geocode(location)
        if not geo:
            return {"success": False, "error": f"Could not resolve location '{location}' via Open-Meteo Geocoding.", "location": location}

        params = {
            "latitude": geo["latitude"],
            "longitude": geo["longitude"],
            "timezone": "auto",
            "forecast_days": 7,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,rain,weather_code,cloud_cover,wind_speed_10m,wind_direction_10m",
            "hourly": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation_probability,precipitation,weather_code,cloud_cover,wind_speed_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,precipitation_probability_max,wind_speed_10m_max",
        }
        data = None
        last_err = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=12.0) as hc:
                    resp = await hc.get(FORECAST_URL, params=params)
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception as e:
                last_err = e
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
        if not isinstance(data, dict) or not data.get("current"):
            return {"success": False, "error": f"Open-Meteo forecast failed for '{geo['display_name']}': {last_err}", "location": geo["display_name"]}

        cur = data.get("current") or {}
        hourly_raw = data.get("hourly") or {}
        daily_raw = data.get("daily") or {}
        w_code = cur.get("weather_code")
        cond_label, theme_key = wmo_code_info(w_code)

        # Build structured hourly list (48h for today + tomorrow interactive slider)
        h_times = hourly_raw.get("time") or []
        hourly: List[Dict[str, Any]] = []
        for idx, ts in enumerate(h_times[:48]):
            hc_code = (hourly_raw.get("weather_code") or [None] * len(h_times))[idx]
            h_cond, h_theme = wmo_code_info(hc_code)
            hourly.append({
                "time": ts,
                "label": ts.split("T")[1][:5] if "T" in ts else ts,
                "date": ts.split("T")[0] if "T" in ts else "",
                "temp_c": (hourly_raw.get("temperature_2m") or [None] * len(h_times))[idx],
                "feels_like_c": (hourly_raw.get("apparent_temperature") or [None] * len(h_times))[idx],
                "humidity": (hourly_raw.get("relative_humidity_2m") or [None] * len(h_times))[idx],
                "rain_prob": (hourly_raw.get("precipitation_probability") or [None] * len(h_times))[idx],
                "precip_mm": (hourly_raw.get("precipitation") or [None] * len(h_times))[idx],
                "cloud_cover": (hourly_raw.get("cloud_cover") or [None] * len(h_times))[idx],
                "wind_kmh": (hourly_raw.get("wind_speed_10m") or [None] * len(h_times))[idx],
                "is_day": bool((hourly_raw.get("is_day") or [1] * len(h_times))[idx]),
                "weather_code": hc_code,
                "condition": h_cond,
                "theme": h_theme,
            })

        # Build 7-day forecast list
        d_times = daily_raw.get("time") or []
        daily: List[Dict[str, Any]] = []
        for idx, dt in enumerate(d_times[:7]):
            dc_code = (daily_raw.get("weather_code") or [None] * len(d_times))[idx]
            d_cond, d_theme = wmo_code_info(dc_code)
            sr_raw = (daily_raw.get("sunrise") or [None] * len(d_times))[idx]
            ss_raw = (daily_raw.get("sunset") or [None] * len(d_times))[idx]
            daily.append({
                "date": dt,
                "temp_max_c": (daily_raw.get("temperature_2m_max") or [None] * len(d_times))[idx],
                "temp_min_c": (daily_raw.get("temperature_2m_min") or [None] * len(d_times))[idx],
                "rain_prob_max": (daily_raw.get("precipitation_probability_max") or [None] * len(d_times))[idx],
                "wind_max_kmh": (daily_raw.get("wind_speed_10m_max") or [None] * len(d_times))[idx],
                "sunrise": sr_raw.split("T")[1][:5] if isinstance(sr_raw, str) and "T" in sr_raw else sr_raw,
                "sunset": ss_raw.split("T")[1][:5] if isinstance(ss_raw, str) and "T" in ss_raw else ss_raw,
                "weather_code": dc_code,
                "condition": d_cond,
                "theme": d_theme,
            })

        today_daily = daily[0] if daily else {}
        insights = self._build_insights(cur, hourly, daily, geo["display_name"])

        payload = {
            "success": True,
            "location": geo["display_name"],
            "city": geo["name"],
            "country": geo["country"],
            "latitude": geo["latitude"],
            "longitude": geo["longitude"],
            "timezone": data.get("timezone") or geo["timezone"],
            "timezone_abbr": data.get("timezone_abbreviation") or "",
            "observed_time": cur.get("time"),
            "current": {
                "temp_c": cur.get("temperature_2m"),
                "feels_like_c": cur.get("apparent_temperature"),
                "humidity": cur.get("relative_humidity_2m"),
                "wind_kmh": cur.get("wind_speed_10m"),
                "wind_dir": _wind_dir_label(cur.get("wind_direction_10m")),
                "cloud_cover": cur.get("cloud_cover"),
                "rain_mm": cur.get("rain"),
                "rain_prob": (hourly[0].get("rain_prob") if hourly else None),
                "is_day": bool(cur.get("is_day", 1)),
                "weather_code": w_code,
                "condition": cond_label,
                "theme": theme_key,
                "temp_max_c": today_daily.get("temp_max_c"),
                "temp_min_c": today_daily.get("temp_min_c"),
                "sunrise": today_daily.get("sunrise"),
                "sunset": today_daily.get("sunset"),
            },
            "hourly": hourly,
            "daily": daily,
            "insights": insights,
            "attribution": ATTRIBUTION,
            "source_urls": [
                "https://open-meteo.com/en/docs",
                f"https://api.open-meteo.com/v1/forecast?latitude={geo['latitude']}&longitude={geo['longitude']}",
            ],
            "cached": False,
        }
        OpenMeteoClient._cache[norm_key] = (now, payload)
        return payload

    @staticmethod
    def _build_insights(
        cur: Dict[str, Any],
        hourly: List[Dict[str, Any]],
        daily: List[Dict[str, Any]],
        loc_name: str,
    ) -> List[str]:
        insights: List[str] = []
        today_h = hourly[:24]
        rain_peaks = [h for h in today_h if h.get("rain_prob") is not None]
        if rain_peaks:
            peak_h = max(rain_peaks, key=lambda h: float(h["rain_prob"]))
            rp = int(round(float(peak_h["rain_prob"])))
            if rp >= 40:
                insights.append(f"Rain probability in {loc_name} reaches {rp}% around {peak_h['label']} — consider carrying an umbrella.")
            elif rp <= 15:
                insights.append(f"Low rain chance today (max {rp}%), suitable for outdoor plans.")

        if len(daily) >= 2:
            t0_max = daily[0].get("temp_max_c")
            t1_max = daily[1].get("temp_max_c")
            t1_rain = daily[1].get("rain_prob_max")
            if t0_max is not None and t1_max is not None:
                diff = round(float(t1_max) - float(t0_max), 1)
                if diff <= -1.5:
                    insights.append(f"Tomorrow is expected to be cooler than today (high of {t1_max}°C vs {t0_max}°C).")
                elif diff >= 1.5:
                    insights.append(f"Tomorrow is expected to be warmer than today (high of {t1_max}°C vs {t0_max}°C).")
            if t1_rain is not None and float(t1_rain) >= 45:
                insights.append(f"Tomorrow carries a {int(round(float(t1_rain)))}% chance of rain ({daily[1].get('condition', 'Rain')}).")

        wind_v = cur.get("wind_speed_10m")
        if wind_v is not None and float(wind_v) >= 20:
            insights.append(f"Breezy conditions currently at {wind_v} km/h.")
        hum_v = cur.get("relative_humidity_2m")
        if hum_v is not None and float(hum_v) >= 80:
            insights.append(f"High humidity ({hum_v}%) may make it feel warmer.")
        return insights[:4]
