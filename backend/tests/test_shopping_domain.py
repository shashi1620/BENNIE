import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch
import pytest

from backend.schemas.task import TaskStatus, TaskType, build_intent_contract, detect_entity_schema, validate_entity_record
from backend.research.search_providers import SearchProviderManager


class _ShoppingFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/jsonld-phone":
            html = """<!doctype html>
<html>
<head>
  <title>Redmi Note 14 Pro 5G - Store</title>
  <meta property="og:image" content="https://cdn.example.com/redmi-note-14.jpg" />
  <script type="application/ld+json">
  {
    "@context": "https://schema.org/",
    "@type": "Product",
    "name": "Redmi Note 14 Pro 5G (8GB RAM, 128GB)",
    "brand": {"@type": "Brand", "name": "Xiaomi"},
    "description": "50MP OIS camera, 5500mAh battery, 120Hz AMOLED display",
    "image": "https://cdn.example.com/redmi-note-14.jpg",
    "offers": {
      "@type": "Offer",
      "priceCurrency": "INR",
      "price": "23999",
      "availability": "https://schema.org/InStock"
    }
  }
  </script>
</head>
<body><main><h1>Redmi Note 14 Pro 5G</h1><p>₹23,999 • 50MP camera • 5500mAh battery</p></main></body>
</html>"""
        else:
            html = "<html><head><title>Empty</title></head><body><p>Empty page</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        return


def test_shopping_intent_hinglish_numeric_and_unseen_categories():
    c1 = build_intent_contract("Mujhe ₹25,000 ke andar 3 achhe smartphones dhundh ke do. Camera aur battery achhi honi chahiye.")
    assert c1["objective_type"] == "shopping"
    assert c1["max_budget"] == 25000.0
    assert c1["currency"] == "INR"
    assert c1["market"] == "IN"
    assert c1["requested_count"] == 3
    assert "india" in c1["search_query"].lower()

    c2 = build_intent_contract("College ke liye comfortable shoes dikhao under 25 hazaar")
    assert c2["objective_type"] == "shopping"
    assert c2["max_budget"] == 25000.0

    c3 = build_intent_contract("Find a refrigerator suitable for a small family ₹20,000-₹30,000")
    assert c3["objective_type"] == "shopping"
    assert c3["min_budget"] == 20000.0 and c3["max_budget"] == 30000.0
    assert detect_entity_schema(c3)["entity_type"] == "product"

    c4 = build_intent_contract("Suggest a gift for my friend under ₹500")
    assert c4["objective_type"] == "shopping"
    assert c4["max_budget"] == 500.0


def test_shopping_validation_gates_all_failure_modes():
    c = build_intent_contract("Mujhe ₹25,000 ke andar 3 achhe smartphones dhundh ke do. Camera aur battery achhi honi chahiye.")
    s = detect_entity_schema(c)

    # 1. News article rejected
    ok, _, _, _ = validate_entity_record(
        {"name": "Best Smartphones Under 25000", "attribution": "₹22,000 50MP camera", "link": "https://gadgets360.com/news/best-phones"},
        s, c,
    )
    assert not ok

    # 2. Category page rejected
    ok, _, _, _ = validate_entity_record(
        {"name": "Smartphones", "attribution": "₹19,999 camera battery", "link": "https://example.in/category/smartphones"},
        s, c,
    )
    assert not ok

    # 3. Wrong currency rejected
    ok, _, _, _ = validate_entity_record(
        {"name": "Pixel 8a", "attribution": "$399 64MP camera 4492mAh battery", "link": "https://store.google.com/pixel-8a"},
        s, c,
    )
    assert not ok

    # 4. Over-budget rejected
    ok, _, _, _ = validate_entity_record(
        {"name": "OnePlus 13R", "attribution": "₹39,999 50MP camera 6000mAh battery", "link": "https://amazon.in/dp/B001"},
        s, c,
    )
    assert not ok

    # 5. Wrong-market US retailer rejected
    ok, _, _, _ = validate_entity_record(
        {"name": "Moto G Power", "attribution": "₹18,000 50MP camera 5000mAh battery", "link": "https://www.bestbuy.com/site/moto-g/123.p"},
        s, c,
    )
    assert not ok

    # 6. EMI-only text does not satisfy full price
    ok, _, _, _ = validate_entity_record(
        {"name": "iQOO Z9", "attribution": "₹1,999 per month EMI 50MP camera 5000mAh battery", "link": "https://amazon.in/dp/B002"},
        s, c,
    )
    assert not ok

    # 7. Valid Indian product accepted
    ok, norm, _, _ = validate_entity_record(
        {"name": "iQOO Z9s 5G", "attribution": "₹19,999 • 50MP Sony IMX882 camera • 5500mAh battery", "link": "https://www.amazon.in/dp/B0D7Z9"},
        s, c,
    )
    assert ok and norm["price"] == "₹19,999" and norm["currency"] == "INR"


