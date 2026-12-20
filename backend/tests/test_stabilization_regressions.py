from backend.flights.flight_engine import build_flight_deliverable
from backend.schemas.task import (
    build_intent_contract,
    detect_entity_schema,
    validate_entity_record,
    validate_evidence_text,
)


def test_complex_weather_location_and_ledger():
    p = (
        "Show today's weather in Bengaluru, including current temperature, feels-like temperature, "
        "humidity, wind speed, hourly rain probability, sunrise, sunset and the next 7 days of weather."
    )
    c = build_intent_contract(p)
    assert c["objective_type"] == "weather"
    assert c["weather_params"]["locations"] == ["Bengaluru"]
    assert c["requirement_ledger"]["location"] == "Bengaluru"
    assert c["requirement_ledger"]["domain"] == "weather"


def test_course_paragraph_rejected_and_scrimba_platform_bound():
    p = (
        "Find 3 genuinely free Python programming courses for absolute beginners. "
        "Include course name, platform, duration, topics covered, certificate availability and direct enrollment links."
    )
    c = build_intent_contract(p)
    s = detect_entity_schema(c)
    assert c["objective_type"] == "extraction"
    assert s["entity_type"] == "course"

    ok_para, _, _, _ = validate_entity_record(
        {
            "name": "Start by practicing variables and loops every day to build confidence in Python.",
            "link": "https://example.com/blog/python-tips",
            "raw_text": "Start by practicing variables and loops every day in Python free.",
        },
        s,
        c,
    )
    assert not ok_para

    ok_scrimba, norm, _, reason = validate_entity_record(
        {
            "name": "Learn Python for Free",
            "duration": "5 hours",
            "link": "https://scrimba.com/learn-python-c02",
            "raw_text": "Learn Python for Free on Scrimba 5 hours interactive course.",
        },
        s,
        c,
    )
    assert ok_scrimba, reason
    assert norm["platform"] == "Scrimba"


def test_gov_banner_rejected_from_research_evidence():
    banner = (
        "An official website of the United States government Here's how you know "
        "Official websites use .gov A .gov website belongs to an official government organization."
    )
    ok, _ = validate_evidence_text(banner, subject="artificial intelligence")
    assert not ok


def test_flight_route_page_currency_mismatch_and_unknown_fastest():
    p = "Find 3 flights from Bengaluru to Delhi on January 15, 2027, under ₹7,000 per person."
    c = build_intent_contract(p)
    s = detect_entity_schema(c)

    ok_agoda, _, _, _ = validate_entity_record(
        {
            "name": "Cheap Flights from Bengaluru to Delhi",
            "price": "₹5,500",
            "link": "https://www.agoda.com/flights/blr-del",
            "raw_text": "Cheap Flights from Bengaluru to Delhi ₹5,500",
        },
        s,
        c,
    )
    assert not ok_agoda

    ok_usd, _, _, _ = validate_entity_record(
        {
            "name": "IndiGo 6E 204",
            "airline": "IndiGo",
            "flight_number": "6E 204",
            "timing": "06:15 - 09:00",
            "price": "$103",
            "currency": "USD",
            "link": "https://www.goindigo.in/blr-del",
            "raw_text": "IndiGo 6E 204 06:15 - 09:00 $103",
        },
        s,
        c,
    )
    assert not ok_usd

    deliv = build_flight_deliverable(
        [
            {
                "name": "IndiGo 6E 204",
                "price": "₹6,552",
                "currency": "INR",
                "timing": "06:15 - 09:00",
                "duration": "",
                "stops": "",
                "link": "https://www.goindigo.in/blr-del",
                "source_url": "https://www.goindigo.in/blr-del",
            }
        ],
        c,
    )
    assert deliv["fastest_name"] is None


def test_hotel_category_page_and_starting_price_rejected():
    c = build_intent_contract("Find 3 hotels in Jaipur under ₹2,500 per night.")
    s = detect_entity_schema(c)
    ok_oyo, _, _, _ = validate_entity_record(
        {
            "name": "OYO Hotels in Jaipur",
            "price": "₹545",
            "link": "https://www.oyorooms.com/hotels-in-jaipur/",
            "raw_text": "OYO Hotels in Jaipur starting at ₹545 per night",
        },
        s,
        c,
    )
    assert not ok_oyo


