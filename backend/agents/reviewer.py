import logging
from typing import Any, Dict, List, Optional

from backend.agents.state import AgentState, ReviewResult
from backend.telemetry.tracer import get_tracer
from backend.verification.goal_integrity import GoalIntegrityEvaluator
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.agents.reviewer")


async def reviewer_node(state: AgentState) -> Dict[str, Any]:
    """
    Reviewer Agent Node.
    Independently inspects execution artifacts, subtask outputs, and working memory.
    Utilizes GoalIntegrityEvaluator to detect drift, false positives, and missing constraints.
    Returns structured ReviewResult with actionable correction instructions if rejected.
    """
    tracer = get_tracer("bennie")
    with tracer.start_as_current_span("verdict_review") as span:
        span.set_attribute("bennie.component", "verdict")
        span.set_attribute("bennie.task_id", state.get("task_id", ""))

        instruction = state.get("instruction", "")
        subtasks = state.get("subtasks", {})
        working_memory = state.get("working_memory", {})
        latest_subtask_ids = state.get("current_executing_ids", [])
        retry_counts = dict(state.get("retry_counts", {}))
        max_retries = state.get("max_retries", 2)

        # If cancelled, do not review
        if state.get("is_cancelled", False):
            span.set_status(StatusCode.ERROR, description="Execution cancelled")
            return {
                "latest_review": ReviewResult(
                    approved=False,
                    critique="Execution was cancelled by user.",
                    quality_score=0.0,
                    confidence=1.0,
                ).model_dump(),
                "status": "CANCELLED",
            }

        # Gather evidence from working memory and completed subtasks
        evidence_texts: List[str] = []
        visited_urls: List[str] = []
        current_url = ""
        page_title = ""
        extracted_text = ""

        for sid, out in working_memory.items():
            if isinstance(out, dict):
                if out.get("url"):
                    visited_urls.append(out["url"])
                    current_url = out["url"]
                if out.get("current_url"):
                    visited_urls.append(out["current_url"])
                    current_url = out["current_url"]
                if out.get("page_title"):
                    page_title = out["page_title"]
                if out.get("extracted_text"):
                    evidence_texts.append(out["extracted_text"][:500])
                    extracted_text = out["extracted_text"]
                if out.get("report_markdown"):
                    evidence_texts.append(out["report_markdown"][:500])
                if out.get("sources"):
                    for s in out.get("sources", []):
                        if s.get("url"):
                            visited_urls.append(s["url"])

        # Check for execution errors across currently executed subtasks
        failed_steps = [
            sid for sid in latest_subtask_ids
            if subtasks.get(sid, {}).get("status") in ("FAILED", "REJECTED")
        ]

        if failed_steps:
            # Build corrective instructions for failed steps
            first_failed_id = failed_steps[0]
            failed_subtask = subtasks.get(first_failed_id, {})
            err = failed_subtask.get("error", "Unknown execution error")
            retries = retry_counts.get(first_failed_id, 0)

            span.set_attribute("verdict.approved", False)
            span.set_attribute("phoenix.recovery_triggered", True)
            review = ReviewResult(
                approved=False,
                subtask_id=first_failed_id,
                quality_score=0.0,
                confidence=0.9,
                critique=f"Subtask '{first_failed_id}' ({failed_subtask.get('description')}) failed: {err}",
                correction_instructions=(
                    f"Retry or revise subtask '{first_failed_id}'. Verify input parameters, "
                    f"fallback to alternative selector or search query. Previous error: {err}"
                ),
                recovery_hint=f"Check target URL accessibility or query phrasing.",
            )

            return {
                "latest_review": review.model_dump(),
                "correction_instructions": review.correction_instructions,
                "step_count": state.get("step_count", 0) + 1,
            }

        # Run Goal Integrity Evaluator
        eval_res = GoalIntegrityEvaluator.evaluate(
            original_instruction=instruction,
            target_url=current_url,
            current_url=current_url,
            page_title=page_title,
            page_text=extracted_text,
            visited_urls=visited_urls,
            evidence_texts=evidence_texts,
            task_type="action",
        )

        if not eval_res.satisfied and eval_res.mismatches:
            # Rejected due to goal integrity mismatch
            last_id = latest_subtask_ids[-1] if latest_subtask_ids else None
            critique = f"Goal integrity evaluation failed: {', '.join(eval_res.mismatches)}"
            span.set_attribute("verdict.approved", False)
            span.set_attribute("phoenix.recovery_triggered", True)
            review = ReviewResult(
                approved=False,
                subtask_id=last_id,
                quality_score=0.4,
                confidence=0.85,
                critique=critique,
                correction_instructions=(
                    f"Goal requirements not fully satisfied. Missing requirements: {eval_res.missing_requirements}. "
                    f"Mismatches: {eval_res.mismatches}. Recovery hint: {eval_res.recovery_hint}"
                ),
                drift_detected=True,
                recovery_hint=eval_res.recovery_hint,
            )
            return {
                "latest_review": review.model_dump(),
                "correction_instructions": review.correction_instructions,
                "step_count": state.get("step_count", 0) + 1,
            }

        # Everything verified and approved
        span.set_attribute("verdict.approved", True)
        span.set_status(StatusCode.OK)
        review = ReviewResult(
            approved=True,
            quality_score=0.95,
            confidence=0.95,
            critique="All completed subtasks satisfied criteria and goal integrity.",
            correction_instructions=None,
        )

        return {
            "latest_review": review.model_dump(),
            "correction_instructions": None,
            "step_count": state.get("step_count", 0) + 1,
        }