@pytest.mark.asyncio
async def test_shopping_jsonld_fallback_comparison_and_budget_exhaustion(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.orchestration.task_runner import TaskRunner

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "shop_e2e.db"))
    monkeypatch.setattr(settings, "search_max_calls_per_task", 8)
    await init_db()

    srv = HTTPServer(("127.0.0.1", 0), _ShoppingFixtureHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        # 1) Exa returns news/US links -> Tavily fallback returns 3 valid INR headphones + comparison + recommendation
        goal_hp = "Find 3 wireless headphones under ₹5,000 and compare their battery life and features. Recommend the best option."
        exa_bad = {
            "success": True, "provider": "exa", "display_name": "Exa",
            "discovered_urls": [f"http://127.0.0.1:{port}/empty"],
            "discovered_items": [{"url": "https://example.com/news/best-headphones", "title": "Best Headphones 2026", "snippet": "$199"}],
        }
        tav_good = {
            "success": True, "provider": "tavily", "display_name": "Tavily",
            "discovered_urls": [
                "https://www.amazon.in/dp/B0SONY",
                "https://www.flipkart.com/jbl-tune-770nc/p/itm1",
                "https://www.croma.com/soundcore-q20i/p/123",
            ],
            "discovered_items": [
                {"url": "https://www.amazon.in/dp/B0SONY", "title": "Sony WH-CH520", "snippet": "₹4,490 • 50 hours battery life, multipoint Bluetooth"},
                {"url": "https://www.amazon.in/dp/B0SONY-ALT", "title": "Sony WH-CH520 - Flipkart", "snippet": "₹4,499 • 50 hours battery life"},  # duplicate identity
                {"url": "https://www.flipkart.com/jbl-tune-770nc/p/itm1", "title": "JBL Tune 770NC", "snippet": "₹4,999 • Adaptive ANC, 70 hours battery life"},
                {"url": "https://www.croma.com/soundcore-q20i/p/123", "title": "Anker Soundcore Q20i", "snippet": "₹4,299 • Hybrid ANC, 40 hours battery life"},
            ],
        }
        tid1 = "task_shop_hp_001"
        await TaskRepository.create_task(tid1, goal_hp, goal_hp, TaskType.RESEARCH, user_id="local_user")
        with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[exa_bad, tav_good])):
            ctx1 = await asyncio.wait_for(TaskRunner(task_id=tid1, instruction=goal_hp).run(), timeout=45.0)
        assert ctx1.status == TaskStatus.COMPLETED
        deliv1 = ctx1.extracted_data["deliverable"]
        assert deliv1["type"] == "entity_cards" and deliv1["entity_type"] == "product"
        assert len(deliv1["items"]) == 3
        assert deliv1.get("comparison_table") is not None
        assert deliv1.get("recommendation") is not None

        # 2) Direct JSON-LD Product + og:image extraction on local fixture
        goal_ld = "Find 1 smartphone under ₹25,000 with camera and battery."
        tid2 = "task_shop_jsonld_001"
        await TaskRepository.create_task(tid2, goal_ld, goal_ld, TaskType.RESEARCH, user_id="local_user")
        ctx2 = await asyncio.wait_for(TaskRunner(task_id=tid2, instruction=goal_ld, target_url=f"http://127.0.0.1:{port}/jsonld-phone").run(), timeout=45.0)
        assert ctx2.status == TaskStatus.COMPLETED
        it2 = ctx2.extracted_data["deliverable"]["items"][0]
        assert "Redmi Note 14 Pro" in it2["name"]
        assert it2["image"] == "https://cdn.example.com/redmi-note-14.jpg"
        assert it2["availability"] == "InStock"
    finally:
        srv.shutdown()
        srv.server_close()


