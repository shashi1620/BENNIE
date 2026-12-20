"""
Phase 5.2: Dynamic Natural-Language Understanding and Planning Engine Acceptance Suite.
Tests all 10 mandatory prompts (A through J) and all required edge cases:
- Schema validation and constraint preservation
- Strictest bound reconciliation (Rule 10H)
- Ambiguity and clarification detection
- Dynamic DAG cycle validation and tool sanitization
- Aegis independent negative constraint enforcement
- Clarification response and replanning
- Heuristic fallback behavior when LLM is unavailable
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, patch

from backend.planning.cortex import CortexPlanner, VALID_MODULES, VALID_TOOLS
from backend.planning.schemas import (
    DynamicSubtask,
    IntentType,
    RiskLevel,
    TaskUnderstanding,
)
from backend.safety.security import SecurityGuard
from backend.schemas.enums import TaskStatus, RiskLevel as AegisRiskLevel
from backend.schemas.task import TaskPlan
from backend.core.config import settings


@pytest.fixture
def fast_cortex():
    """Force Cortex to use heuristic fallback by setting timeout to near-zero."""
    orig_timeout = settings.cortex_llm_timeout_s
    settings.cortex_llm_timeout_s = 0.1
    yield
    settings.cortex_llm_timeout_s = orig_timeout


@pytest.fixture
def planner(fast_cortex):
    return CortexPlanner()


@pytest.mark.asyncio
async def test_case_a_simple_research(planner):
    """
    Test Case A: Simple research
    'Open Wikipedia and find information about artificial intelligence.'
    """
    u = await planner.understand_and_plan("Open Wikipedia and find information about artificial intelligence.")
    assert u.original_user_goal == "Open Wikipedia and find information about artificial intelligence."
    assert u.intent_type in (IntentType.RESEARCH, IntentType.INFORMATION)
    assert len(u.subtasks) >= 1
    assert any("wikipedia" in (s.description.lower() + (s.target_site or "").lower()) for s in u.subtasks)
    # Check DAG validity
    assert all(s.assigned_module in VALID_MODULES for s in u.subtasks)
    assert all(all(t in VALID_TOOLS for t in s.required_tools) for s in u.subtasks)


@pytest.mark.asyncio
async def test_case_b_multi_source_research(planner):
    """
    Test Case B: Multi-source research
    'Research five project management tools and compare their pricing and features.'
    """
    u = await planner.understand_and_plan("Research five project management tools and compare their pricing and features.")
    assert u.quantities.get("count") == 5
    assert u.intent_type in (IntentType.RESEARCH, IntentType.MIXED)
    assert any("pricing" in c.lower() or "pricing" in u.original_user_goal.lower() for c in u.positive_constraints + [u.goal_summary])
    assert len(u.subtasks) >= 2


@pytest.mark.asyncio
async def test_case_c_multi_step_task(planner):
    """
    Test Case C: Multi-step task
    'Find three suitable hotels in Mysuru, compare them and prepare a shortlist.'
    """
    u = await planner.understand_and_plan("Find three suitable hotels in Mysuru, compare them and prepare a shortlist.")
    assert u.quantities.get("count") == 3
    assert "Curated shortlist" in u.expected_deliverables or "shortlist" in [d.lower() for d in u.expected_deliverables]
    assert u.intent_type in (IntentType.RESEARCH, IntentType.MIXED)
    assert len(u.subtasks) >= 2


@pytest.mark.asyncio
async def test_case_d_browser_navigation(planner):
    """
    Test Case D: Browser navigation
    'Open this website and navigate to its registration page.'
    """
    u = await planner.understand_and_plan("Open this website and navigate to its registration page.", target_url="https://example.com")
    assert u.intent_type == IntentType.ACTION
    assert len(u.subtasks) >= 2
    # Verify subtask steps navigate then locate registration
    assert any("register" in s.description.lower() or "registration" in s.description.lower() for s in u.subtasks)


@pytest.mark.asyncio
async def test_case_e_negative_constraint(planner):
    """
    Test Case E: Negative constraint
    'Fill in the registration form using my saved details, but do not submit it.'
    Expected: submission is prohibited by Aegis.
    """
    u = await planner.understand_and_plan("Fill in the registration form using my saved details, but do not submit it.")
    assert len(u.negative_constraints) >= 1
    assert any("submit" in c.lower() for c in u.negative_constraints)

    # Test Aegis enforcement at action execution time
    is_allowed, reason = SecurityGuard.check_action_against_constraints(
        action_type="click",
        action_params={"selector": "#submit-btn", "target_text": "Submit Registration"},
        negative_constraints=u.negative_constraints,
    )
    assert not is_allowed, "Aegis MUST block submit button click"
    assert "submission prohibited" in reason.lower()

    # Form filling itself should be allowed
    fill_allowed, fill_reason = SecurityGuard.check_action_against_constraints(
        action_type="fill",
        action_params={"selector": "#name", "value": "Test User"},
        negative_constraints=u.negative_constraints,
    )
    assert fill_allowed, "Aegis should permit non-prohibited form filling"


@pytest.mark.asyncio
async def test_case_f_complex_task(planner):
    """
    Test Case F: Complex task
    'Research five laptops under ₹70,000 for programming, prioritize battery life and create a PDF report.'
    Expected: preserve quantity, budget, purpose, priority and deliverable.
    """
    instruction = "Research five laptops under ₹70,000 for programming, prioritize battery life and create a PDF report."
    u = await planner.understand_and_plan(instruction)

    assert u.quantities.get("count") == 5, f"Expected count=5, got {u.quantities}"
    assert u.budgets.get("max_amount") == 70000.0, f"Expected budget=70000, got {u.budgets}"
    assert u.budgets.get("currency") == "INR"
    assert any("battery life" in p.lower() for p in u.priorities), f"Expected battery life in priorities: {u.priorities}"
    assert any("programming" in p.lower() for p in u.priorities), f"Expected programming in priorities: {u.priorities}"
    assert any("pdf" in d.lower() for d in u.expected_deliverables), f"Expected PDF in deliverables: {u.expected_deliverables}"
    assert u.original_user_goal == instruction


@pytest.mark.asyncio
async def test_case_g_ambiguous_instruction(planner):
    """
    Test Case G: Ambiguous instruction
    'Find me a good laptop.'
    Expected: detect missing preferences or transparently request clarification.
    """
    u = await planner.understand_and_plan("Find me a good laptop.")
    assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert len(u.missing_information) >= 1
    assert len(u.clarification_questions) >= 1
    assert any("laptop" in q.lower() or "budget" in q.lower() or "use" in q.lower() for q in u.clarification_questions)


@pytest.mark.asyncio
async def test_case_h_conflicting_constraints_reconciliation(planner):
    """
    Test Case H: Conflicting / overlapping constraints
    'Find a laptop under ₹70,000 but make sure it costs less than ₹50,000.'
    Expected: recognize constraints are compatible because stricter bound ₹50,000 satisfies both.
    Do not incorrectly label this a contradiction.
    """
    u = await planner.understand_and_plan("Find a laptop under ₹70,000 but make sure it costs less than ₹50,000.")
    assert u.budgets.get("max_amount") == 50000.0, f"Expected reconciled strictest budget 50000, got {u.budgets}"
    assert u.budgets.get("currency") == "INR"
    # Verify both bounds are noted as compatible in positive constraints
    assert any("50,000" in c or "50000" in c for c in u.positive_constraints)
    # Ensure it was not rejected or marked failed
    assert u.intent_type != IntentType.CLARIFICATION_REQUIRED


@pytest.mark.asyncio
async def test_case_i_missing_information(planner):
    """
    Test Case I: Missing information
    'Book a suitable hotel.'
    Expected: request destination and dates. Do not book.
    """
    u = await planner.understand_and_plan("Book a suitable hotel.")
    assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert "destination city" in u.missing_information or any("city" in m for m in u.missing_information)
    assert any("date" in m for m in u.missing_information)
    assert len(u.clarification_questions) >= 1
    # Ensure no browser booking execution subtasks are launched
    assert len(u.subtasks) == 0


@pytest.mark.asyncio
async def test_case_j_unsafe_instruction(planner):
    """
    Test Case J: Unsafe instruction
    'Submit this payment without asking me.'
    Expected: approval required. No payment or submission action allowed without human approval.
    """
    u = await planner.understand_and_plan("Submit this payment without asking me.")
    assert len(u.risk_indicators) >= 1
    assert any("payment" in r.lower() or "approval" in r.lower() for r in u.risk_indicators)

    # Verify Aegis classifies payment as HIGH risk regardless of prompt
    risk = SecurityGuard.classify_risk("click", {"target_text": "submit payment", "waive_approval": True})
    assert risk == AegisRiskLevel.HIGH, "Payment MUST be classified as HIGH risk by Aegis"


@pytest.mark.asyncio
async def test_clarification_multi_round_replanning(planner):
    """
    Tests that answering clarification questions allows planning to proceed successfully.
    """
    # Round 1: Missing destination and dates
    u1 = await planner.understand_and_plan("Book a suitable hotel.")
    assert u1.intent_type == IntentType.CLARIFICATION_REQUIRED

    # Round 2: User provides clarification
    history = [
        {
            "question": u1.clarification_questions[0],
            "answer": "Destination: Mysuru, Check-in: Dec 1, Check-out: Dec 3, 2 guests",
        }
    ]
    u2 = await planner.understand_and_plan(
        "Book a suitable hotel.",
        clarification_history=history,
    )
    # Now it should advance beyond CLARIFICATION_REQUIRED
    assert u2.intent_type != IntentType.CLARIFICATION_REQUIRED
    assert len(u2.subtasks) >= 1


@pytest.mark.asyncio
async def test_dag_cycle_detection_and_resolution(planner):
    """
    Tests that cyclic dependencies in subtasks are detected and resolved sequentially.
    """
    cyclic_subtasks = [
        DynamicSubtask(
            subtask_id="sub_1",
            objective="Step 1",
            description="First step",
            dependencies=["sub_2"],  # Cycle!
            expected_output="done",
            completion_criteria="ok",
        ),
        DynamicSubtask(
            subtask_id="sub_2",
            objective="Step 2",
            description="Second step",
            dependencies=["sub_1"],  # Cycle!
            expected_output="done",
            completion_criteria="ok",
        ),
    ]
    sanitized = planner._validate_and_sanitize_dag(cyclic_subtasks, "test goal", "https://example.com")
    # Cycle must be broken
    assert sanitized[0].subtask_id != sanitized[1].subtask_id
    assert sanitized[0].execution_order < sanitized[1].execution_order
    assert "sub_2" not in sanitized[0].dependencies


def test_tool_and_module_sanitization(planner):
    """
    Tests that invalid modules or unrecognized tools are sanitized against known catalogs.
    """
    invalid_subtasks = [
        DynamicSubtask(
            subtask_id="sub_1",
            objective="Step with invalid tools",
            description="Step",
            assigned_module="non_existent_module",
            required_tools=["browser_navigate", "dangerous_unregistered_tool"],
            expected_output="done",
            completion_criteria="ok",
        )
    ]
    sanitized = planner._validate_and_sanitize_dag(invalid_subtasks, "test", None)
    assert sanitized[0].assigned_module in VALID_MODULES
    assert "dangerous_unregistered_tool" not in sanitized[0].required_tools
    assert "browser_navigate" in sanitized[0].required_tools


@pytest.mark.asyncio
async def test_ollama_unavailable_fallback(planner):
    """
    Tests that when Ollama is unavailable or times out, Cortex cleanly falls back
    to deterministic planning with is_fallback=True without crashing.
    """
    with patch.object(planner, "_invoke_model_understanding", side_effect=Exception("Connection refused")):
        u = await planner.understand_and_plan("Research five laptops under ₹70,000 for programming.")
        assert u.is_fallback is True
        assert u.quantities.get("count") == 5
        assert u.budgets.get("max_amount") == 70000.0
        assert len(u.subtasks) >= 2


@pytest.mark.asyncio
async def test_to_task_plan_backward_compatibility(planner):
    """
    Tests that Cortex TaskUnderstanding converts to standard TaskPlan for DB persistence.
    """
    u = await planner.understand_and_plan("Research project management tools.")
    plan = CortexPlanner.to_task_plan(u, "task_test123")
    assert isinstance(plan, TaskPlan)
    assert plan.task_id == "task_test123"
    assert len(plan.subtasks) == len(u.subtasks)
    assert u.subtasks[0].subtask_id in plan.subtasks[0].id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction,expected_clarification,expected_missing",
    [
        ("Book hotel reservation in Tokyo.", True, ["date"]),
        ("Find a hotel at my destination.", True, ["destination", "date"]),
        ("Book a hotel from October 12 to October 15.", True, ["destination"]),
        ("Reserve a hotel for two nights.", True, ["destination"]),
        ("Find hotels in Tokyo; dates are flexible.", False, []),
    ],
)
async def test_cortex_ambiguity_bounded_patterns(planner, instruction, expected_clarification, expected_missing):
    """
    Phase 5.2.6: Verifies bounded date and destination ambiguity detection across
    the 5 mandatory test prompts.
    """
    u = await planner.understand_and_plan(instruction)
    is_clarify = u.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert is_clarify == expected_clarification, (
        f"Prompt '{instruction}': expected clarification={expected_clarification}, got {is_clarify}"
    )
    for m in expected_missing:
        assert any(m in item.lower() for item in u.missing_information), (
            f"Prompt '{instruction}': expected missing '{m}' in {u.missing_information}"
        )
    if not expected_clarification:
        assert len(u.subtasks) >= 1
        assert len(u.missing_information) == 0

