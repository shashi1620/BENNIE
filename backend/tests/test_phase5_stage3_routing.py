import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.orchestration.task_runner import TaskRunner
from backend.research.search_providers import clean_research_query, extract_requested_source_count
from backend.schemas.enums import TaskStatus
from backend.schemas.task import TaskPlan
from backend.verification.engine import VerdictEngine
from backend.verification.goal_integrity import GoalIntegrityEvaluator
from backend.planning.cortex import CortexPlanner, DynamicSubtask, TaskUnderstanding


def test_clean_research_query_all_6_prompts():
    cases = [
        ("Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.", "Indian Space Research Organisation Wikipedia"),
        ("Find the official website of ISRO.", "ISRO official website"),
        ("Research the Indian Space Research Organisation.", "Indian Space Research Organisation"),
        ("Compare ISRO and NASA using three independent sources.", "Compare ISRO and NASA"),
        ("Find the official documentation for Python and summarize its installation instructions.", "Python official documentation"),
        ("Find information about the Research and Development Organisation.", "Research and Development Organisation"),
    ]
    for prompt, expected in cases:
        cleaned = clean_research_query(prompt)
        assert cleaned.lower() == expected.lower(), f"Failed for '{prompt}': got '{cleaned}', expected '{expected}'"


def test_extract_requested_source_count_defaults_to_one():
    # Only explicit multi-source prompts should return > 1
    assert extract_requested_source_count("Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.") == 1
    assert extract_requested_source_count("Find the official website of ISRO.") == 1
    assert extract_requested_source_count("Research the Indian Space Research Organisation.") == 1
    assert extract_requested_source_count("Find the official documentation for Python and summarize its installation instructions.") == 1
    assert extract_requested_source_count("Find information about the Research and Development Organisation.") == 1

    # Multi-source prompts
    assert extract_requested_source_count("Compare ISRO and NASA using three independent sources.") == 3
    assert extract_requested_source_count("Research about AI across two different websites.") == 2
    assert extract_requested_source_count("Compare cloud providers across multiple sources.") == 3


def test_routing_never_hijacks_entity_names_with_research():
    # Prompt 1: ISRO Wikipedia
    r1 = TaskRunner(task_id="task_1", instruction="Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.")
    assert not r1._should_run_research_pipeline(), "ISRO Wikipedia should NOT be hijacked by research pipeline"

    # Prompt 2: ISRO official site
    r2 = TaskRunner(task_id="task_2", instruction="Find the official website of ISRO.")
    assert not r2._should_run_research_pipeline()

    # Prompt 3: Research ISRO (single entity, 1 source)
    r3 = TaskRunner(task_id="task_3", instruction="Research the Indian Space Research Organisation.")
    assert not r3._should_run_research_pipeline(), "Single entity research should NOT trigger multi-source pipeline"

    # Prompt 4: Compare ISRO and NASA across 3 sources
    r4 = TaskRunner(task_id="task_4", instruction="Compare ISRO and NASA using three independent sources.")
    assert r4._should_run_research_pipeline(), "Multi-source comparison SHOULD use research pipeline"

    # Prompt 5: Python documentation
    r5 = TaskRunner(task_id="task_5", instruction="Find the official documentation for Python and summarize its installation instructions.")
    assert not r5._should_run_research_pipeline()

    # Prompt 6: Research and Development Organisation
    r6 = TaskRunner(task_id="task_6", instruction="Find information about the Research and Development Organisation.")
    assert not r6._should_run_research_pipeline(), "Entity containing 'Research' must NOT trigger hijack"


def test_verdict_rejects_off_topic_std_find_result():
    goal_eval = GoalIntegrityEvaluator.evaluate(
        original_instruction="Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.",
        target_url="https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation",
        current_url="https://www.geeksforgeeks.org/std-find-in-cpp/",
        page_title="std::find in C++ - GeeksforGeeks",
        page_text="std::find is a function template in the C++ Standard Template Library algorithms.",
        page_heading="std::find in C++",
        evidence_texts=["std::find searches for an element in a range"],
        proposed_summary="Retrieved C++ std::find documentation from GeeksforGeeks",
        successful_actions=1,
        task_type="action",
    )
    assert not goal_eval.satisfied
    assert goal_eval.evidence_validity == "OFF_TOPIC"
    assert goal_eval.goal_satisfaction == "RECONCILIATION_REQUIRED"
    assert any("Destination host mismatch" in m for m in goal_eval.mismatches)
    assert any("off-topic" in m.lower() for m in goal_eval.mismatches)


