"""Held-out 60-task generalization evaluation suite across all BENNIE capabilities."""
from __future__ import annotations

import pytest
from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record
from backend.tools.registry import select_capabilities_for_contract


# 60 diverse held-out natural-language tasks (unfamiliar products, subjects, cities, Hinglish, typos, exclusions, cross-domain, follow-ups, ambiguous)
_GENERALIZATION_CASES = [
    # 1-10: Shopping (English, Hinglish, typos, exclusions, budgets)
    ("Find 3 ergonomic standing desks under ₹15,000 in India.", "shopping", 3, 15000.0),
    ("Mujhe 4000 ke andar 2 noise cancelling headphones chahiye without Boat.", "shopping", 2, 4000.0),
    ("Compare 3 air purifiers under ₹12,000 for home use.", "shopping", 3, 12000.0),
    ("Find 3 mechanical keyboards under ₹5,000 excluding Cosmic Byte.", "shopping", 3, 5000.0),
    ("25 hazaar ke andar 3 best smartfone dhundh ke do.", "shopping", 3, 25000.0),
    ("Find 2 stainless steel water bottles 1000ml under ₹1,000.", "shopping", 2, 1000.0),
    ("Show 3 black oversized cotton t-shirts under ₹1,500.", "shopping", 3, 1500.0),
    ("Find 3 laptopp backpacks under ₹2,500 in India.", "shopping", 3, 2500.0),
    ("Mujhe coding ke liye 55000 ke andar 3 laptops dikhao.", "shopping", 3, 55000.0),
    ("Find 2 DSLR cameras under ₹50,000.", "shopping", 2, 50000.0),
    # 11-20: Education (unfamiliar subjects, free vs certificate)
    ("Find 3 free Astrophysics and Cosmology courses for beginners.", "extraction", 3, None),
    ("Find 2 free Kubernetes and Docker courses with hands-on labs.", "extraction", 2, None),
    ("Mujhe bilkul basic se Rust programming seekhne ke liye 3 free courses batao.", "extraction", 3, None),
    ("Find 3 free Data Engineering courses for intermediate learners.", "extraction", 3, None),
    ("Find 2 genuinely free Cybersecurity fundamentals courses.", "extraction", 2, None),
    ("Show 3 free UI/UX Design courses for beginners.", "extraction", 3, None),
    ("Find 3 free Embedded Systems and Microcontroller courses.", "extraction", 3, None),
    ("Find 2 free Financial Accounting courses online.", "extraction", 2, None),
    ("Find 3 free Natural Language Processing courses.", "extraction", 3, None),
    ("Find 3 free Bioinformatics and Genomics courses.", "extraction", 3, None),
    # 21-30: Research & Comparison & Conceptual
    ("Research CRISPR gene editing. Explain its benefits, limitations, ethical challenges and future scope.", "research", None, None),
    ("Research solid-state batteries for EVs. Explain their benefits, limitations and future opportunities.", "research", None, None),
    ("Research quantum cryptography. Cover its advantages, drawbacks and real-world applications.", "research", None, None),
    ("Compare PostgreSQL and MongoDB based on schema, scalability and ACID compliance.", "comparison", None, None),
    ("Compare Rust and Go based on memory safety, concurrency and ecosystem.", "comparison", None, None),
    ("Explain the difference between TCP and UDP.", "conceptual_explanation", None, None),
    ("Explain the difference between REST and GraphQL APIs.", "conceptual_explanation", None, None),
    ("What is virtual memory in operating systems?", "conceptual_explanation", None, None),
    ("Define eventual consistency in distributed systems.", "conceptual_explanation", None, None),
    ("Research desalination technologies. Explain their benefits, energy cost and environmental impact.", "research", None, None),
    # 31-40: Weather (international, Hinglish, typos, multi-city)
    ("Compare today's weather in Zurich, Kyoto and Reykjavik.", "weather", None, None),
    ("What is the current weather in Oslo?", "weather", None, None),
    ("Tomorrow's weather forecast for Toronto.", "weather", None, None),
    ("Kal Ranchi mein baarish hogi kya?", "weather", None, None),
    ("Check weathr in Hydrabad today.", "weather", None, None),
    ("Compare weather in Cairo, Nairobi and Cape Town.", "weather", None, None),
    ("7-day forecast for Vancouver.", "weather", None, None),
    ("Aaj Bengluru ka mausam kaisa hai?", "weather", None, None),
    ("Hourly temperature in Seoul today.", "weather", None, None),
    ("Compare weather in Mumbai and Pune.", "weather", None, None),
    # 41-50: Flights & Hotels (relative dates, budgets, typos, Hinglish)
    ("Find flights from San Francisco to Tokyo next month.", "travel_search", 3, None),
    ("Find direct flights from Seattle to Amsterdam next week for 2 passengers in Business class.", "travel_search", 3, None),
    ("Find 2 cheapest fligts from Bengaluru to Delhi tomorrow under ₹7,000.", "travel_search", 2, 7000.0),
    ("Delhii se Mumbay ki flights kal ke liye dikhao.", "travel_search", 3, None),
    ("Find round-trip flights from London to New York on January 20, 2027 returning January 27, 2027.", "travel_search", 3, None),
    ("Find 3 hotels in Vienna for March 10–12, 2027, for 2 guests under ₹9,000 per night.", "hotel_search", 3, 9000.0),
    ("Find 3 hotels in Pune for February 10–12, 2027, for 2 guests under ₹3,500 total stay.", "hotel_search", 3, 3500.0),
    ("Find 2 4-star hotels in Kochi with free Wi-Fi under ₹4,500 per night.", "hotel_search", 2, 4500.0),
    ("Find 3 hotls in Jaipur under ₹3,000 per night.", "hotel_search", 3, 3000.0),
    ("Find 2 boutique hotels in Udaipur with breakfast under ₹6,000 per night.", "hotel_search", 2, 6000.0),
    # 51-60: Cross-domain, Follow-ups, Clarification, Short commands
    ("Check today's weather in Tokyo and find 2 flights from Delhi to Tokyo next week.", "cross_domain", None, None),
    ("Find 2 hotels in Goa under ₹4,000 per night and check today's weather in Goa.", "cross_domain", None, None),
    ("Remove the expensive options.", "follow_up:remove_expensive", None, None),
    ("Compare the first and third results.", "follow_up:compare_indices", None, None),
    ("Explain the previous result in Hindi.", "follow_up:explain_hindi", None, None),
    ("Find alternatives with the same specifications.", "follow_up:same_spec_alternatives", None, None),
    ("Change the destination to Mysore.", "follow_up:change_destination", None, None),
    ("Find flights", "clarify:travel_search", None, None),
    ("Check weather", "clarify:weather", None, None),
    ("Find hotels", "clarify:hotel_search", None, None),
]


