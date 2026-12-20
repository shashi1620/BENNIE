"""
Verdict Module — Consolidated Verification Logic for Bennie 2.0.

Provides a unified Verdict class that consolidates all verification concerns:
- Action success verification (did the action execute?)
- Evidence validity (is the captured evidence valid/relevant?)
- Goal satisfaction (does the result satisfy the original objective?)
- Recovery hint generation for replanning

Eliminates synthetic success summaries by requiring evidence-backed goal satisfaction.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from backend.schemas.enums import VerificationStatus
from backend.verification.goal_integrity import GoalIntegrityEvaluator, GoalEvaluation


@dataclass
class Verdict:
    """
    Final consolidated verdict for a task or step.

    Separates three axes of verification:
    1. action_success: Did the action execute successfully?
    2. evidence_validity: Is the evidence VALID, INSUFFICIENT, or OFF_TOPIC?
    3. goal_satisfaction: SATISFIED, PARTIAL, MISMATCHED, UNSATISFIED, INCONCLUSIVE, RECONCILIATION_REQUIRED

    Only returns satisfied=True when ALL THREE axes pass.
    """
    satisfied: bool
    status: str  # TaskStatus value: COMPLETED, PARTIALLY_COMPLETED, FAILED, INCONCLUSIVE, NEEDS_USER_INPUT, RECONCILIATION_REQUIRED
    action_success: bool
    evidence_validity: str  # VALID | INSUFFICIENT | OFF_TOPIC
    goal_satisfaction: str  # SATISFIED | PARTIAL | MISMATCHED | UNSATISFIED | INCONCLUSIVE | RECONCILIATION_REQUIRED
    mismatches: List[str]
    missing_requirements: List[str]
    matched_signals: List[str]
    recovery_hint: Optional[str]
    details: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        """Serialize verdict for WebSocket emission and persistence."""
        return {
            "satisfied": self.satisfied,
            "status": self.status,
            "action_success": self.action_success,
            "evidence_validity": self.evidence_validity,
            "goal_satisfaction": self.goal_satisfaction,
            "mismatches": self.mismatches,
            "missing_requirements": self.missing_requirements,
            "matched_signals": self.matched_signals,
            "recovery_hint": self.recovery_hint,
            "details": self.details,
        }

    @staticmethod
    def evaluate(
        original_instruction: str,
        target_url: str,
        current_url: str,
        page_title: str,
        page_text: str,
        page_heading: str,
        visited_urls: List[str],
        history: List[Dict[str, Any]],
        evidence_texts: List[str],
        proposed_summary: str,
        successful_actions: int,
        execution_journal_status: Optional[str] = None,
        task_type: str = "action",
    ) -> 'Verdict':
        """
        Evaluate and produce a final Verdict from browser execution results.

        This is the SINGLE authoritative evaluation method that replaces
        direct GoalEvaluation usage for task completion decisions.

        Args:
            original_instruction: The user's immutable original goal
            target_url: The intended target URL from planning
            current_url: The actual current browser URL
            page_title: Current page title
            page_text: Full page text content
            page_heading: Primary page heading (h1)
            visited_urls: All URLs visited during execution
            history: Action history with success/failure
            evidence_texts: Captured evidence snippets
            proposed_summary: Model's proposed completion summary
            successful_actions: Count of verified successful actions
            execution_journal_status: Optional ExecutionJournal state for reconciliation mapping
            task_type: Type of task ("action", "research", "navigation", etc.)

        Returns:
            Verdict with all three axes evaluated and final status determined
        """
        # 1. Run GoalIntegrity evaluation (3-axis separation)
        goal_eval: GoalEvaluation = GoalIntegrityEvaluator.evaluate(
            original_instruction=original_instruction,
            target_url=target_url,
            current_url=current_url,
            page_title=page_title,
            page_text=page_text,
            page_heading=page_heading,
            visited_urls=visited_urls,
            history=history,
            evidence_texts=evidence_texts,
            proposed_summary=proposed_summary,
            successful_actions=successful_actions,
            task_type=task_type,
        )

        # 2. Determine final verdict status from goal evaluation + journal status
        status, satisfied = Verdict._determine_status(goal_eval, execution_journal_status)

        # 3. Build recovery hint (always include when not satisfied)
        recovery_hint = goal_eval.recovery_hint
        if not satisfied and not recovery_hint:
            recovery_hint = Verdict._generate_recovery_hint(goal_eval, current_url)

        # 4. Construct detailed verdict
        details = {
            "original_instruction": original_instruction,
            "target_url": target_url,
            "current_url": current_url,
            "page_title": page_title,
            "page_heading": page_heading,
            "visited_urls": visited_urls,
            "evidence_count": len(evidence_texts),
            "successful_actions": successful_actions,
            "goal_evaluation": goal_eval.model_dump(),
            "target_host_matched": goal_eval.target_host_matched,
            "category_matched": goal_eval.category_matched,
            "attributes_matched": goal_eval.attributes_matched,
            "steps_matched": goal_eval.steps_matched,
            "objective_preserved": goal_eval.objective_preserved,
            "execution_journal_status": execution_journal_status,
        }

        return Verdict(
            satisfied=satisfied,
            status=status,
            action_success=goal_eval.action_success,
            evidence_validity=goal_eval.evidence_validity,
            goal_satisfaction=goal_eval.goal_satisfaction,
            mismatches=goal_eval.mismatches,
            missing_requirements=goal_eval.missing_requirements,
            matched_signals=goal_eval.matched_signals,
            recovery_hint=recovery_hint,
            details=details,
        )

    @staticmethod
    def _determine_status(goal_eval: GoalEvaluation, execution_journal_status: Optional[str]) -> tuple[str, bool]:
        """
        Map goal evaluation + journal status to final TaskStatus.

        Priority order:
        1. ExecutionJournal RECONCILIATION_REQUIRED -> RECONCILIATION_REQUIRED
        2. Goal MISMATCHED -> RECONCILIATION_REQUIRED (needs human replan)
        3. Goal UNSATISFIED with no evidence -> FAILED
        4. Goal PARTIAL with evidence -> PARTIALLY_COMPLETED
        4. Goal INCONCLUSIVE (insufficient evidence) -> INCONCLUSIVE
        5. Goal SATISFIED -> COMPLETED
        6. Goal needs user input (credential, 2FA) -> NEEDS_USER_INPUT
        """
        # Check journal status first (highest priority for reconciliation)
        if execution_journal_status == "RECONCILIATION_REQUIRED":
            return "RECONCILIATION_REQUIRED", False

        # Check for explicit goal mismatches requiring human intervention
        if goal_eval.goal_satisfaction in ("MISMATCHED", "RECONCILIATION_REQUIRED"):
            # Category/host mismatch - needs replanning with hint
            return "RECONCILIATION_REQUIRED", False

        # Check for UNSATISFIED with no action success or evidence
        if goal_eval.goal_satisfaction == "UNSATISFIED":
            if not goal_eval.action_success and not goal_eval.matched_signals:
                return "FAILED", False
            return "PARTIALLY_COMPLETED", False

        # Check for PARTIAL satisfaction
        if goal_eval.goal_satisfaction == "PARTIAL":
            if goal_eval.action_success and (goal_eval.matched_signals or goal_eval.evidence_validity == "VALID"):
                return "PARTIALLY_COMPLETED", False
            return "INCONCLUSIVE", False

        # Check for INCONCLUSIVE (insufficient evidence to determine)
        if goal_eval.goal_satisfaction == "INCONCLUSIVE" or goal_eval.evidence_validity == "INSUFFICIENT":
            return "INCONCLUSIVE", False

        # Check for NEEDS_USER_INPUT (e.g., credential entry, 2FA)
        # This is inferred from mismatches about authentication
        if any("credential" in m.lower() or "login" in m.lower() or "2fa" in m.lower() or "authentication" in m.lower()
               for m in goal_eval.mismatches + goal_eval.missing_requirements):
            return "NEEDS_USER_INPUT", False

        # SATISFIED
        if goal_eval.goal_satisfaction == "SATISFIED":
            return "COMPLETED", True

        # Default fallback
        return "INCONCLUSIVE", False

    @staticmethod
    def _generate_recovery_hint(goal_eval: GoalEvaluation, current_url: str) -> str:
        """Generate a recovery hint when GoalIntegrity didn't provide one."""
        issues = goal_eval.mismatches + goal_eval.missing_requirements
        if not issues:
            return f"Unable to verify goal satisfaction at {current_url}. Review captured evidence and replan."

        base = f"GOAL INTEGRITY CHECK FAILED ({goal_eval.goal_satisfaction}): " + " ".join(issues)
        return base + f" Preserve original objective. Replan from {current_url} to satisfy all requirements."

    @staticmethod
    def from_goal_evaluation(goal_eval: GoalEvaluation, execution_journal_status: Optional[str] = None) -> 'Verdict':
        """Create Verdict from existing GoalEvaluation (for step-level verification)."""
        status, satisfied = Verdict._determine_status(goal_eval, execution_journal_status)
        recovery_hint = goal_eval.recovery_hint
        if not satisfied and not recovery_hint:
            recovery_hint = f"Goal evaluation: {goal_eval.goal_satisfaction}. " + " ".join(goal_eval.mismatches + goal_eval.missing_requirements)

        return Verdict(
            satisfied=satisfied,
            status=status,
            action_success=goal_eval.action_success,
            evidence_validity=goal_eval.evidence_validity,
            goal_satisfaction=goal_eval.goal_satisfaction,
            mismatches=goal_eval.mismatches,
            missing_requirements=goal_eval.missing_requirements,
            matched_signals=goal_eval.matched_signals,
            recovery_hint=recovery_hint,
            details={"goal_evaluation": goal_eval.model_dump(), "execution_journal_status": execution_journal_status},
        )


def map_execution_journal_to_task_status(journal_status: str) -> str:
    """
    Map ExecutionJournal ExecutionState to TaskStatus.

    This is the canonical mapping used by TaskRepository, Celery workers, and TaskRunner.
    """
    mapping = {
        "SUCCESS": "COMPLETED",
        "FAILED_CONFIRMED": "FAILED",
        "RECONCILED": "COMPLETED",
        "RECONCILIATION_REQUIRED": "RECONCILIATION_REQUIRED",
        "UNKNOWN_EXTERNAL_STATE": "INCONCLUSIVE",
        "CANCELLED": "CANCELLED",
        "IN_PROGRESS": "EXECUTING",
        "PREPARED": "PLANNING",
    }
    return mapping.get(journal_status, "INCONCLUSIVE")
