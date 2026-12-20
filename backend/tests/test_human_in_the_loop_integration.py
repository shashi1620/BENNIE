import pytest
from backend.schemas.task import build_intent_contract
from backend.aegis.review_manager import AegisReviewManager


@pytest.mark.parametrize(
    "prompt,exp_review,exp_approval,exp_mode",
    [
        (
            "Find 3 RGB mechanical keyboards under ₹3000 in India. Recommend the best option and prepare it for human review. Wait for my approval before proceeding to the official product website.",
            True,
            True,
            "approval_required",
        ),
        (
            "Find 2 hotels in Jaipur under ₹2500 per night. Recommend the best option and prepare the details for human review. Do not make any reservation.",
            True,
            False,
            "review_only",
        ),
        (
            "Find a free beginner cybersecurity course from Cisco. Prepare the course details and wait for my approval before opening the official course page.",
            True,
            True,
            "approval_required",
        ),
        (
            "Mujhe ₹3000 ke andar best mechanical keyboard dikhao aur meri permission ka wait karo.",
            True,
            True,
            "approval_required",
        ),
        (
            "Pehle mujhse confirm karo before opening the official website for this laptop.",
            True,
            True,
            "approval_required",
        ),
        (
            "Ask me before proceeding to the booking page for Goa hotels.",
            True,
            True,
            "approval_required",
        ),
        (
            "Find 3 RGB mechanical keyboards under ₹3000 in India.",
            False,
            False,
            None,
        ),
    ],
)
def test_nl_human_review_and_approval_intent_detection(prompt, exp_review, exp_approval, exp_mode):
    c = build_intent_contract(prompt)
    assert c["human_review_requested"] is exp_review
    assert c["approval_required"] is exp_approval
    assert c["review_mode"] == exp_mode
    ledger = c["requirement_ledger"]
    assert ledger["human_review_requested"] is exp_review
    assert ledger["approval_required"] is exp_approval
    assert ledger["review_mode"] == exp_mode


def test_aegis_review_manager_duplicate_hash_expiry_and_price_invalidation(tmp_path, monkeypatch):
    store_file = tmp_path / "hil_reviews.json"
    monkeypatch.setattr("backend.aegis.review_manager._REVIEW_STORE_PATH", store_file)

    # Secret-field rejection
    with pytest.raises(ValueError):
        AegisReviewManager.prepare_review(
            task_id="t1",
            user_id="u1",
            category="shopping",
            original_objective="Buy keyboard",
            payload={
                "entity_identity": "Redragon K552",
                "official_url": "https://www.amazon.in/dp/B016MAK38U",
                "observed_price": "₹2,499",
                "card_number": "4111111111111111",
            },
        )

    # Local URL rejection
    with pytest.raises(ValueError):
        AegisReviewManager.prepare_review(
            task_id="t1",
            user_id="u1",
            category="shopping",
            original_objective="Buy keyboard",
            payload={
                "entity_identity": "Redragon K552",
                "official_url": "http://127.0.0.1:8024/test",
                "observed_price": "₹2,499",
            },
        )

    # Valid preparation + duplicate prevention
    r1 = AegisReviewManager.prepare_review(
        task_id="t1",
        user_id="u1",
        category="shopping",
        original_objective="Buy keyboard",
        payload={
            "entity_identity": "Redragon K552",
            "official_url": "https://www.amazon.in/dp/B016MAK38U",
            "observed_price": "₹2,499",
        },
    )
    assert r1["state"] == "AWAITING_AUTHORIZED_USER"
    r2 = AegisReviewManager.prepare_review(
        task_id="t1",
        user_id="u1",
        category="shopping",
        original_objective="Buy keyboard",
        payload={
            "entity_identity": "Redragon K552",
            "official_url": "https://www.amazon.in/dp/B016MAK38U",
            "observed_price": "₹2,499",
        },
    )
    assert r2["review_id"] == r1["review_id"]

    # Wrong action_hash rejected
    with pytest.raises(ValueError):
        AegisReviewManager.decide(review_id=r1["review_id"], user_id="u1", decision="handoff", action_hash="bad_hash")

    # Price change invalidates & expires
    with pytest.raises(ValueError):
        AegisReviewManager.decide(
            review_id=r1["review_id"],
            user_id="u1",
            decision="handoff",
            action_hash=r1["action_hash"],
            current_observed_price="₹3,199",
        )
    assert AegisReviewManager.get_for_task("t1", "u1")["state"] == "EXPIRED"

    # Expired review cannot be decided again
    with pytest.raises(ValueError):
        AegisReviewManager.decide(
            review_id=r1["review_id"],
            user_id="u1",
            decision="handoff",
            action_hash=r1["action_hash"],
        )

    # Fresh review -> handoff & duplicate decide rejection
    r3 = AegisReviewManager.prepare_review(
        task_id="t2",
        user_id="u1",
        category="course",
        original_objective="Open Cisco course",
        payload={
            "entity_identity": "Introduction to Cybersecurity",
            "official_url": "https://www.netacad.com/courses/introduction-to-cybersecurity",
            "observed_price": "Free",
        },
    )
    done = AegisReviewManager.decide(
        review_id=r3["review_id"],
        user_id="u1",
        decision="handoff",
        action_hash=r3["action_hash"],
    )
    assert done["state"] == "HANDED_OFF"
    assert done["outcome"] == "OUTCOME_UNVERIFIED"
    with pytest.raises(ValueError):
        AegisReviewManager.decide(
            review_id=r3["review_id"],
            user_id="u1",
            decision="handoff",
            action_hash=r3["action_hash"],
        )

    # Cancellation
    r4 = AegisReviewManager.prepare_review(
        task_id="t3",
        user_id="u1",
        category="hotel",
        original_objective="Jaipur hotel",
        payload={
            "entity_identity": "Pearl Palace Heritage",
            "official_url": "https://www.booking.com/hotel/in/pearl-palace.html",
            "observed_price": "₹2,100",
        },
    )
    canc = AegisReviewManager.decide(
        review_id=r4["review_id"],
        user_id="u1",
        decision="cancel",
        action_hash=r4["action_hash"],
    )
    assert canc["state"] == "CANCELLED"
