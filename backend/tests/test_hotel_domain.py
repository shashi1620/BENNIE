import pytest

from backend.hotels.hotel_engine import build_hotel_deliverable, extract_hotels_from_text
from backend.schemas.task import (
    build_intent_contract,
    detect_entity_schema,
    validate_entity_record,
)


def test_hotel_intent_english_dates_and_amenities():
    prompt = "Find 3 hotels in Mysuru for January 10–12, 2027 with free Wi-Fi and breakfast under ₹3,000 per night for 2 guests"
    c = build_intent_contract(prompt)
    assert c["objective_type"] == "hotel_search"
    assert c["requested_count"] == 3
    assert c["max_budget"] == 3000.0
    assert c["currency"] == "INR"
    hp = c["hotel_params"]
    assert hp["destination"].lower() == "mysuru"
    assert hp["check_in"] == "January 10, 2027"
    assert hp["check_out"] == "January 12, 2027"
    assert hp["nights"] == 2
    assert hp["guests"] == 2
    assert hp["budget_scope"] == "per_night"
    assert "Wi-Fi" in hp["required_amenities"]
    assert "Breakfast" in hp["required_amenities"]
    schema = detect_entity_schema(c)
    assert schema["entity_type"] == "hotel"


def test_hotel_intent_hinglish_and_total_budget():
    prompt = "Goa mein 3000 ke andar 4 achhe budget hotels dhundho with pool"
    c = build_intent_contract(prompt)
    assert c["objective_type"] == "hotel_search"
    assert c["requested_count"] == 4
    assert c["max_budget"] == 3000.0
    hp = c["hotel_params"]
    assert hp["destination"].lower() == "goa"
    assert hp["hotel_category"] == "budget"
    assert "Pool" in hp["required_amenities"]


def test_hotel_extraction_and_total_price():
    contract = build_intent_contract(
        "Find 3 hotels in Jaipur for January 10–12, 2027 under ₹2,500 per night"
    )
    hp = contract["hotel_params"]
    text = (
        "Hotel Pearl Palace Heritage - 3-star hotel in Jaipur. "
        "Tariff ₹2,100 per night. Guest rating 4.5/5 (1,240 reviews). "
        "Free Wi-Fi, Breakfast included, AC, Parking."
    )
    recs = extract_hotels_from_text(
        text,
        source_url="https://www.booking.com/hotel/in/pearl-palace-jaipur.html",
        source_title="Hotel Pearl Palace Heritage, Jaipur",
        hotel_params=hp,
    )
    assert len(recs) == 1
    r = recs[0]
    assert "Pearl Palace" in r["name"]
    assert r["price"] == "₹2,100"
    assert r["total_price"] == "₹4,200"
    assert r["guest_rating"] == "4.5"
    assert "Wi-Fi" in r["amenities"]
    assert "Breakfast" in r["amenities"]

    ok, norm, missing, reason = validate_entity_record(r, detect_entity_schema(contract), contract)
    assert ok, f"Expected valid hotel, got: {reason} ({missing})"
    assert norm["location"] == "Jaipur"
    assert norm["total_price"] == "₹4,200"


def test_hotel_validation_rejects_guides_wrong_city_amenities_and_budget():
    contract = build_intent_contract(
        "Find 3 hotels in Bengaluru with Wi-Fi and breakfast under ₹4,000 per night"
    )
    schema = detect_entity_schema(contract)

    # 1. Generic guide / listicle rejected
    ok_g, _, _, _ = validate_entity_record(
        {
            "name": "Top 10 Best Hotels in Bengaluru 2026",
            "price": "₹2,500",
            "link": "https://example.com/best-hotels-bengaluru",
            "raw_text": "Top 10 Best Hotels in Bengaluru Wi-Fi Breakfast ₹2,500",
        },
        schema,
        contract,
    )
    assert not ok_g

    # 2. Wrong city rejected
    ok_c, _, _, reason_c = validate_entity_record(
        {
            "name": "Hotel Sea View Goa",
            "price": "₹2,800",
            "link": "https://example.com/hotel-sea-view-goa",
            "raw_text": "Hotel Sea View Goa ₹2,800 Wi-Fi Breakfast",
        },
        schema,
        contract,
    )
    assert not ok_c
    assert "destination" in reason_c.lower()

    # 3. Missing mandatory amenity rejected
    ok_a, _, _, reason_a = validate_entity_record(
        {
            "name": "Lemon Tree Hotel Bengaluru",
            "price": "₹3,500",
            "amenities": ["Wi-Fi"],
            "link": "https://example.com/lemon-tree-bengaluru",
            "raw_text": "Lemon Tree Hotel Bengaluru ₹3,500 Free Wi-Fi",
        },
        schema,
        contract,
    )
    assert not ok_a
    assert "amenity" in reason_a.lower()

    # 4. Over budget rejected
    ok_b, _, _, reason_b = validate_entity_record(
        {
            "name": "Taj West End Bengaluru",
            "price": "₹14,000",
            "amenities": ["Wi-Fi", "Breakfast"],
            "link": "https://example.com/taj-west-end-bengaluru",
            "raw_text": "Taj West End Bengaluru ₹14,000 Free Wi-Fi Breakfast",
        },
        schema,
        contract,
    )
    assert not ok_b
    assert "budget" in reason_b.lower()

    # 5. Numbered listicle, generic label, query leak, and wrong currency rejected
    for bad_rec in (
        {"name": "8 Best Backpacker Hostels in Bengaluru (2026 Guide)", "price": "₹499", "amenities": ["Wi-Fi", "Breakfast"], "link": "https://example.com/g1", "raw_text": "Bengaluru Wi-Fi Breakfast ₹499"},
        {"name": "Budget Hotel", "price": "₹1,000", "amenities": ["Wi-Fi", "Breakfast"], "link": "https://example.com/g2", "raw_text": "Bengaluru Wi-Fi Breakfast ₹1,000"},
        {"name": "Bengaluru hotels under 4000 INR booking tariff", "price": "₹5.68", "amenities": ["Wi-Fi", "Breakfast"], "link": "https://example.com/g3", "raw_text": "Bengaluru Wi-Fi Breakfast ₹5.68"},
        {"name": "Hotel Palm Grove Bengaluru", "price": "$560.00", "currency": "USD", "amenities": ["Wi-Fi", "Breakfast"], "link": "https://example.com/g4", "raw_text": "Bengaluru Wi-Fi Breakfast $560.00"},
    ):
        ok_x, _, _, _ = validate_entity_record(bad_rec, schema, contract)
        assert not ok_x, f"Expected rejection for {bad_rec['name']}"


