import pytest


def test_education_intent_english_and_hinglish():
    from backend.schemas.task import build_intent_contract, detect_entity_schema

    ic_en = build_intent_contract("Find me 3 completely free machine learning courses for absolute beginners.")
    assert ic_en["requested_count"] == 3
    assert ic_en["free_only"] is True
    assert ic_en["completely_free"] is True
    assert ic_en["difficulty"] == "Absolute Beginner"
    assert "machine learning" in (ic_en.get("course_subject") or "")

    ic_hi = build_intent_contract("Mujhe Python bilkul basic se seekhne ke liye 3 free courses dhundh ke do.")
    assert ic_hi["requested_count"] == 3
    assert ic_hi["free_only"] is True
    assert ic_hi["difficulty"] == "Absolute Beginner"
    assert "python" in (ic_hi.get("course_subject") or "")

    ic_cert = build_intent_contract("Find 3 SQL courses with free certificates.")
    assert ic_cert["requested_count"] == 3
    assert ic_cert["requires_free_certificate"] is True
    assert "sql" in (ic_cert.get("course_subject") or "")
    assert detect_entity_schema(ic_cert)["entity_type"] == "course"


def test_education_validation_gates_all_failure_modes():
    from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record

    ic_ml = build_intent_contract("Find me 3 completely free machine learning courses for absolute beginners.")
    schema_ml = detect_entity_schema(ic_ml)

    # 1. Collection / catalog page rejected
    ok, _, _, r = validate_entity_record(
        {"name": "Machine Learning Courses", "link": "https://www.coursera.org/courses", "raw_text": "Free machine learning courses"},
        schema_ml,
        ic_ml,
    )
    assert not ok and "collection" in r.lower()

    # 2. Blog / roundup article rejected
    ok, _, _, r = validate_entity_record(
        {"name": "10 Best Machine Learning Courses in 2026", "link": "https://example.com/blog/best-ml-courses", "raw_text": "Free machine learning courses"},
        schema_ml,
        ic_ml,
    )
    assert not ok

    # 3. Wrong subject (general CS / web dev instead of ML) rejected
    ok, _, _, r = validate_entity_record(
        {"name": "Introduction to HTML & CSS", "link": "https://www.freecodecamp.org/learn/responsive-web-design/", "raw_text": "100% free beginner course 10 hours"},
        schema_ml,
        ic_ml,
    )
    assert not ok and "subject" in r.lower()

    # 4. Free trial rejected for completely free request
    ok, _, _, r = validate_entity_record(
        {"name": "Supervised Machine Learning", "link": "https://www.coursera.org/learn/machine-learning", "raw_text": "Start free 7-day free trial machine learning beginner 33 hours"},
        schema_ml,
        ic_ml,
    )
    assert not ok and "free" in r.lower()

    # 5. Free to audit (paid certificate) allowed when user only asked for free learning
    ok, norm, _, _ = validate_entity_record(
        {"name": "Machine Learning Crash Course", "link": "https://developers.google.com/machine-learning/crash-course", "raw_text": "Completely free machine learning course for beginners 15 hours"},
        schema_ml,
        ic_ml,
    )
    assert ok and norm["free_status"] == "Free"

    # 6. Paid certificate rejected when free certificate is explicitly required
    ic_sql = build_intent_contract("Find 3 SQL courses with free certificates.")
    schema_sql = detect_entity_schema(ic_sql)
    ok_paid_cert, _, _, r_cert = validate_entity_record(
        {"name": "SQL for Data Science", "link": "https://www.coursera.org/learn/sql-for-data-science", "raw_text": "Free to audit SQL course 14 hours paid certificate"},
        schema_sql,
        ic_sql,
    )
    assert not ok_paid_cert and "certificate" in r_cert.lower()

    ok_free_cert, norm_cert, _, _ = validate_entity_record(
        {"name": "Relational Database & SQL", "link": "https://www.freecodecamp.org/learn/relational-database/", "raw_text": "100% free SQL course with free certificate 20 hours"},
        schema_sql,
        ic_sql,
    )
    assert ok_free_cert and norm_cert["certificate"] == "Free certificate"


@pytest.mark.asyncio
async def test_cortex_metadata_persisted_across_polling(tmp_path, monkeypatch):
    import json
    from datetime import datetime
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.schemas.task import EvidenceItem, TaskType

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "edu_meta.db"))
    await init_db()

    tid = "task_edu_meta_001"
    goal = "Find me 3 completely free machine learning courses for absolute beginners."
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")
    await TaskRepository.add_evidence(EvidenceItem(
        id="ctx_001",
        task_id=tid,
        step_id="cortex_metadata",
        evidence_type="cortex_metadata",
        source_url="https://developers.google.com/machine-learning/crash-course",
        source_title="Cortex Goal Understanding & Plan",
        content=json.dumps({
            "intent_contract": {"objective_type": "research", "requested_count": 3, "free_only": True},
            "entity_schema": {"entity_type": "course", "mandatory_fields": ["name", "platform", "free_status", "link"]},
            "planned_steps": [{"sequence": 1, "summary": "Discover official ML courses", "status": "COMPLETED"}],
            "recovery_events": [{"module": "Phoenix", "recovered_url": "https://developers.google.com/machine-learning/crash-course"}],
        }),
        timestamp=datetime.utcnow().isoformat(),
    ))

    resp = await TaskRepository.get_task(tid)
    sr = resp.structured_result
    assert sr is not None
    assert sr["intent_contract"]["requested_count"] == 3
    assert sr["entity_schema"]["entity_type"] == "course"
    assert len(sr["planned_steps"]) == 1
    assert len(sr["recovery_events"]) == 1
