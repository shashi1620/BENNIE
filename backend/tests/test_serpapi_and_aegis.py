import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from backend.aegis.demo_approval import AegisDemoManager
from backend.research.serpapi_provider import SerpApiProvider


def test_serpapi_secret_redaction_and_usage_stats():
    with patch.dict("os.environ", {"SERPAPI_API_KEY": "super_secret_test_key_123"}):
        san = SerpApiProvider.sanitize("https://serpapi.com/search.json?engine=google_shopping&api_key=super_secret_test_key_123&q=phone")
        assert "super_secret_test_key_123" not in san
        assert "[REDACTED]" in san
        st = SerpApiProvider.get_usage_stats()
        assert st["configured"] is True
        assert "super_secret_test_key_123" not in json.dumps(st)


@pytest.mark.asyncio
async def test_serpapi_shopping_flights_hotels_normalization_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.research.serpapi_provider._CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr("backend.research.serpapi_provider._USAGE_PATH", tmp_path / "usage.json")
    monkeypatch.setenv("SERPAPI_API_KEY", "test_key_xyz")

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    shop_payload = {
        "search_metadata": {"google_shopping_url": "https://www.google.com/search?tbm=shop&api_key=test_key_xyz"},
        "shopping_results": [
            {
                "title": "Sony WH-CH520 Wireless Headphones",
                "price": "₹4,490",
                "extracted_price": 4490,
                "source": "Amazon.in",
                "thumbnail": "https://example.com/sony.jpg",
                "rating": 4.5,
                "reviews": 1200,
                "extensions": ["Bluetooth 5.2", "50h Battery"],
                "product_link": "https://www.amazon.in/dp/B0BT2",
            }
        ],
    }
    flt_payload = {
        "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights"},
        "best_flights": [
            {
                "flights": [
                    {
                        "airline": "IndiGo",
                        "airline_logo": "https://example.com/6e.png",
                        "flight_number": "6E 204",
                        "travel_class": "Economy",
                        "departure_airport": {"id": "BLR", "time": "2027-01-15 06:15"},
                        "arrival_airport": {"id": "DEL", "time": "2027-01-15 09:00"},
                    }
                ],
                "total_duration": 165,
                "price": 5499,
            }
        ],
    }
    htl_payload = {
        "search_metadata": {"google_hotels_url": "https://www.google.com/travel/hotels"},
        "properties": [
            {
                "name": "Hotel Pearl Palace Heritage",
                "hotel_class": "3-star hotel",
                "overall_rating": 4.6,
                "reviews": 980,
                "rate_per_night": {"lowest": "₹2,100", "extracted_lowest": 2100},
                "total_rate": {"lowest": "₹4,200"},
                "amenities": ["Free Wi-Fi", "Free breakfast", "Air conditioning"],
                "images": [{"thumbnail": "https://example.com/pearl.jpg"}],
                "link": "https://www.booking.com/hotel/in/pearl-palace.html",
                "property_token": "tok_123",
            }
        ],
    }

    with patch("httpx.AsyncClient.get", new=AsyncMock(side_effect=[
        FakeResp(200, shop_payload),
        FakeResp(200, flt_payload),
        FakeResp(200, htl_payload),
    ])):
        s_res = await SerpApiProvider.search_shopping("wireless headphones", gl="in", max_price=5000)
        assert s_res["success"] is True
        assert s_res["items"][0]["name"] == "Sony WH-CH520 Wireless Headphones"
        assert "test_key_xyz" not in s_res["search_url"]

        # Second identical call hits persistent cache (0 network calls)
        s_cached = await SerpApiProvider.search_shopping("wireless headphones", gl="in", max_price=5000)
        assert s_cached["cached"] is True

        f_res = await SerpApiProvider.search_flights("BLR", "DEL", "2027-01-15", currency="INR")
        assert f_res["success"] is True
        assert f_res["items"][0]["flight_number"] == "6E 204"
        assert f_res["items"][0]["duration"] == "2h 45m"
        assert f_res["items"][0]["stops"] == "Non-stop"

        h_res = await SerpApiProvider.search_hotels("Jaipur hotels", "2027-01-15", "2027-01-17", currency="INR")
        assert h_res["success"] is True
        assert h_res["items"][0]["breakfast_status"] == "Included"
        assert h_res["items"][0]["price"] == "₹2,100"

    stats = SerpApiProvider.get_usage_stats()
    assert stats["monthly_used"] == 3
    assert stats["cache_hits"] == 1


def test_aegis_demo_approval_lifecycle_and_security(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.aegis.demo_approval._STORE_PATH", tmp_path / "approvals.json")

    # 1. Approve -> Simulated Receipt
    rec = AegisDemoManager.prepare_demo_approval(
        task_id="task_shop_1",
        user_id="user_a",
        demo_type="shopping",
        prepared_action={"item_name": "Sony WH-CH520", "price": "₹4,490", "quantity": 1, "simulated_total": "₹4,490"},
    )
    assert rec["state"] == "AWAITING_APPROVAL"
    assert rec["is_simulated"] is True

    # Unauthorized user blocked
    with pytest.raises(PermissionError):
        AegisDemoManager.decide(approval_id=rec["approval_id"], user_id="user_b", decision="approve")

    # Modified action hash blocked
    with pytest.raises(ValueError):
        AegisDemoManager.decide(
            approval_id=rec["approval_id"],
            user_id="user_a",
            decision="approve",
            expected_action_hash="tampered_hash",
        )

    done = AegisDemoManager.decide(
        approval_id=rec["approval_id"],
        user_id="user_a",
        decision="approve",
        expected_action_hash=rec["action_hash"],
    )
    assert done["state"] == "COMPLETED"
    assert done["simulated_receipt"]["simulated"] is True
    assert done["simulated_receipt"]["receipt_id"].startswith("SIM-")

    # Duplicate / replay blocked
    with pytest.raises(ValueError):
        AegisDemoManager.decide(approval_id=rec["approval_id"], user_id="user_a", decision="approve")

    # Persistence across refresh
    fetched = AegisDemoManager.get_for_task("task_shop_1", "user_a")
    assert fetched["approval_id"] == rec["approval_id"]
    assert fetched["state"] == "COMPLETED"

    # 2. Reject
    rec_rej = AegisDemoManager.prepare_demo_approval(
        task_id="task_flt_1",
        user_id="user_a",
        demo_type="flight",
        prepared_action={"item_name": "IndiGo 6E 204", "price": "₹5,499", "passengers": 1, "simulated_total": "₹5,499"},
    )
    rej = AegisDemoManager.decide(approval_id=rec_rej["approval_id"], user_id="user_a", decision="reject")
    assert rej["state"] == "REJECTED"
    assert rej["simulated_receipt"] is None

    # 3. Expiration
    rec_exp = AegisDemoManager.prepare_demo_approval(
        task_id="task_trn_1",
        user_id="user_a",
        demo_type="train",
        prepared_action={"item_name": "Fictional Rajdhani Demo", "travel_date": "2027-01-20", "simulated_total": "₹1,850"},
        ttl_seconds=1,
    )
    store = AegisDemoManager._load()
    store[rec_exp["approval_id"]]["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    AegisDemoManager._save(store)
    with pytest.raises(ValueError, match="expired"):
        AegisDemoManager.decide(approval_id=rec_exp["approval_id"], user_id="user_a", decision="approve")
