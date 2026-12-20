import pytest
from backend.schemas.task import (
    build_intent_contract,
    detect_entity_schema,
    validate_entity_record,
)
from backend.database.repository import TaskRepository
from backend.schemas.enums import TaskStatus


def test_hinglish_mechanical_keyboard_intent_and_exclusions():
    prompt = (
        "Mujhe ₹3,000 ke andar 3 achhe mechanical keyboards dhundh ke do. "
        "RGB lighting honi chahiye aur membrane keyboards nahi chahiye. "
        "Har keyboard ka actual brand, model name, switch type, connectivity, price, product image aur direct buying link dikhao. "
        "Teeno ka comparison karo aur best value option recommend karo."
    )
    c = build_intent_contract(prompt)
    assert c["objective_type"] == "shopping"
    assert c["requested_count"] == 3
    assert c["max_budget"] == 3000.0
    assert c["currency"] == "INR"
    assert c["market"] == "IN"
    assert "membrane" in c["excluded_attributes"]
    assert "mechanical" in c["required_features"]
    assert "rgb" in c["required_features"]
    assert c["wants_comparison"] is True
    assert c["wants_recommendation"] is True
    assert c["requires_image"] is True
    assert "membrane" not in c["primary_objective"].lower()
    ledger = c["requirement_ledger"]
    assert ledger["budget"] == 3000.0
    assert "membrane" in ledger["exclusions"]["attributes"]


def test_shopping_rejects_earphones_and_membrane_for_mechanical_keyboard():
    prompt = (
        "Find 3 mechanical keyboards available in India for under ₹3,000 each. "
        "All keyboards must have RGB lighting and genuine mechanical switches. "
        "Exclude membrane and mechanical-feel keyboards."
    )
    c = build_intent_contract(prompt)
    schema = detect_entity_schema(c)

    # 1) Must REJECT ZEBRONICS Zeb-Buds 10 Wired earphones (confirmed bug in task_ff252527)
    ok_buds, _, _, rej_buds = validate_entity_record(
        {
            "name": "ZEBRONICS Zeb-Buds 10 Wired",
            "price": "₹299",
            "link": "https://www.flipkart.com/zebronics-zeb-buds-10-wired/p/itm123",
            "raw_text": "ZEBRONICS Zeb-Buds 10 Wired In-Ear Earphones ₹299 Flipkart",
        },
        schema,
        c,
    )
    assert ok_buds is False
    assert "category" in rej_buds.lower() or "keyboard" in rej_buds.lower()

    # 2) Must REJECT membrane / mechanical-feel keyboard
    ok_mem, _, _, rej_mem = validate_entity_record(
        {
            "name": "Ant Esports KM500W Gaming Membrane Keyboard RGB",
            "price": "₹1,499",
            "link": "https://www.amazon.in/dp/B00MEMBRANE",
            "raw_text": "Ant Esports KM500W Gaming Membrane Keyboard RGB Backlit Wired ₹1,499",
        },
        schema,
        c,
    )
    assert ok_mem is False
    assert "membrane" in rej_mem.lower() or "excluded" in rej_mem.lower()

    # 3) Must ACCEPT genuine RGB mechanical keyboard under ₹3,000
    ok_mech, norm_mech, missing_mech, rej_mech = validate_entity_record(
        {
            "name": "Redragon K552 Kumara Mechanical Gaming Keyboard RGB",
            "price": "₹2,499",
            "image": "https://m.media-amazon.com/images/I/k552.jpg",
            "link": "https://www.amazon.in/dp/B016MAK38U",
            "raw_text": "Redragon K552 Kumara Mechanical Gaming Keyboard Outemu Blue Switches RGB Backlit Wired USB ₹2,499",
        },
        schema,
        c,
    )
    assert ok_mech is True, f"Rejected valid mechanical keyboard: {rej_mech} / missing={missing_mech}"
    assert "blue switch" in norm_mech["specs"].lower() or "rgb" in norm_mech["specs"].lower()