def test_search_rank_penalizes_search_result_urls():
    from backend.research.search_providers import SearchProviderManager
    mgr = SearchProviderManager()
    items = [
        {"url": "https://www.amazon.in/s?k=laptops+under+50000", "title": "Amazon.in: laptops under 50000", "snippet": "Shop laptops under 50000 online at Amazon.in India"},
        {"url": "https://www.croma.com/lenovo-ideapad-slim-3-laptop/p/301234", "title": "Lenovo IdeaPad Slim 3 Laptop i5 16GB", "snippet": "₹46,990 under 50000 in India • Intel Core i5 12th Gen, 16GB RAM, 512GB SSD"},
        {"url": "https://www.flipkart.com/hp-15s-ryzen-5-laptop/p/itm9988", "title": "HP 15s Ryzen 5 Laptop 16GB", "snippet": "₹44,990 under 50000 in India • AMD Ryzen 5 7520U, 16GB RAM, 512GB SSD"},
    ]
    ranked = mgr._rank_discovered_items(items, "laptops under 50000 in India", desired_count=3)
    assert ranked[0]["url"] != "https://www.amazon.in/s?k=laptops+under+50000"
    assert ranked[-1]["url"] == "https://www.amazon.in/s?k=laptops+under+50000"


@pytest.mark.asyncio
async def test_shopping_connection_reset_recovers_without_4x_loop(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, patch
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.execution.universal_navigator import UniversalNavigator
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType, build_structured_result

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "shop_reset.db"))
    await init_db()

    goal = "Mujhe college aur coding ke liye 50000 ke andar 3 achhe laptops dhundh ke do."
    tid = "task_shop_reset_recovery_001"
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    search_res = {
        "urls": ["https://www.amazon.in/s?k=laptops+under+50000"],
        "discovered_urls": ["https://www.amazon.in/s?k=laptops+under+50000"],
        "discovered_items": [
            {"url": "https://www.croma.com/lenovo-ideapad-slim-3/p/301234", "title": "Lenovo IdeaPad Slim 3", "snippet": "₹46,990 • Intel Core i5, 16GB RAM, 512GB SSD"},
            {"url": "https://www.flipkart.com/hp-15s-ryzen-5/p/itm9988", "title": "HP 15s Ryzen 5", "snippet": "₹44,990 • AMD Ryzen 5, 16GB RAM, 512GB SSD"},
            {"url": "https://www.reliancedigital.in/acer-aspire-lite/p/494268123", "title": "Acer Aspire Lite", "snippet": "₹41,990 • Intel Core i5, 16GB RAM, 512GB SSD"},
        ],
    }

    nav_calls = []

    async def fake_navigate(self, url, *args, **kwargs):
        nav_calls.append(url)
        raise RuntimeError(f"Page.goto: net::ERR_CONNECTION_RESET at {url}\nCall log:\n  - navigating to \"{url}\"")

    with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(return_value=search_res)), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_navigate):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=45.0)

    assert ctx.status == TaskStatus.COMPLETED
    assert nav_calls.count("https://www.amazon.in/s?k=laptops+under+50000") == 1
    assert len(ctx.extracted_data["deliverable"]["items"]) == 3

    sr = build_structured_result(
        task_id=tid,
        status=TaskStatus.FAILED,
        title=goal,
        error_message="Page.goto: net::ERR_CONNECTION_RESET at https://www.amazon.in/s?k=laptops\nCall log:\n  - navigating",
        steps=[],
    )
    assert "Page.goto:" not in sr["summary"]
    assert "Call log:" not in sr["summary"]


