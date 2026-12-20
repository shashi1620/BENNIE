import asyncio
from unittest.mock import AsyncMock, patch
import pytest


def test_flight_intent_english_hinglish_and_airport_resolution():
    from backend.flights.flight_engine import resolve_airport_code
    from backend.schemas.task import build_intent_contract, detect_entity_schema

    assert resolve_airport_code("Bengaluru") == "BLR"
    assert resolve_airport_code("Ranchi") == "IXR"
    assert resolve_airport_code("Singapore") == "SIN"

    ic1 = build_intent_contract("Find 3 flights from Bengaluru to Ranchi on January 10, 2027, under ₹8,000.")
    assert ic1["objective_type"] == "travel_search"
    assert ic1["requested_count"] == 3
    assert ic1["max_budget"] == 8000.0
    assert ic1["travel_params"]["origin_code"] == "BLR"
    assert ic1["travel_params"]["dest_code"] == "IXR"
    assert "January 10, 2027" in ic1["travel_params"]["date"]
    assert detect_entity_schema(ic1)["entity_type"] == "flight"

    ic2 = build_intent_contract("Mujhe Bengaluru se Delhi ke liye January 15, 2027 ko ₹7,000 ke andar flights dhundh ke do.")
    assert ic2["objective_type"] == "travel_search"
    assert ic2["max_budget"] == 7000.0
    assert ic2["travel_params"]["origin_code"] == "BLR"
    assert ic2["travel_params"]["dest_code"] == "DEL"

    ic3 = build_intent_contract("Find 2 direct economy flights from Mumbai to Goa on January 20, 2027 for 2 passengers.")
    assert ic3["requested_count"] == 2
    assert ic3["travel_params"]["passengers"] == 2
    assert ic3["travel_params"]["direct_only"] is True
    assert ic3["travel_params"]["origin_code"] == "BOM"
    assert ic3["travel_params"]["dest_code"] == "GOI"


def test_flight_validation_gates_and_deduplication():
    from backend.flights.flight_engine import extract_flights_from_text
    from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record

    ic = build_intent_contract("Find 3 direct flights from Bengaluru to Ranchi on January 10, 2027, under ₹8,000.")
    sc = detect_entity_schema(ic)

    # 1. Generic route page rejected
    ok_gen, _, _, _ = validate_entity_record(
        {"name": "Cheap Flights from Bengaluru to Ranchi", "raw_text": "Book flights ₹4,500", "link": "https://www.makemytrip.com/flights/"},
        sc,
        ic,
    )
    assert not ok_gen

    # 2. Historical fare article rejected
    ok_hist, _, _, _ = validate_entity_record(
        {"name": "IndiGo 6E 204", "timing": "06:15 - 08:30", "price": "₹5,200", "raw_text": "Historical fare and cheapest month to fly", "link": "https://example.com/hist"},
        sc,
        ic,
    )
    assert not ok_hist

    # 3. Connecting flight rejected when direct_only=True
    ok_conn, _, _, _ = validate_entity_record(
        {"name": "Air India AI 502", "timing": "09:00 - 13:45", "price": "₹6,500", "raw_text": "1 stop via Delhi", "link": "https://www.airindia.com/f/ai502"},
        sc,
        ic,
    )
    assert not ok_conn

    # 4. Wrong route rejected
    ok_wr, _, _, _ = validate_entity_record(
        {"name": "IndiGo 6E 301", "timing": "10:00 - 12:00", "price": "₹5,500", "raw_text": "BOM to GOI non-stop", "link": "https://www.goindigo.in/f/6e301"},
        sc,
        ic,
    )
    assert not ok_wr

    # 5. Over-budget rejected
    ok_over, _, _, _ = validate_entity_record(
        {"name": "IndiGo 6E 401", "timing": "14:00 - 16:15", "price": "₹9,200", "raw_text": "BLR to IXR non-stop", "link": "https://www.goindigo.in/f/6e401"},
        sc,
        ic,
    )
    assert not ok_over

    # 6. Genuine extraction & deduplication
    txt = "IndiGo 6E 204 06:15 08:30 2h 15m Non-stop ₹5,499 BLR to IXR\nAir India Express IX 1122 17:10 19:30 2h 20m Non-stop ₹5,899 BLR to IXR"
    ext = extract_flights_from_text(txt, "https://www.goindigo.in/blr-ixr", "IndiGo BLR-IXR", ic["travel_params"])
    assert len(ext) == 2
    ok_f1, n1, _, _ = validate_entity_record(ext[0], sc, ic)
    ok_f1_dup, n1_dup, _, _ = validate_entity_record(dict(ext[0], link="https://other.in/6e204"), sc, ic)
    assert ok_f1 and ok_f1_dup and n1["canonical_key"] == n1_dup["canonical_key"]


@pytest.mark.asyncio
async def test_flight_runner_recovery_and_honest_failure(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.execution.universal_navigator import UniversalNavigator
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "flights.db"))
    await init_db()

    goal = "Find 2 flights from Bengaluru to Ranchi on January 10, 2027, under ₹8,000."
    tid = "task_flt_ok_001"
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    exa_bad = {"discovered_urls": ["https://example.com/cheap"], "discovered_items": [{"url": "https://example.com/cheap", "title": "Cheap Flights BLR to IXR", "snippet": "Book cheap flights"}]}
    tav_good = {
        "discovered_urls": ["https://www.goindigo.in/blr-ixr"],
        "discovered_items": [
            {
                "url": "https://www.goindigo.in/blr-ixr",
                "title": "IndiGo BLR to IXR Schedule",
                "snippet": "IndiGo 6E 204 06:15 08:30 2h 15m Non-stop ₹5,499 BLR to IXR\nAir India Express IX 1122 17:10 19:30 2h 20m Non-stop ₹6,199 BLR to IXR",
            }
        ],
    }

    async def fake_nav(self, url, *args, **kwargs):
        raise RuntimeError(f"Page.goto: net::ERR_CONNECTION_RESET at {url}")

    with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[exa_bad, tav_good])), \
         patch("backend.research.serpapi_provider.SerpApiProvider.is_configured", return_value=False), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=35.0)

    assert ctx.status == TaskStatus.COMPLETED
    deliv = ctx.extracted_data["deliverable"]
    assert deliv["type"] == "flight_results"
    assert len(deliv["flights"]) == 2
    assert deliv["recommendation"] is not None

    # Generic pages only -> must FAIL honestly with external_search_links
    tid_f = "task_flt_fail_001"
    await TaskRepository.create_task(tid_f, goal, goal, TaskType.RESEARCH, user_id="local_user")
    with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(return_value=exa_bad)), \
         patch("backend.research.serpapi_provider.SerpApiProvider.is_configured", return_value=False), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx_f = await asyncio.wait_for(TaskRunner(task_id=tid_f, instruction=goal).run(), timeout=35.0)
    assert ctx_f.status == TaskStatus.FAILED
    assert ctx_f.extracted_data["deliverable"]["type"] == "flight_results"
    assert len(ctx_f.extracted_data["deliverable"]["flights"]) == 0
    assert len(ctx_f.extracted_data["deliverable"]["external_search_links"]) >= 1