def test_unseen_prompts_generalization_across_all_six_domains():
    # 1. Education unseen subject + Hinglish
    c_edu = build_intent_contract("Data structures seekhne ke liye 3 free courses batao")
    assert c_edu["objective_type"] == "extraction"
    assert c_edu["requested_count"] == 3
    assert c_edu["free_only"] is True
    assert "data structures" in (c_edu.get("course_subject") or "")
    assert c_edu["subjects"] == [c_edu["course_subject"]]

    # 2. Shopping unseen categories (mechanical keyboards, running shoes)
    c_kb = build_intent_contract("Find 3 mechanical keyboards under ₹4,000 in India")
    assert c_kb["objective_type"] == "shopping"
    assert c_kb["requested_count"] == 3
    assert c_kb["max_budget"] == 4000.0
    assert "mechanical keyboard" in c_kb["subjects"][0]

    c_sh = build_intent_contract("Mujhe 5000 ke andar 2 running shoes chahiye")
    assert c_sh["objective_type"] == "shopping"
    assert c_sh["requested_count"] == 2
    assert c_sh["max_budget"] == 5000.0
    assert "running shoes" in c_sh["subjects"][0]

    # 3. Weather unseen Hinglish comparison & multi-word city
    c_wc = build_intent_contract("Mumbai aur Pune ka mausam compare karo")
    assert c_wc["objective_type"] == "weather"
    assert c_wc["weather_params"]["is_comparison"] is True
    assert c_wc["weather_params"]["locations"] == ["Mumbai", "Pune"]

    c_sf = build_intent_contract("What is the weather in San Francisco tomorrow?")
    assert c_sf["objective_type"] == "weather"
    assert c_sf["weather_params"]["locations"] == ["San Francisco"]
    assert c_sf["weather_params"]["timeframe"] == "tomorrow"

    # 4. Research unseen topic
    c_res = build_intent_contract("Explain CRISPR gene editing, including its benefits, risks and medical applications.")
    assert c_res["objective_type"] in ("research", "summarization")
    assert "applications" in c_res["required_topics"]

    # 5. Hotel unseen city, boutique, multiple amenities, guests
    c_htl = build_intent_contract("Find 2 boutique hotels in Kochi for 3 guests with parking and pool under ₹4,500 per night")
    assert c_htl["objective_type"] == "hotel_search"
    assert c_htl["requested_count"] == 2
    assert c_htl["max_budget"] == 4500.0
    hp = c_htl["hotel_params"]
    assert hp["destination"].lower() == "kochi"
    assert hp["guests"] == 3
    assert hp["hotel_category"] == "boutique"
    assert "Pool" in hp["required_amenities"] and "Parking" in hp["required_amenities"]

    # 6. Flight unseen international route + cabin class
    c_flt = build_intent_contract("Find 2 business class flights from Mumbai to Singapore on March 20, 2027")
    assert c_flt["objective_type"] == "travel_search"
    assert c_flt["requested_count"] == 2
    tp = c_flt["travel_params"]
    assert tp["origin"].lower() == "mumbai"
    assert tp["destination"].lower() == "singapore"
    assert tp["cabin_class"] == "Business"


def test_dynamic_flight_presentation_baggage_priority_and_multi_airport():
    from backend.flights.flight_engine import extract_flights_from_text, resolve_city_airports

    assert resolve_city_airports("London") == ["LHR", "LGW", "STN"]
    assert resolve_city_airports("Goa") == ["GOI", "GOX"]
    assert resolve_city_airports("Varanasi") == ["VNS"]

    c = build_intent_contract("Find 2 flights from Delhi to London for 2 passengers with checked baggage under ₹45,000")
    flights = extract_flights_from_text(
        "Air India AI 161 02:30 07:45 9h 45m Non-stop 25kg check-in Refundable ₹42,000\n"
        "British Airways BA 142 10:15 15:30 9h 45m Non-stop ₹40,500",
        source_url="https://www.airindia.com/del-lhr",
        travel_params=c["travel_params"],
    )
    assert len(flights) == 2
    assert flights[0]["baggage"].lower().startswith("25kg")
    assert flights[0]["refundability"] == "Refundable"
    assert "for 2 pax" in flights[0]["total_fare"]

    deliv = build_flight_deliverable(flights, c)
    assert deliv["presentation"]["priority"] == "baggage"
    assert "Baggage" in deliv["comparison_table"]["headers"]
    assert "Air India AI 161" in deliv["recommendation"]

    # Fastest priority with unknown duration must NOT fabricate a fastest recommendation
    c_fast = build_intent_contract("Find fastest flight from Bengaluru to Delhi")
    deliv_nodur = build_flight_deliverable(
        [{"name": "IndiGo 6E 204", "airline": "IndiGo", "price": "₹5,500", "currency": "INR", "timing": "06:15 - 09:00", "duration": "", "stops": "Non-stop", "link": "https://www.goindigo.in/f1", "source_url": "https://www.goindigo.in/f1"}],
        c_fast,
    )
    assert deliv_nodur["fastest_name"] is None
    assert deliv_nodur["recommendation"] is None


