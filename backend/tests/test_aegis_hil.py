"""Comprehensive tests for Real Aegis Human-in-the-Loop (HIL) action preparation & authorization."""
from __future__ import annotations

import pytest
from backend.aegis.review_manager import AegisReviewManager, HIL_LIFECYCLE_STATES


def test_aegis_hil_full_lifecycle_and_security_gates(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.aegis.review_manager._REVIEW_STORE_PATH", tmp_path / "hil_reviews.json")

    # 1. Valid preparation -> AWAITING_AUTHORIZED_USER
    rec = AegisReviewManager.prepare_review(
        task_id="task_hil_01",
        user_id="user_a",
        category="shopping",
        original_objective="Find a wireless mechanical keyboard under ₹5,000",
        payload={
            "entity_identity": "Keychron K2 Wireless Mechanical Keyboard",
            "official_url": "https://www.amazon.in/dp/B07QBPDWXS",
            "observed_price": "₹4,799",
            "currency": "INR",
            "dates_and_quantities": "1 unit",
        },
        ttl_seconds=600,
    )
    assert rec["state"] == "AWAITING_AUTHORIZED_USER"
    assert [h["state"] for h in rec["lifecycle_history"]] == [
        "DISCOVERED", "VALIDATED", "PREPARED", "AWAITING_AUTHORIZED_USER"
    ]
    assert "simulated_receipt" not in rec
    assert rec["missing_or_uncertain"]  # discloses unverified taxes/live stock

    # 2. Cross-user ownership enforcement
    with pytest.raises(PermissionError):
        AegisReviewManager.decide(
            review_id=rec["review_id"],
            user_id="user_b",
            decision="handoff",
            action_hash=rec["action_hash"],
        )

    # 3. Hash mismatch / tampering rejected
    with pytest.raises(ValueError, match="action_hash mismatch"):
        AegisReviewManager.decide(
            review_id=rec["review_id"],
            user_id="user_a",
            decision="handoff",
            action_hash="deadbeef",
        )

    # 4. Valid handoff -> HANDED_OFF + OUTCOME_UNVERIFIED (never claims purchase completed)
    done_rec = AegisReviewManager.decide(
        review_id=rec["review_id"],
        user_id="user_a",
        decision="handoff",
        action_hash=rec["action_hash"],
        current_observed_price="₹4,799",
    )
    assert done_rec["state"] == "HANDED_OFF"
    assert done_rec["outcome"] == "OUTCOME_UNVERIFIED"
    assert {h["state"] for h in done_rec["lifecycle_history"]}.issubset(HIL_LIFECYCLE_STATES)

    # 5. Replay after terminal state blocked
    with pytest.raises(ValueError, match="already finalized"):
        AegisReviewManager.decide(
            review_id=rec["review_id"],
            user_id="user_a",
            decision="handoff",
            action_hash=rec["action_hash"],
        )


def test_aegis_hil_cancel_expire_price_change_and_secret_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.aegis.review_manager._REVIEW_STORE_PATH", tmp_path / "hil_reviews2.json")

    # 1. Secret fields (card/OTP/password) must be rejected
    for bad_key in ("card_number", "otp", "password", "cvv"):
        with pytest.raises(ValueError, match="Forbidden sensitive"):
            AegisReviewManager.prepare_review(
                task_id="t_sec",
                user_id="u1",
                category="shopping",
                original_objective="Buy mouse",
                payload={
                    "entity_identity": "Logitech M185",
                    "official_url": "https://www.amazon.in/dp/B008QS7JN4",
                    "observed_price": "₹999",
                    bad_key: "1234",
                },
            )

    # 2. Local/internal destination URLs and invalid/unverified entities rejected
    with pytest.raises(ValueError, match="local/internal"):
        AegisReviewManager.prepare_review(
            task_id="t_loc", user_id="u1", category="shopping", original_objective="Buy mouse",
            payload={"entity_identity": "Logitech M185", "official_url": "http://127.0.0.1:8024/pay", "observed_price": "₹999"},
        )
    with pytest.raises(ValueError, match="invalid or unidentified"):
        AegisReviewManager.prepare_review(
            task_id="t_inv", user_id="u1", category="shopping", original_objective="Buy mouse",
            payload={"entity_identity": "product", "official_url": "https://www.amazon.in/dp/B008QS7JN4", "observed_price": "₹999"},
        )

    # 3. Price change invalidates review
    r_pc = AegisReviewManager.prepare_review(
        task_id="t_pc", user_id="u1", category="flight", original_objective="Flight DEL to BOM",
        payload={"entity_identity": "IndiGo 6E 204", "official_url": "https://www.goindigo.in/f1", "observed_price": "₹5,400"},
    )
    with pytest.raises(ValueError, match="Observed price changed"):
        AegisReviewManager.decide(
            review_id=r_pc["review_id"], user_id="u1", decision="handoff",
            action_hash=r_pc["action_hash"], current_observed_price="₹6,200",
        )
    assert AegisReviewManager.get_for_task("t_pc", "u1")["state"] == "EXPIRED"

    # 4. Cancellation -> CANCELLED
    r_can = AegisReviewManager.prepare_review(
        task_id="t_can", user_id="u1", category="hotel", original_objective="Hotel in Jaipur",
        payload={"entity_identity": "Hotel Ratangarh Palace", "official_url": "https://www.booking.com/hotel/in/ratangarh.html", "observed_price": "₹1,907"},
    )
    can_res = AegisReviewManager.decide(
        review_id=r_can["review_id"], user_id="u1", decision="cancel", action_hash=r_can["action_hash"],
    )
    assert can_res["state"] == "CANCELLED"
    assert can_res["outcome"] == "CANCELLED"

    # 5. Expiration -> EXPIRED
    r_exp = AegisReviewManager.prepare_review(
        task_id="t_exp", user_id="u1", category="shopping", original_objective="Buy SSD",
        payload={"entity_identity": "Samsung 980 SSD", "official_url": "https://www.amazon.in/dp/B08V83JZH4", "observed_price": "₹5,200"},
        ttl_seconds=-1,
    )
    assert AegisReviewManager.get_for_task("t_exp", "u1")["state"] == "EXPIRED"