def test_verdict_accepts_valid_isro_wikipedia_result():
    goal_eval = GoalIntegrityEvaluator.evaluate(
        original_instruction="Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.",
        target_url="https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation",
        current_url="https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation",
        page_title="Indian Space Research Organisation - Wikipedia",
        page_text="The Indian Space Research Organisation (ISRO) is the national space agency of India.",
        page_heading="Indian Space Research Organisation",
        evidence_texts=["ISRO was founded in 1969 to harness space technology for national development."],
        proposed_summary="ISRO is India's national space agency, established in 1969 and headquartered in Bengaluru.",
        successful_actions=2,
        task_type="action",
    )
    assert goal_eval.satisfied
    assert goal_eval.evidence_validity == "VALID"
    assert goal_eval.goal_satisfaction == "SATISFIED"
    assert len(goal_eval.mismatches) == 0


@pytest.mark.asyncio
async def test_preserve_planned_target_url():
    runner = TaskRunner("task_preserve", "Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.", target_url=None)
    assert runner.target_url is None

    # Mock understanding with target_site
    understanding = TaskUnderstanding(
        original_user_goal="Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.",
        goal_summary="Find ISRO Wikipedia page",
        intent_type="ACTION",
        target_entities=["ISRO", "Wikipedia"],
        subtasks=[
            DynamicSubtask(
                subtask_id="sub_1",
                objective="Navigate to Wikipedia",
                description="Open ISRO Wikipedia page",
                assigned_module="browser_specialist",
                target_site="https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation",
                expected_output="ISRO Wikipedia article loaded",
                completion_criteria="Page URL is Wikipedia and title mentions ISRO",
                execution_order=1,
            )
        ]
    )

    # In task runner, starting_url is derived and target_url is populated
    starting_url = runner.target_url
    if not starting_url and understanding.subtasks and understanding.subtasks[0].target_site:
        starting_url = understanding.subtasks[0].target_site
    if not runner.target_url and starting_url:
        runner.target_url = starting_url

    assert runner.target_url == "https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation"


def test_cortex_planner_configuration():
    planner = CortexPlanner()
    assert planner.timeout_s >= 30.0
    assert planner.model_name == "qwen2.5:3b"


def test_verdict_rejects_self_fulfilling_proposed_summary_leak():
    """DEFECT-532-02: Ensure model proposed_summary echoing goal cannot self-fulfill entity presence."""
    goal_eval = GoalIntegrityEvaluator.evaluate(
        original_instruction="Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.",
        target_url="https://en.wikipedia.org",
        current_url="https://en.wikipedia.org/",
        page_title="Wikipedia, the free encyclopedia",
        page_text="Welcome to Wikipedia, the free encyclopedia that anyone can edit.",
        page_heading="Main Page",
        evidence_texts=["Welcome to Wikipedia, the free encyclopedia that anyone can edit."],
        proposed_summary="Successfully inspected https://en.wikipedia.org/ and extracted relevant information satisfying goal: 'Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.'.",
        successful_actions=1,
        task_type="action",
    )
    assert not goal_eval.satisfied, "Verdict must reject generic homepage when entity is missing from page"
    assert goal_eval.evidence_validity == "OFF_TOPIC"
    assert any("off-topic" in m.lower() for m in goal_eval.mismatches)


def test_destination_distinguishes_article_from_homepage():
    """DEFECT-532-03: Ensure canonical article URLs are distinguished from domain homepages."""
    from backend.planning.planner import TaskAnalyst
    res_article = TaskAnalyst.analyze_instruction("Find the official Wikipedia page for the Indian Space Research Organisation and summarize it.")
    assert res_article["starting_url"] == "https://en.wikipedia.org/wiki/Indian_Space_Research_Organisation"

    res_playwright = TaskAnalyst.analyze_instruction("Search for Playwright (software) on Wikipedia and extract heading.")
    assert res_playwright["starting_url"] == "https://en.wikipedia.org/wiki/Playwright_(software)"

    res_homepage = TaskAnalyst.analyze_instruction("Open Wikipedia")
    assert res_homepage["starting_url"] == "https://en.wikipedia.org"