@pytest.mark.parametrize("prompt,expected_kind,exp_count,exp_budget", _GENERALIZATION_CASES)
def test_generalization_60_tasks(prompt, expected_kind, exp_count, exp_budget):
    c = build_intent_contract(prompt)
    caps = select_capabilities_for_contract(c)
    assert len(caps) >= 1

    if expected_kind == "cross_domain":
        assert c["is_cross_domain"] is True
        assert len(c["sub_objectives"]) >= 2
        assert c["expected_deliverable"] == "mixed_domain"
    elif expected_kind.startswith("follow_up:"):
        assert c["follow_up_type"] == expected_kind.split(":", 1)[1]
        assert "persistent_memory" in caps
    elif expected_kind.startswith("clarify:"):
        assert c["needs_clarification"] is True
        assert c["clarification_question"]
        assert caps == ["clarification"]
    else:
        assert c["objective_type"] == expected_kind

    if exp_count is not None:
        assert c["requested_count"] == exp_count
    if exp_budget is not None:
        assert c["max_budget"] == exp_budget


def test_generalization_impossible_and_exclusion_validation():
    # Impossible negative exclusion
    c = build_intent_contract("Mujhe 4000 ke andar 2 noise cancelling headphones chahiye without Boat.")
    s = detect_entity_schema(c)
    ok_boat, _, _, reason = validate_entity_record(
        {"name": "boAt Rockerz 550 Headphones", "price": "₹1,799", "currency": "INR", "specs": "50mm Drivers, 20H", "link": "https://www.amazon.in/dp/B0856HY85J"},
        s, c,
    )
    assert not ok_boat
    assert "Boat" in reason or "boat" in reason.lower()