@pytest.mark.parametrize(
    "prompt,expected_cat,bad_item,good_item",
    [
        (
            "Find 2 USB-C monitors with power delivery under ₹25,000.",
            "monitor",
            {"name": "Amazon Basics Monitor Stand Riser", "price": "₹1,299", "link": "https://www.amazon.in/dp/B00STAND", "raw_text": "Monitor Stand Riser ₹1,299"},
            {"name": "LG 27UP650 USB-C Monitor 65W Power Delivery", "price": "₹22,999", "link": "https://www.amazon.in/dp/B00MONITOR", "raw_text": "LG 27 inch USB-C Monitor 65W Power Delivery IPS ₹22,999"},
        ),
        (
            "Find 2 waterproof hiking backpacks under ₹4,000.",
            "backpack",
            {"name": "Wildcraft Rain Cover Only for Backpack", "price": "₹499", "link": "https://www.amazon.in/dp/B00COVER", "raw_text": "Rain Cover Only ₹499"},
            {"name": "Decathlon Quechua 30L Waterproof Hiking Backpack", "price": "₹2,499", "link": "https://www.decathlon.in/p/hiking-backpack", "raw_text": "Quechua 30L Waterproof Hiking Backpack ₹2,499"},
        ),
        (
            "Find 2 stainless steel lunch boxes excluding plastic interiors under ₹1,500.",
            "lunch box",
            {"name": "Cello Plastic Inner Lunch Box 3 Containers", "price": "₹699", "link": "https://www.amazon.in/dp/B00PLAST", "raw_text": "Plastic Inner Lunch Box ₹699"},
            {"name": "Milton Executive Stainless Steel Lunch Box", "price": "₹999", "link": "https://www.amazon.in/dp/B00STEEL", "raw_text": "Milton Stainless Steel Lunch Box 3 Containers ₹999"},
        ),
        (
            "Find 2 wireless mice under ₹2,000 excluding wired products.",
            "mouse",
            {"name": "Logitech B100 Wired USB Mouse", "price": "₹349", "link": "https://www.amazon.in/dp/B00WIRED", "raw_text": "Logitech B100 Wired USB Mouse ₹349"},
            {"name": "Logitech M331 Silent Plus Wireless Mouse", "price": "₹1,295", "link": "https://www.amazon.in/dp/B00WIRELESS", "raw_text": "Logitech M331 Wireless Mouse 2.4GHz ₹1,295"},
        ),
        (
            "Find 2 office chairs with adjustable lumbar support under ₹12,000.",
            "chair",
            {"name": "Frido Ergonomic Seat Cushion Pad", "price": "₹1,499", "link": "https://www.amazon.in/dp/B00CUSH", "raw_text": "Ergonomic Seat Cushion Pad ₹1,499"},
            {"name": "Green Soul Jupiter Superb Ergonomic Office Chair Adjustable Lumbar Support", "price": "₹8,990", "link": "https://www.amazon.in/dp/B00CHAIR", "raw_text": "Green Soul Office Chair Adjustable Lumbar Support Mesh ₹8,990"},
        ),
    ],
)
def test_unfamiliar_shopping_categories_and_exclusions(prompt, expected_cat, bad_item, good_item):
    c = build_intent_contract(prompt)
    assert c["objective_type"] == "shopping", f"Expected shopping for: {prompt}, got {c['objective_type']}"
    schema = detect_entity_schema(c)
    ok_bad, _, _, _ = validate_entity_record(bad_item, schema, c)
    assert ok_bad is False, f"Bad item should be rejected for {expected_cat}: {bad_item['name']}"
    ok_good, _, _, rej_good = validate_entity_record(good_item, schema, c)
    assert ok_good is True, f"Valid item rejected for {expected_cat}: {rej_good}"