@pytest.mark.asyncio
async def test_shopping_editorial_lead_converted_to_stage_b_products(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, patch
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.execution.universal_navigator import UniversalNavigator
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "shop_stage_b.db"))
    monkeypatch.setattr(settings, "search_max_calls_per_task", 8)
    await init_db()

    goal = "Find me 3 good wireless headphones under ₹5,000 available in India. Compare them and recommend the best one."
    tid = "task_shop_stage_b_001"
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    editorial_res = {
        "urls": ["https://www.livemint.com/gadgets-and-appliances/finding-good-headphones-under-rs-5-000.html"],
        "discovered_urls": ["https://www.livemint.com/gadgets-and-appliances/finding-good-headphones-under-rs-5-000.html"],
        "discovered_items": [
            {
                "url": "https://www.livemint.com/gadgets-and-appliances/finding-good-headphones-under-rs-5-000.html",
                "title": "Finding good headphones under ₹5,000 is easier when you know what matters",
                "snippet": "### 1. Sony WH-CH520\n### 2. JBL Tune 770NC\n### 3. Anker Soundcore Q20i",
            }
        ],
    }

    async def fake_search(self, nav, query, desired_count=5, prefer_provider=None, task_id=None):
        ql = query.lower()
        if "sony wh-ch520" in ql:
            return {"discovered_urls": [], "discovered_items": [{"url": "https://www.amazon.in/dp/B0SONY", "title": "Sony WH-CH520", "snippet": "₹4,490 • 50 hours battery life, multipoint Bluetooth"}]}
        if "jbl tune 770nc" in ql:
            return {"discovered_urls": [], "discovered_items": [{"url": "https://www.flipkart.com/jbl-tune-770nc/p/itm1", "title": "JBL Tune 770NC", "snippet": "₹4,999 • Adaptive ANC, 70 hours battery life"}]}
        if "anker soundcore q20i" in ql:
            return {"discovered_urls": [], "discovered_items": [{"url": "https://www.croma.com/soundcore-q20i/p/123", "title": "Anker Soundcore Q20i", "snippet": "₹4,299 • Hybrid ANC, 40 hours battery life"}]}
        return editorial_res

    async def fake_nav(self, url, *args, **kwargs):
        raise RuntimeError(f"Page.goto: net::ERR_CONNECTION_RESET at {url}")

    with patch.object(SearchProviderManager, "search_and_discover_sources", new=fake_search), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=45.0)

    assert ctx.status == TaskStatus.COMPLETED
    assert len(ctx.extracted_data["deliverable"]["items"]) == 3
    assert not any("Find and click topic" in s.description for s in (ctx.plan.steps if ctx.plan else []))