def test_dynamic_hotel_presentation_room_offers_and_rating_priority():
    from backend.hotels.hotel_engine import build_hotel_deliverable, extract_hotels_from_text

    c = build_intent_contract("Find 2 highest rated hotels in Jaipur with breakfast availability and free cancellation under ₹4,000")
    hotels = extract_hotels_from_text(
        "Hotel Pearl Palace Heritage Deluxe Room ₹2,200 per night. Guest rating 4.7/5 (900 reviews). Free breakfast included, Free cancellation, Free Wi-Fi, AC.\n"
        "Hotel Pink City Inn Standard Room ₹1,900 per night. Guest rating 4.1/5 (210 reviews). Breakfast available at additional cost, Non-refundable, Free Wi-Fi.",
        source_url="https://www.booking.com/city/in/jaipur.html",
        source_title="Jaipur Hotels",
        hotel_params=c["hotel_params"],
    )
    assert len(hotels) == 2
    assert hotels[0]["breakfast_status"] == "Included"
    assert hotels[0]["cancellation_policy"] == "Free cancellation"
    assert hotels[1]["breakfast_status"] == "Paid add-on"
    assert hotels[1]["cancellation_policy"] == "Non-refundable"

    deliv = build_hotel_deliverable(hotels, c)
    assert deliv["stay"]["is_default_guests"] is True
    assert deliv["stay"]["price_indicative"] is True
    assert deliv["presentation"]["priority"] == "rating"
    assert "Breakfast" in deliv["comparison_table"]["headers"]
    assert "Cancellation" in deliv["comparison_table"]["headers"]
    assert "Pearl Palace" in deliv["recommendation"]
    assert deliv["cheapest_name"] == "Hotel Pearl Palace"


def test_final_stabilization_negative_and_generalization_cases():
    # 1. Conceptual explanation containing "compare" must NOT become entity extraction
    c_con = build_intent_contract("Explain the difference between AI, ML, and Deep Learning and compare their use cases.")
    assert c_con["objective_type"] == "conceptual_explanation"

    # 2. ALL-CAPS navigation heading "DISCOVER LEARNING RESOURCES" rejected for ML course
    c_ml = build_intent_contract("Find 3 genuinely free Machine Learning courses for absolute beginners.")
    s_ml = detect_entity_schema(c_ml)
    ok_nav, _, _, _ = validate_entity_record(
        {
            "name": "DISCOVER LEARNING RESOURCES",
            "platform": "Coursera",
            "free_status": "Free",
            "link": "https://www.coursera.org/resources",
            "raw_text": "DISCOVER LEARNING RESOURCES free online",
        },
        s_ml,
        c_ml,
    )
    assert not ok_nav

    # 3. 3-city weather comparison extracts all 3 cities
    c_wx3 = build_intent_contract("Compare today's weather in Bengaluru, Ranchi and Delhi.")
    assert c_wx3["objective_type"] == "weather"
    assert c_wx3["weather_params"]["locations"] == ["Bengaluru", "Ranchi", "Delhi"]

    # 4. Dynamic research subtopics parsed
    c_cyb = build_intent_contract("Research the impact of AI on cybersecurity. Explain its benefits, limitations, ethical challenges, applications and future scope.")
    for sub in ("benefits", "limitations", "ethical challenges", "applications", "future scope"):
        assert sub in c_cyb["required_topics"]

    # 5. Flight baggage priority with unverified baggage must not force a recommendation
    c_bag = build_intent_contract("Find 2 flights from Bengaluru to Delhi with checked baggage under ₹7,000")
    deliv_bag = build_flight_deliverable(
        [{"name": "IndiGo 6E 204", "airline": "IndiGo", "price": "₹5,500", "currency": "INR", "timing": "06:15 - 09:00", "duration": "2h 45m", "stops": "Non-stop", "baggage": "", "link": "https://www.goindigo.in/f1", "source_url": "https://www.goindigo.in/f1"}],
        c_bag,
    )
    assert deliv_bag["recommendation"] is None