def test_hotel_deliverable_structure_and_empty_fallback():
    contract = build_intent_contract("Find 3 hotels in Jaipur under ₹2,500")
    empty_deliv = build_hotel_deliverable(
        [],
        contract,
        external_links=[{"title": "Booking.com Jaipur", "url": "https://www.booking.com/city/in/jaipur.html"}],
    )
    assert empty_deliv["type"] == "hotel_results"
    assert empty_deliv["hotels"] == []
    assert len(empty_deliv["external_search_links"]) == 1
    assert "read-only" in empty_deliv["disclaimer"].lower()

    h1 = {
        "name": "Hotel Pearl Palace",
        "location": "Jaipur",
        "price": "₹1,800",
        "guest_rating": "4.5/5",
        "amenities": ["Wi-Fi", "Breakfast"],
        "link": "https://example.com/pearl",
        "source_url": "https://example.com/pearl",
    }
    h2 = {
        "name": "Zostel Jaipur",
        "location": "Jaipur",
        "price": "₹1,200",
        "guest_rating": "4.3/5",
        "amenities": ["Wi-Fi"],
        "link": "https://example.com/zostel",
        "source_url": "https://example.com/zostel",
    }
    deliv = build_hotel_deliverable([h1, h2], contract)
    assert deliv["type"] == "hotel_results"
    assert deliv["cheapest_name"] == "Zostel Jaipur"
    assert deliv["top_rated_name"] == "Hotel Pearl Palace"
    assert deliv["comparison_table"] is not None
    assert len(deliv["comparison_table"]["rows"]) == 2
    assert "Recommended:" in deliv["recommendation"]


@pytest.mark.asyncio
async def test_hotel_runner_recovery_and_honest_failure(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, patch

    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.execution.universal_navigator import UniversalNavigator
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "hotels.db"))
    await init_db()

    goal = "Find 2 hotels in Jaipur under ₹2,500 per night."
    tid = "task_htl_ok_001"
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    exa_bad = {
        "discovered_urls": ["https://example.com/best-hotels-jaipur"],
        "discovered_items": [
            {
                "url": "https://example.com/best-hotels-jaipur",
                "title": "Top 10 Best Hotels in Jaipur 2026",
                "snippet": "Travel guide to Jaipur hotels",
            }
        ],
    }
    tav_good = {
        "discovered_urls": ["https://www.booking.com/hotel/in/pearl-palace-jaipur.html"],
        "discovered_items": [
            {
                "url": "https://www.booking.com/hotel/in/pearl-palace-jaipur.html",
                "title": "Hotel Pearl Palace Heritage, Jaipur",
                "snippet": "Hotel Pearl Palace Heritage in Jaipur ₹1,800 per night. Guest rating 4.5/5. Free Wi-Fi, Breakfast.",
            },
            {
                "url": "https://www.booking.com/hotel/in/zostel-jaipur.html",
                "title": "Zostel Jaipur Hostel",
                "snippet": "Zostel Jaipur in Jaipur ₹1,200 per night. Guest rating 4.3/5. Free Wi-Fi, AC.",
            },
        ],
    }

    async def fake_nav(self, url, *args, **kwargs):
        raise RuntimeError(f"Page.goto: net::ERR_CONNECTION_RESET at {url}")

    with patch("backend.research.serpapi_provider.SerpApiProvider.is_configured", return_value=False), \
         patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[exa_bad, tav_good])), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=60.0)

    assert ctx.status == TaskStatus.COMPLETED
    deliv = ctx.extracted_data["deliverable"]
    assert deliv["type"] == "hotel_results"
    assert len(deliv["hotels"]) == 2
    assert deliv["recommendation"] is not None

    # Generic pages only -> must FAIL honestly with external_search_links
    tid_f = "task_htl_fail_001"
    await TaskRepository.create_task(tid_f, goal, goal, TaskType.RESEARCH, user_id="local_user")
    with patch("backend.research.serpapi_provider.SerpApiProvider.is_configured", return_value=False), \
         patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(return_value=exa_bad)), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx_f = await asyncio.wait_for(TaskRunner(task_id=tid_f, instruction=goal).run(), timeout=60.0)

    assert ctx_f.status == TaskStatus.FAILED
    assert ctx_f.extracted_data["deliverable"]["type"] == "hotel_results"
    assert ctx_f.extracted_data["deliverable"]["hotels"] == []
    assert len(ctx_f.extracted_data["deliverable"]["external_search_links"]) >= 1
