"""Held-out unfamiliar-task acceptance suite across all domains (English, Hindi, Hinglish, and impossible requests)."""
from __future__ import annotations

import re
from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record
from backend.flights.flight_engine import build_flight_deliverable
from backend.hotels.hotel_engine import build_hotel_deliverable
from backend.aegis.demo_approval import AegisDemoManager


def test_unfamiliar_shopping_categories_and_hindi_hinglish():
    # Unseen category: mechanical keyboards / air purifiers in Hinglish
    c_kb = build_intent_contract("Mujhe programming ke liye 5000 ke andar 3 mechanical keyboards dhundh ke do.")
    assert c_kb["objective_type"] == "shopping"
    assert c_kb["requested_count"] == 3
    assert c_kb["max_budget"] == 5000.0
    assert c_kb["currency"] == "INR"
    s_kb = detect_entity_schema(c_kb)
    assert s_kb["entity_type"] == "product"

    # Reject feature-only / directory / over-budget
    ok_bad, _, _, _ = validate_entity_record(
        {"name": "Ergonomic Design, RGB Backlit Keys", "price": "₹3,499", "currency": "INR", "link": "https://www.amazon.in/dp/B099"},
        s_kb, c_kb,
    )
    assert not ok_bad
    ok_over, _, _, _ = validate_entity_record(
        {"name": "Keychron K2 Mechanical Keyboard", "price": "₹7,999", "currency": "INR", "link": "https://www.amazon.in/dp/B088"},
        s_kb, c_kb,
    )
    assert not ok_over
    ok_good, _, _, _ = validate_entity_record(
        {"name": "Redragon K552 Kumara Mechanical Keyboard", "price": "₹2,999", "currency": "INR", "specs": "Outemu Blue Switches, 87-Key TKL", "link": "https://www.amazon.in/dp/B016MAK38U"},
        s_kb, c_kb,
    )
    assert ok_good


def test_unfamiliar_education_subjects():
    c_bio = build_intent_contract("Find 3 free Bioinformatics and Genomics courses for beginners.")
    assert c_bio["objective_type"] == "extraction"
    assert c_bio["requested_count"] == 3
    s_bio = detect_entity_schema(c_bio)
    assert s_bio["entity_type"] == "course"

    ok_c, _, _, _ = validate_entity_record(
        {"name": "Genomic Data Science Specialization", "platform": "Coursera", "free_status": "Free", "link": "https://www.coursera.org/specializations/genomic-data-science"},
        s_bio, c_bio,
    )
    assert ok_c
    ok_nav, _, _, _ = validate_entity_record(
        {"name": "EXPLORE ALL COURSES", "platform": "Coursera", "free_status": "Free", "link": "https://www.coursera.org/courses"},
        s_bio, c_bio,
    )
    assert not ok_nav


def test_unfamiliar_research_and_conceptual_and_comparison():
    c_res = build_intent_contract("Research solid-state batteries for electric vehicles. Explain their benefits, limitations, manufacturing challenges and future scope.")
    assert c_res["objective_type"] == "research"
    for sub in ("benefits", "limitations", "manufacturing challenges", "future scope"):
        assert sub in c_res["required_topics"]

    c_con = build_intent_contract("Explain the difference between REST and GraphQL APIs.")
    assert c_con["objective_type"] == "conceptual_explanation"

    c_cmp = build_intent_contract("Compare Rust and Go based on memory safety, concurrency and ecosystem.")
    assert c_cmp["objective_type"] == "comparison"
    assert "rust" in c_cmp["subjects"] and "go" in c_cmp["subjects"]


def test_unfamiliar_international_weather_and_hinglish():
    c_wx = build_intent_contract("Compare today's weather in Zurich, Kyoto and Reykjavik.")
    assert c_wx["objective_type"] == "weather"
    assert c_wx["weather_params"]["locations"] == ["Zurich", "Kyoto", "Reykjavik"]

    c_wx_hi = build_intent_contract("Kal Jaipur mein baarish hogi kya?")
    assert c_wx_hi["objective_type"] == "weather"
    assert c_wx_hi["weather_params"]["day_offset"] == 1
    assert any("jaipur" in l.lower() for l in c_wx_hi["weather_params"]["locations"])


def test_unfamiliar_flights_relative_dates_and_impossible_constraints():
    c_flt = build_intent_contract("Find direct flights from Seattle to Amsterdam next week for 2 passengers in Business class.")
    assert c_flt["objective_type"] == "travel_search"
    assert c_flt["travel_params"]["origin"] == "Seattle"
    assert c_flt["travel_params"]["destination"] == "Amsterdam"
    assert c_flt["travel_params"]["origin_code"] == "SEA"
    assert c_flt["travel_params"]["dest_code"] == "AMS"
    assert c_flt["travel_params"]["passengers"] == 2
    assert c_flt["travel_params"]["cabin_class"] == "Business"
    assert c_flt["travel_params"]["direct_only"] is True
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_flt["travel_params"].get("date") or "")

    # Impossible constraint: connecting flight must be rejected for direct_only
    s_flt = detect_entity_schema(c_flt)
    ok_conn, _, _, _ = validate_entity_record(
        {"name": "Delta DL142", "airline": "Delta", "flight_number": "DL142", "stops": "1 stop", "timing": "14:00 - 09:00", "price": "₹95,000", "currency": "INR", "link": "https://www.delta.com/f1"},
        s_flt, c_flt,
    )
    assert not ok_conn
    deliv_empty = build_flight_deliverable([], c_flt)
    assert deliv_empty["flights"] == []
    assert deliv_empty["recommendation"] is None


def test_unfamiliar_hotels_total_stay_budget_strict_enforcement():
    # ₹3,658 total stay MUST be rejected when ₹3,500 total-stay budget is requested
    c_tot = build_intent_contract("Find 3 hotels in Pune for February 10–12, 2027, for 2 guests under ₹3,500 total stay.")
    assert c_tot["objective_type"] == "hotel_search"
    assert c_tot["hotel_params"]["budget_scope"] == "total"
    assert c_tot["max_budget"] == 3500.0
    s_tot = detect_entity_schema(c_tot)

    ok_over_tot, _, _, reason = validate_entity_record(
        {
            "name": "Hotel Shreyas Pune",
            "location": "Pune",
            "price": "₹1,829",
            "total_price": "₹3,658",
            "currency": "INR",
            "link": "https://www.booking.com/hotel/in/shreyas-pune.html",
        },
        s_tot, c_tot,
    )
    assert not ok_over_tot
    assert "3,658" in reason or "Exceeds budget" in reason

    ok_under_tot, _, _, _ = validate_entity_record(
        {
            "name": "Hotel Deccan Pavilion Pune",
            "location": "Pune",
            "price": "₹1,650",
            "total_price": "₹3,300",
            "currency": "INR",
            "link": "https://www.booking.com/hotel/in/deccan-pavilion.html",
        },
        s_tot, c_tot,
    )
    assert ok_under_tot
    deliv_h = build_hotel_deliverable([], c_tot)
    assert deliv_h["hotels"] == []
    assert deliv_h["recommendation"] is None