def test_shopping_universal_attributes_author_budget_and_evidence_isolation():
    from backend.schemas.task import (
        EvidenceItem,
        TaskStatus,
        build_intent_contract,
        build_structured_result,
        detect_entity_schema,
        validate_entity_record,
    )

    # 1. Article author & budget-as-price rejected for smartphones
    ic_phone = build_intent_contract("Find me 3 good smartphones under ₹25,000 with excellent battery life and camera quality.")
    sc_phone = detect_entity_schema(ic_phone)
    ok_auth, _, _, r_auth = validate_entity_record(
        {
            "name": "Srushti, Author at DigitalVTech",
            "raw_text": "Srushti, Author at DigitalVTech • Best smartphones under ₹25,000 with 5000mAh battery and 50MP camera",
            "link": "https://digitalvtech.com/author/admin/",
        },
        sc_phone,
        ic_phone,
    )
    assert not ok_auth

    # Budget phrase "under ₹25,000" must NOT become a product's selling price
    ok_no_price, _, missing_np, _ = validate_entity_record(
        {
            "name": "Redmi Note 14 Pro",
            "raw_text": "Redmi Note 14 Pro covered in best phones under ₹25,000 with 50MP camera",
            "link": "https://www.mi.com/in/redmi-note-14-pro",
        },
        sc_phone,
        ic_phone,
    )
    assert not ok_no_price and "price" in missing_np

    # 2. Clothing attributes: black + oversized + t-shirt
    ic_tee = build_intent_contract("Find me 3 black oversized T-shirts under ₹1,000 available in India.")
    assert ic_tee["color"] == "black"
    assert ic_tee["fit"] == "oversized"
    assert ic_tee["product_subtype"] == "t-shirt"
    sc_tee = detect_entity_schema(ic_tee)

    ok_pant, _, _, _ = validate_entity_record(
        {"name": "Men Navy Blue Oversized Track Pant", "attribution": "₹799 cotton", "link": "https://www.flipkart.com/p/tp1"},
        sc_tee,
        ic_tee,
    )
    assert not ok_pant

    ok_beige, _, _, _ = validate_entity_record(
        {"name": "Men Beige Regular Fit T-Shirt", "attribution": "₹599 cotton", "link": "https://www.flipkart.com/p/bt1"},
        sc_tee,
        ic_tee,
    )
    assert not ok_beige

    ok_black, norm_black, _, _ = validate_entity_record(
        {"name": "Kelvo Black Oversized T-Shirt", "attribution": "₹699 • 240 GSM Cotton", "link": "https://kelvo.in/products/black-oversized-tee"},
        sc_tee,
        ic_tee,
    )
    assert ok_black and norm_black["price"] == "₹699"

    # 3. Excluded brand & material & unseen category
    ic_excl = build_intent_contract("Find 3 stainless steel water bottles under ₹1,000 without Milton.")
    assert "milton" in ic_excl["excluded_brands"]
    assert ic_excl["material"] == "stainless steel"
    sc_excl = detect_entity_schema(ic_excl)
    ok_milton, _, _, _ = validate_entity_record(
        {"name": "Milton Thermosteel Bottle", "attribution": "₹899 stainless steel", "link": "https://www.amazon.in/dp/B0MILTON"},
        sc_excl,
        ic_excl,
    )
    assert not ok_milton

    ic_desk = build_intent_contract("Find 2 wooden study desks under ₹15,000.")
    assert ic_desk["material"] == "wooden"
    assert ic_desk["max_budget"] == 15000.0
    assert ic_desk["subjects"]

    # 4. Wikipedia / MDN placeholder citations stripped from shopping structured results
    sr = build_structured_result(
        task_id="task_iso_001",
        status=TaskStatus.COMPLETED,
        title="Find 3 black oversized T-shirts",
        evidence=[
            EvidenceItem(id="1", task_id="task_iso_001", step_id="s1", evidence_type="citation", source_url="https://en.wikipedia.org/", source_title="Source from en.wikipedia.org", content="mock", timestamp="2026-12-18T00:00:00Z"),
            EvidenceItem(id="2", task_id="task_iso_001", step_id="s1", evidence_type="citation", source_url="https://developer.mozilla.org/", source_title="Source from developer.mozilla.org", content="mock", timestamp="2026-12-18T00:00:00Z"),
            EvidenceItem(id="3", task_id="task_iso_001", step_id="s2", evidence_type="webpage", source_url="https://kelvo.in/products/black-oversized-tee", source_title="Kelvo Tee", content="₹699", timestamp="2026-12-18T00:00:00Z"),
        ],
        deliverable={"type": "entity_cards", "entity_type": "product", "items": [norm_black]},
    )
    urls = [s["url"] for s in sr["sources"]]
    assert "https://en.wikipedia.org/" not in urls
    assert "https://developer.mozilla.org/" not in urls
    assert "https://kelvo.in/products/black-oversized-tee" in urls