def test_final_acceptance_domain_hardening():
    import re
    # 1. Shopping: reject feature-description titles, directory URLs, wired-for-wireless, and badge images
    c_shop = build_intent_contract("Find 3 wireless mice under ₹2,000 in India.")
    s_shop = detect_entity_schema(c_shop)
    ok_feat, _, _, _ = validate_entity_record(
        {"name": "Ergonomic Design, Silent Clicks, 1600 DPI", "price": "₹999", "currency": "INR", "link": "https://www.amazon.in/dp/B001"},
        s_shop, c_shop,
    )
    assert not ok_feat
    ok_feat2, _, _, _ = validate_entity_record(
        {"name": "Easy to Connect with the Included Usb Nano Receiver", "price": "₹1,449", "currency": "INR", "link": "https://www.moglix.com/p/mp/msn123"},
        s_shop, c_shop,
    )
    assert not ok_feat2
    ok_dir, _, _, _ = validate_entity_record(
        {"name": "Logitech M185 Wireless Mouse", "price": "₹999", "currency": "INR", "link": "https://www.amazon.in/b?node=1375425031"},
        s_shop, c_shop,
    )
    assert not ok_dir
    ok_wired, _, _, _ = validate_entity_record(
        {"name": "Dell MS116 Wired Optical Mouse", "price": "₹399", "currency": "INR", "link": "https://www.amazon.in/dp/B01"},
        s_shop, c_shop,
    )
    assert not ok_wired
    ok_good, norm_good, _, _ = validate_entity_record(
        {
            "name": "Logitech M185 Wireless Mouse",
            "price": "₹999",
            "currency": "INR",
            "image": "https://cdn.example.com/top-seller-badge.png",
            "link": "https://www.amazon.in/dp/B008QS7JN4",
        },
        s_shop, c_shop,
    )
    assert ok_good
    assert norm_good["image"] == ""

    # 2. Education: SQL and Database Management accepts CS50 SQL & Oracle Dev Gym
    c_sql = build_intent_contract("Find 3 free SQL and Database Management courses for beginners.")
    s_sql = detect_entity_schema(c_sql)
    ok_cs50, _, _, _ = validate_entity_record(
        {"name": "CS50's Introduction to Databases with SQL", "platform": "Harvard CS50", "free_status": "Free", "link": "https://cs50.harvard.edu/sql/2024/"},
        s_sql, c_sql,
    )
    assert ok_cs50
    ok_ora, _, _, _ = validate_entity_record(
        {"name": "Databases for Developers: Foundations", "platform": "Oracle Dev Gym", "free_status": "Free", "link": "https://devgym.oracle.com/pls/apex/f?p=10001"},
        s_sql, c_sql,
    )
    assert ok_ora

    # 3. Flight: relative date "next month" separated from destination Tokyo
    c_flt = build_intent_contract("Find flights from San Francisco to Tokyo next month")
    assert c_flt["objective_type"] == "travel_search"
    assert c_flt["travel_params"]["origin"] == "San Francisco"
    assert c_flt["travel_params"]["destination"] == "Tokyo"
    assert c_flt["travel_params"]["dest_code"] in ("HND", "NRT")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_flt["travel_params"].get("date") or "")

    # 4. Hotel: per-night budget not overridden by "total stay price" comparison column; reject dorms for 2 guests
    c_htl = build_intent_contract("Find 3 hotels in Hyderabad for January 22–24, 2027, for 2 guests under ₹3,500 per night. Compare per-night price, total stay price.")
    assert c_htl["hotel_params"]["budget_scope"] == "per_night"
    s_htl = detect_entity_schema(c_htl)
    ok_dorm, _, _, _ = validate_entity_record(
        {"name": "Zostel Hyderabad - Bed in 6-Bed Mixed Dorm", "price": "₹799", "currency": "INR", "location": "Hyderabad", "link": "https://www.booking.com/hotel/in/zostel-hyd.html"},
        s_htl, c_htl,
    )
    assert not ok_dorm