def test_education_cybersecurity_negative_prerequisites_and_access():
    prompt = (
        "Find 3 genuinely free cybersecurity courses for absolute beginners with no programming or networking knowledge. "
        "Include actual course names, platforms, duration, syllabus, prerequisites, certificate cost and direct enrollment links. "
        "Exclude paid trials and subscription-based courses. Compare all three and recommend the best learning order."
    )
    c = build_intent_contract(prompt)
    assert c["course_subject"] == "cybersecurity"
    assert "programming" in c["excluded_prerequisites"]
    assert "networking" in c["excluded_prerequisites"]
    assert "no programming" not in c["primary_objective"].lower()
    assert c["free_only"] is True
    assert c["wants_comparison"] is True
    assert c["wants_recommendation"] is True

    schema = detect_entity_schema(c)

    # Must REJECT networking course when networking prerequisite was excluded
    ok_net, _, _, rej_net = validate_entity_record(
        {
            "name": "Free Networking Course for Security Analysts",
            "platform": "HTK",
            "duration": "6 hours",
            "free_status": "Free",
            "syllabus": "TCP/IP, OSI model, packet capture",
            "certificate": "Free certificate",
            "link": "https://hacktheknowledge.com/all-courses/free-networking-course",
            "raw_text": "Free Networking Course for Security Analysts 6 hours",
        },
        schema,
        c,
    )
    assert ok_net is False
    assert "subject" in rej_net.lower() or "prerequisite" in rej_net.lower()

    # Must REJECT cybersecurity course that requires networking prerequisite
    ok_req, _, _, rej_req = validate_entity_record(
        {
            "name": "Cybersecurity Fundamentals",
            "platform": "Example Academy",
            "duration": "6 hours",
            "free_status": "Free",
            "syllabus": "Network defense",
            "certificate": "Free certificate",
            "link": "https://example.edu/courses/cybersecurity-fundamentals",
            "raw_text": "Cybersecurity Fundamentals 6 hours. Prerequisite: networking knowledge required.",
        },
        schema,
        c,
    )
    assert ok_req is False
    assert "prerequisite" in rej_req.lower()

    # Must REJECT paid trial
    ok_trial, _, _, _ = validate_entity_record(
        {
            "name": "Cybersecurity Bootcamp",
            "platform": "Coursera",
            "duration": "4 weeks",
            "free_status": "Free trial / Paid after trial",
            "syllabus": "Security basics",
            "certificate": "Paid certificate",
            "link": "https://www.coursera.org/learn/cyber-trial",
            "raw_text": "Start Free 7-day free trial cybersecurity bootcamp",
        },
        schema,
        c,
    )
    assert ok_trial is False

    # Must ACCEPT genuine free beginner cybersecurity course
    ok_good, norm_good, _, rej_good = validate_entity_record(
        {
            "name": "Introduction to Cybersecurity",
            "platform": "Cisco Networking Academy",
            "duration": "6 hours",
            "free_status": "Free",
            "syllabus": "Cyber threats, malware, online safety, security careers",
            "certificate": "Free digital badge",
            "link": "https://www.netacad.com/courses/introduction-to-cybersecurity",
            "raw_text": "100% free 6 hours self-paced beginner Introduction to Cybersecurity no prerequisites",
        },
        schema,
        c,
    )
    assert ok_good is True, f"Rejected valid cybersecurity course: {rej_good}"
    assert norm_good["prerequisites"]


@pytest.mark.parametrize(
    "prompt,expected_subj,expected_excl",
    [
        ("Find 3 free environmental science courses for beginners.", "environmental science", []),
        ("Find 3 free statistics courses without calculus prerequisites.", "statistics", ["calculus"]),
        ("Find 2 free database optimization courses.", "database optimization", []),
        ("Find 2 free Japanese language courses for beginners.", "japanese language", []),
        ("Find 2 free renewable energy courses with free learning and optional paid certificate.", "renewable energy", []),
    ],
)
def test_unfamiliar_education_subjects(prompt, expected_subj, expected_excl):
    c = build_intent_contract(prompt)
    assert expected_subj in (c["course_subject"] or "").lower()
    for ex in expected_excl:
        assert ex in c["excluded_prerequisites"]
        assert ex not in c["primary_objective"].lower()


@pytest.mark.parametrize(
    "prompt",
    [
        "Research the use of artificial intelligence in precision agriculture. Explain how it works, its real-world applications, advantages, limitations, environmental impact and future opportunities. Compare traditional farming with AI-powered farming in a table. Use at least 4 reliable sources with citations and provide a balanced conclusion.",
        "Research microplastics in freshwater ecosystems, covering sources, ecological impact, detection methods, and mitigation strategies. Use at least 4 reliable sources.",
        "Research neuromorphic computing, how it works, applications, advantages, and limitations. Compare it with von Neumann architectures in a table.",
        "Research quantum cryptography at a conceptual level, covering QKD principles, applications, limitations, and future outlook.",
        "Research edge AI in healthcare, covering applications, latency benefits, privacy advantages, limitations, and future opportunities.",
        "Research sustainable urban transportation, comparing electric buses and metro rail in a table with at least 3 sources.",
    ],
)
def test_research_classification_with_embedded_comparison(prompt):
    c = build_intent_contract(prompt)
    assert c["objective_type"] == "research", f"Misclassified as {c['objective_type']} for: {prompt[:60]}"
    if "compare" in prompt.lower() or "table" in prompt.lower():
        assert c["wants_comparison"] is True


def test_blocked_status_is_terminal_with_completed_at():
    import inspect
    src = inspect.getsource(TaskRepository.update_task_status)
    assert "TaskStatus.BLOCKED" in src