def test_shopping_number_roles_dedup_specs_and_evidence_binding():
    from backend.schemas.task import (
        EvidenceItem,
        TaskStatus,
        build_intent_contract,
        build_structured_result,
        detect_entity_schema,
        validate_entity_record,
    )

    # 1. Number role separation: "25 hazaar ke andar 3 achhe smartphones" -> count=3, max_budget=25000
    ic_hi = build_intent_contract("Mujhe 25 hazaar ke andar 3 achhe smartphones dhundh ke do.")
    assert ic_hi["requested_count"] == 3
    assert ic_hi["max_budget"] == 25000.0

    # 2. Strict category validation: LED Display / Smart Home Display rejected for smartphone request
    ic_sp = build_intent_contract("Find 3 smartphones under ₹25,000 with 5000mAh battery and 50MP camera.")
    sc_sp = detect_entity_schema(ic_sp)
    ok_disp, _, _, _ = validate_entity_record(
        {"name": "Echo Show Smart Home Display LED Display", "raw_text": "₹14,999 Smart Home Display", "link": "https://www.amazon.in/dp/B0ECHO"},
        sc_sp,
        ic_sp,
    )
    assert not ok_disp

    # 3. Product deduplication across publishers
    ok1, n1, _, _ = validate_entity_record(
        {"name": "Lava Shark 2 5G", "raw_text": "₹11,999 • 5000mAh battery • 50MP camera • 6GB RAM", "link": "https://pub1.in/lava-shark-2-5g"},
        sc_sp,
        ic_sp,
    )
    ok2, n2, _, _ = validate_entity_record(
        {"name": "Lava Shark 2 5G (6GB RAM, 128GB) - Price in India", "raw_text": "₹11,999 • 5000mAh battery • 50MP camera", "link": "https://pub2.in/lava-shark"},
        sc_sp,
        ic_sp,
    )
    assert ok1 and ok2 and n1["canonical_key"] == n2["canonical_key"]

    # 5. Mandatory specs must not be satisfied by "Available"
    ok_avail, _, miss_avail, _ = validate_entity_record(
        {"name": "Moto G64 5G", "price": "₹13,999", "specs": "Available", "link": "https://www.flipkart.com/moto-g64/p/1"},
        sc_sp,
        ic_sp,
    )
    assert not ok_avail and "specs" in miss_avail

    # 4. Field-level evidence binding: CELLBELL chair must NOT cite unrelated MRC chair
    sr_chair = build_structured_result(
        task_id="task_chair_bind_001",
        status=TaskStatus.COMPLETED,
        title="Find ergonomic office chairs",
        evidence=[
            EvidenceItem(id="1", task_id="task_chair_bind_001", step_id="s1", evidence_type="webpage", source_url="https://mrc-chairs.example/ergo", source_title="MRC Chair", content="MRC", timestamp="2026-12-18T00:00:00Z"),
            EvidenceItem(id="2", task_id="task_chair_bind_001", step_id="s2", evidence_type="webpage", source_url="https://cellbell.in/products/desire-c104", source_title="CELLBELL Desire C104", content="CELLBELL", timestamp="2026-12-18T00:00:00Z"),
        ],
        deliverable={
            "type": "entity_cards",
            "entity_type": "product",
            "items": [{"name": "CELLBELL Desire C104 Mesh Chair", "price": "₹4,999", "seller": "CELLBELL", "link": "https://cellbell.in/products/desire-c104", "source_url": "https://cellbell.in/products/desire-c104"}],
        },
    )
    src_urls = [s["url"] for s in sr_chair["sources"]]
    assert "https://cellbell.in/products/desire-c104" in src_urls
    assert "https://mrc-chairs.example/ergo" not in src_urls
