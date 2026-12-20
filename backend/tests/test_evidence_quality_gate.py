from backend.schemas.task import build_intent_contract, build_structured_result, validate_evidence_text
from backend.schemas.enums import TaskStatus


def test_evidence_quality_gate_rejects_noise_and_irrelevant_text():
    ok_js, _ = validate_evidence_text(
        "Notice: This page displays a fallback because interactive scripts did not run.",
        subject="python",
        dimension="performance",
    )
    assert not ok_js

    ok_cookie, _ = validate_evidence_text(
        "We use cookies to improve your experience. Accept all cookies to continue.",
        subject="python",
    )
    assert not ok_cookie

    ok_disambig, _ = validate_evidence_text(
        "Python may refer to: Pythonidae, a family of nonvenomous snakes.",
        subject="python",
        dimension="syntax",
    )
    assert not ok_disambig

    ok_wrong_subj, _ = validate_evidence_text(
        "Java bytecode performance depends on JVM optimizations.",
        subject="python",
        dimension="performance",
    )
    assert not ok_wrong_subj

    ok_valid, reason = validate_evidence_text(
        "Python performance in CPU-bound loops is slower than compiled languages due to dynamic typing.",
        subject="python",
        dimension="performance",
    )
    assert ok_valid and reason == "ok"


def test_build_structured_result_preserves_deliverable_sources_and_dtype():
    sr = build_structured_result(
        task_id="t_prov_1",
        status=TaskStatus.COMPLETED,
        title="React Docs",
        summary="React summary",
        deliverable={
            "type": "text",
            "format": "text",
            "paragraphs": ["React lets you build user interfaces out of components."],
            "sources": ["https://react.dev/"],
        },
    )
    assert sr["dtype"] == "text"
    assert len(sr["sources"]) == 1
    assert sr["sources"][0]["url"] == "https://react.dev/"


def test_intent_contract_handles_unfamiliar_prompts():
    c1 = build_intent_contract("Compare PostgreSQL and SQLite based on concurrency, deployment and use cases.")
    assert c1["objective_type"] == "comparison"
    assert c1["subjects"] == ["postgresql", "sqlite"]
    assert "concurrency" in c1["required_topics"]

    c2 = build_intent_contract("Find the latest stable Node.js LTS release and summarize its release changes.")
    assert c2["intent_subtype"] == "latest_version"
    assert "node.js" in c2["subjects"][0]
