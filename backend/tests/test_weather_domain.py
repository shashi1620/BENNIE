import asyncio
from unittest.mock import AsyncMock, patch
import pytest


def test_weather_intent_english_hinglish_and_comparison():
    from backend.schemas.task import build_intent_contract

    c1 = build_intent_contract("Show today's weather in Bengaluru.")
    assert c1["objective_type"] == "weather"
    assert c1["weather_params"]["locations"] == ["Bengaluru"]
    assert c1["weather_params"]["timeframe"] == "today"

    c2 = build_intent_contract("Kal Ranchi mein baarish hogi kya?")
    assert c2["objective_type"] == "weather"
    assert c2["weather_params"]["locations"] == ["Ranchi"]
    assert c2["weather_params"]["day_offset"] == 1
    assert c2["weather_params"]["wants_rain"] is True

    c3 = build_intent_contract("Show tomorrow's hourly weather in Mumbai.")
    assert c3["objective_type"] == "weather"
    assert c3["weather_params"]["locations"] == ["Mumbai"]
    assert c3["weather_params"]["timeframe"] == "hourly"
    assert c3["weather_params"]["day_offset"] == 1

    c4 = build_intent_contract("Compare Bengaluru and Delhi weather.")
    assert c4["objective_type"] == "weather"
    assert c4["weather_params"]["locations"] == ["Bengaluru", "Delhi"]
    assert c4["weather_params"]["is_comparison"] is True

    c5 = build_intent_contract("Show the seven-day forecast for Reykjavik.")
    assert c5["objective_type"] == "weather"
    assert c5["weather_params"]["locations"] == ["Reykjavik"]
    assert c5["weather_params"]["timeframe"] == "7day"


@pytest.mark.asyncio
async def test_weather_runner_zero_search_and_honest_failure(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType
    from backend.weather.open_meteo import OpenMeteoClient

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "wx.db"))
    await init_db()

    fake_wx = {
        "success": True,
        "location": "Bengaluru, Karnataka, India",
        "city": "Bengaluru",
        "country": "India",
        "latitude": 12.97,
        "longitude": 77.59,
        "timezone": "Asia/Kolkata",
        "timezone_abbr": "IST",
        "current": {"temp_c": 24.5, "feels_like_c": 25.0, "humidity": 62, "wind_kmh": 11.2, "wind_dir": "E", "cloud_cover": 20, "rain_prob": 10, "is_day": True, "weather_code": 1, "condition": "Mainly clear", "theme": "clear", "temp_max_c": 28.0, "temp_min_c": 18.0, "sunrise": "06:35", "sunset": "17:58"},
        "hourly": [{"time": "2026-12-18T14:00", "label": "14:00", "date": "2026-12-18", "temp_c": 24.5, "feels_like_c": 25.0, "humidity": 62, "rain_prob": 10, "cloud_cover": 20, "wind_kmh": 11.2, "is_day": True, "weather_code": 1, "condition": "Mainly clear", "theme": "clear"}],
        "daily": [{"date": "2026-12-18", "temp_max_c": 28.0, "temp_min_c": 18.0, "rain_prob_max": 10, "condition": "Mainly clear", "theme": "clear"}],
        "insights": ["Low rain chance today (max 10%), suitable for outdoor plans."],
        "attribution": "Weather data by Open-Meteo.com",
        "source_urls": ["https://open-meteo.com/en/docs"],
    }

    tid = "task_wx_001"
    goal = "Show today's weather in Bengaluru."
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    search_spy = AsyncMock(side_effect=AssertionError("Exa/Tavily must not be called for weather"))
    with patch.object(SearchProviderManager, "search_and_discover_sources", new=search_spy), \
         patch.object(OpenMeteoClient, "fetch_city_weather", new=AsyncMock(return_value=fake_wx)):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=20.0)

    assert ctx.status == TaskStatus.COMPLETED
    assert search_spy.call_count == 0
    deliv = ctx.extracted_data["deliverable"]
    assert deliv["type"] == "weather"
    assert deliv["primary"]["location"] == "Bengaluru, Karnataka, India"
    assert deliv["attribution"] == "Weather data by Open-Meteo.com"

    # Honest failure when geocoding fails
    tid_f = "task_wx_fail_001"
    await TaskRepository.create_task(tid_f, "Weather in XyzzyNowhere999", "Weather in XyzzyNowhere999", TaskType.RESEARCH, user_id="local_user")
    with patch.object(OpenMeteoClient, "fetch_city_weather", new=AsyncMock(return_value={"success": False, "error": "Could not resolve location"})):
        ctx_f = await asyncio.wait_for(TaskRunner(task_id=tid_f, instruction="Weather in XyzzyNowhere999").run(), timeout=20.0)
    assert ctx_f.status == TaskStatus.FAILED
