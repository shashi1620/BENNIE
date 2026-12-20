"""
Verdict Verification Engine - Bennie 2.0

Evaluates claims and execution results against goals:
- Goal integrity evaluation
- Claim verification with evidence
- Confidence scoring
- Contradiction detection
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set
from datetime import datetime
from enum import Enum
import logging
import re

logger = logging.getLogger(__name__)


class VerificationLevel(str, Enum):
    """Verification thoroughness level."""
    BASIC = "basic"           # Quick check
    STANDARD = "standard"     # Normal verification
    THOROUGH = "thorough"     # Deep verification with multiple sources
    EXHAUSTIVE = "exhaustive" # Maximum verification effort


class VerificationStatus(str, Enum):
    """Verification outcome."""
    VERIFIED = "verified"         # Claim confirmed
    PARTIALLY_VERIFIED = "partially_verified"  # Partially confirmed
    UNVERIFIED = "unverified"     # Could not verify
    CONTRADICTED = "contradicted" # Evidence contradicts claim
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # Not enough evidence


@dataclass
class VerificationResult:
    """Result of a verification."""
    claim: str
    status: VerificationStatus
    confidence: float  # 0-1
    evidence_used: List[str] = field(default_factory=list)
    contradictions: List[str] = field(default_factory=list)
    reasoning: str = ""
    verified_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    verification_level: VerificationLevel = VerificationLevel.STANDARD


@dataclass
class GoalIntegrityResult:
    """Result of goal integrity evaluation."""
    goal: str
    achieved: bool
    completeness: float  # 0-1
    accuracy: float      # 0-1
    gaps: List[str] = field(default_factory=list)
    deviations: List[str] = field(default_factory=list)
    evidence_quality: float = 0.0
    evaluated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class ExecutionVerificationResult:
    """Result of execution verification."""
    task_id: str
    goal_integrity: GoalIntegrityResult
    claim_verifications: List[VerificationResult] = field(default_factory=list)
    overall_confidence: float = 0.0
    passed: bool = False
    evaluated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


class VerdictEngine:
    """
    Verification engine for claims and goal achievement.

    Provides:
    - Claim verification against evidence
    - Goal integrity evaluation
    - Contradiction detection
    - Confidence calibration
    """

    def __init__(
        self,
        default_level: VerificationLevel = VerificationLevel.STANDARD,
        min_confidence_threshold: float = 0.6,
    ):
        self.default_level = default_level
        self.min_confidence_threshold = min_confidence_threshold

    async def verify_claim(
        self,
        claim: str,
        evidence: List[str],
        domain: str = "",
        level: Optional[VerificationLevel] = None,
    ) -> VerificationResult:
        """
        Verify a claim against provided evidence.

        Args:
            claim: The claim to verify
            evidence: List of evidence strings
            domain: Optional domain context
            level: Verification thoroughness level

        Returns:
            VerificationResult with status and confidence
        """
        level = level or self.default_level

        if not evidence:
            return VerificationResult(
                claim=claim,
                status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                confidence=0.0,
                reasoning="No evidence provided for verification",
                verification_level=level,
            )

        # Analyze claim type
        claim_type = self._classify_claim(claim)

        # Extract key assertions from claim
        assertions = self._extract_assertions(claim)

        # Check each assertion against evidence
        verified_assertions = 0
        contradicted_assertions = 0
        all_evidence_used = []
        all_contradictions = []

        for assertion in assertions:
            assertion_result = self._verify_assertion(assertion, evidence, claim_type)

            if assertion_result["supported"]:
                verified_assertions += 1
                all_evidence_used.extend(assertion_result["supporting_evidence"])
            elif assertion_result["contradicted"]:
                contradicted_assertions += 1
                all_contradictions.extend(assertion_result["contradicting_evidence"])

        # Determine overall status
        total_assertions = len(assertions) if assertions else 1

        if contradicted_assertions > 0:
            status = VerificationStatus.CONTRADICTED
            confidence = max(0.0, 1.0 - (contradicted_assertions / total_assertions))
        elif verified_assertions == total_assertions:
            status = VerificationStatus.VERIFIED
            confidence = 0.9
        elif verified_assertions > 0:
            status = VerificationStatus.PARTIALLY_VERIFIED
            confidence = verified_assertions / total_assertions
        else:
            status = VerificationStatus.UNVERIFIED
            confidence = 0.1

        # Adjust confidence based on evidence quality
        evidence_quality = self._assess_evidence_quality(evidence)
        confidence = confidence * (0.5 + 0.5 * evidence_quality)

        # Generate reasoning
        reasoning = self._generate_reasoning(
            claim, assertions, verified_assertions, contradicted_assertions,
            evidence_quality, status
        )

        return VerificationResult(
            claim=claim,
            status=status,
            confidence=round(confidence, 2),
            evidence_used=list(set(all_evidence_used)),
            contradictions=list(set(all_contradictions)),
            reasoning=reasoning,
            verification_level=level,
        )

    def _classify_claim(self, claim: str) -> str:
        """Classify claim type for appropriate verification strategy."""
        claim_lower = claim.lower()

        if any(kw in claim_lower for kw in ["percent", "%", "increase", "decrease", "statistic", "metric", "number"]):
            return "statistical"
        elif any(kw in claim_lower for kw in ["step", "process", "procedure", "how to", "method"]):
            return "procedural"
        elif any(kw in claim_lower for kw in ["defined", "definition", "means", "refers to"]):
            return "definitional"
        elif any(kw in claim_lower for kw in ["compare", "versus", "better", "worse", "faster", "slower"]):
            return "comparative"
        elif any(kw in claim_lower for kw in ["api", "sdk", "framework", "library", "version", "protocol"]):
            return "technical"
        return "factual"

    def _normalize_keywords(self, keywords: Set[str]) -> Set[str]:
        """Normalize keywords by adding singular/plural forms."""
        normalized = set(keywords)
        for kw in keywords:
            # Plural -> singular: remove trailing 's' for words > 4 chars
            if len(kw) > 4 and kw.endswith('s') and not kw.endswith('ss'):
                normalized.add(kw[:-1])
            # Singular -> plural: add 's' for words > 3 chars (simple heuristic)
            elif len(kw) > 3 and not kw.endswith('s'):
                normalized.add(kw + 's')
            # Handle 'ies' -> 'y' (e.g., architectures -> architecture)
            if len(kw) > 5 and kw.endswith('ies'):
                normalized.add(kw[:-3] + 'y')
            # Handle 'y' -> 'ies' (e.g., architecture -> architectures)
            elif len(kw) > 4 and kw.endswith('y') and not kw.endswith('ey'):
                normalized.add(kw[:-1] + 'ies')
        return normalized

    def _extract_assertions(self, claim: str) -> List[str]:
        """Extract verifiable assertions from a claim."""
        # Split claim into atomic assertions
        assertions = []

        # Split by common conjunctions
        parts = re.split(r'\s+(?:and|but|however|therefore|thus|so|because)\s+', claim, flags=re.IGNORECASE)

        for part in parts:
            part = part.strip()
            if len(part) > 10:  # Minimum assertion length
                assertions.append(part)

        # If no conjunctions found, treat whole claim as one assertion
        if not assertions:
            assertions = [claim]

        return assertions

    def _verify_assertion(
        self,
        assertion: str,
        evidence: List[str],
        claim_type: str
    ) -> Dict[str, Any]:
        """Verify a single assertion against evidence."""
        assertion_lower = assertion.lower()
        assertion_keywords = self._normalize_keywords(set(re.findall(r'\b\w{4,}\b', assertion_lower)))

        # Check if assertion contains negation
        assertion_negation = any(
            ind in assertion_lower for ind in [
                "not", "no ", "never", "cannot", "does not", "is not", "are not",
                "don't", "doesn't", "didn't", "won't", "wouldn't", "shouldn't"
            ]
        )

        supporting = []
        contradicting = []

        for ev in evidence:
            ev_lower = ev.lower()
            ev_keywords = self._normalize_keywords(set(re.findall(r'\b\w{4,}\b', ev_lower)))

            # Calculate keyword overlap
            overlap = assertion_keywords & ev_keywords
            overlap_ratio = len(overlap) / max(len(assertion_keywords), 1)

            # Check for contradiction:
            # - If assertion has negation but evidence affirms (high overlap without negation)
            # - If evidence has negation but assertion affirms
            evidence_negation = any(
                ind in ev_lower for ind in [
                    "not", "no ", "never", "cannot", "does not", "is not", "are not",
                    "don't", "doesn't", "didn't", "won't", "wouldn't", "shouldn't"
                ]
            )

            # Contradiction: one has negation, other doesn't, but they share keywords
            has_contradiction = (
                (assertion_negation != evidence_negation) and overlap_ratio > 0.3
            )

            if has_contradiction:
                contradicting.append(ev[:200])
            elif overlap_ratio > 0.3:
                supporting.append(ev[:200])

        return {
            "supported": len(supporting) > 0,
            "contradicted": len(contradicting) > 0,
            "supporting_evidence": supporting,
            "contradicting_evidence": contradicting,
            "overlap_ratio": overlap_ratio if 'overlap_ratio' in locals() else 0,
        }

    def _assess_evidence_quality(self, evidence: List[str]) -> float:
        """Assess overall quality of evidence."""
        if not evidence:
            return 0.0

        quality_scores = []

        for ev in evidence:
            score = 0.5  # Base score

            # Length indicates detail
            if len(ev) > 200:
                score += 0.1
            if len(ev) > 500:
                score += 0.1

            # Specificity indicators
            if any(kw in ev.lower() for kw in ["study", "research", "paper", "analysis", "report"]):
                score += 0.1
            if any(kw in ev.lower() for kw in ["data", "results", "findings", "evidence", "shows", "demonstrates"]):
                score += 0.1
            if re.search(r'\d+(?:\.\d+)?%', ev):  # Has statistics
                score += 0.1
            if re.search(r'\b(?:according to|reported by|published in|doi:|arxiv:)', ev, re.IGNORECASE):
                score += 0.1

            quality_scores.append(min(score, 1.0))

        return sum(quality_scores) / len(quality_scores)

    def _generate_reasoning(
        self,
        claim: str,
        assertions: List[str],
        verified: int,
        contradicted: int,
        evidence_quality: float,
        status: VerificationStatus
    ) -> str:
        """Generate human-readable reasoning for verification result."""
        parts = []

        parts.append(f"Claim: \"{claim[:100]}...\"")
        parts.append(f"Assertions analyzed: {len(assertions)}")
        parts.append(f"Verified: {verified}, Contradicted: {contradicted}")
        parts.append(f"Evidence quality: {evidence_quality:.0%}")
        parts.append(f"Status: {status.value}")

        if status == VerificationStatus.VERIFIED:
            parts.append("All assertions supported by evidence.")
        elif status == VerificationStatus.PARTIALLY_VERIFIED:
            parts.append(f"{verified}/{len(assertions)} assertions supported.")
        elif status == VerificationStatus.CONTRADICTED:
            parts.append(f"{contradicted} assertion(s) contradicted by evidence.")
        elif status == VerificationStatus.INSUFFICIENT_EVIDENCE:
            parts.append("Insufficient evidence to verify claim.")
        else:
            parts.append("Claim could not be verified with available evidence.")

        return " | ".join(parts)

    async def evaluate_goal_integrity(
        self,
        goal: str,
        achieved_results: Dict[str, Any],
        evidence: List[str],
        domain: str = "",
    ) -> GoalIntegrityResult:
        """
        Evaluate whether the original goal was achieved.

        Args:
            goal: Original goal statement
            achieved_results: Dictionary of results achieved
            evidence: Supporting evidence
            domain: Optional domain context

        Returns:
            GoalIntegrityResult with achievement assessment
        """
        # Extract goal requirements
        goal_requirements = self._extract_goal_requirements(goal)

        # Check each requirement
        met_requirements = 0
        gaps = []
        deviations = []

        for req in goal_requirements:
            req_met = self._check_requirement(req, achieved_results, evidence)
            if req_met:
                met_requirements += 1
            else:
                gaps.append(f"Requirement not met: {req}")

        # Check for deviations (unexpected results)
        for key, value in achieved_results.items():
            if not any(key.lower() in req.lower() for req in goal_requirements):
                deviations.append(f"Unexpected result: {key} = {value}")

        # Calculate completeness
        completeness = met_requirements / max(len(goal_requirements), 1)

        # Calculate accuracy based on evidence
        accuracy = 0.0
        if evidence:
            # Verify a sample of results against evidence
            sample_claims = list(achieved_results.values())[:3]
            for claim in sample_claims:
                if isinstance(claim, str):
                    vr = await self.verify_claim(claim, evidence, domain)
                    accuracy += vr.confidence
            accuracy = accuracy / max(len(sample_claims), 1)
        else:
            accuracy = 0.5  # Unknown without evidence

        # Overall achievement
        achieved = completeness >= 0.8 and accuracy >= 0.6

        # Evidence quality
        evidence_quality = self._assess_evidence_quality(evidence)

        return GoalIntegrityResult(
            goal=goal,
            achieved=achieved,
            completeness=round(completeness, 2),
            accuracy=round(accuracy, 2),
            gaps=gaps,
            deviations=deviations,
            evidence_quality=round(evidence_quality, 2),
        )

    def _extract_goal_requirements(self, goal: str) -> List[str]:
        """Extract explicit requirements from goal statement."""
        requirements = []

        # Look for imperative statements
        imperative_patterns = [
            r'(?:find|locate|identify|discover|search for|research)\s+(.+?)(?:\.|,|$)',
            r'(?:extract|get|retrieve|collect)\s+(.+?)(?:\.|,|$)',
            r'(?:verify|confirm|validate|check)\s+(.+?)(?:\.|,|$)',
            r'(?:compare|evaluate|assess|analyze)\s+(.+?)(?:\.|,|$)',
            r'(?:create|generate|produce|build)\s+(.+?)(?:\.|,|$)',
        ]

        for pattern in imperative_patterns:
            matches = re.findall(pattern, goal, re.IGNORECASE)
            requirements.extend([m.strip() for m in matches if len(m.strip()) > 5])

        # If no patterns matched, use the whole goal
        if not requirements:
            requirements = [goal]

        return requirements

    def _check_requirement(
        self,
        requirement: str,
        achieved_results: Dict[str, Any],
        evidence: List[str]
    ) -> bool:
        """Check if a requirement is met by results."""
        req_lower = requirement.lower()
        req_keywords = self._normalize_keywords(set(re.findall(r'\b\w{4,}\b', req_lower)))

        # Check achieved results
        for key, value in achieved_results.items():
            result_text = f"{key} {value}".lower()
            result_keywords = self._normalize_keywords(set(re.findall(r'\b\w{4,}\b', result_text)))

            overlap = req_keywords & result_keywords
            if len(overlap) / max(len(req_keywords), 1) > 0.4:
                return True

        # Check evidence
        for ev in evidence:
            ev_keywords = self._normalize_keywords(set(re.findall(r'\b\w{4,}\b', ev.lower())))
            overlap = req_keywords & ev_keywords
            if len(overlap) / max(len(req_keywords), 1) > 0.4:
                return True

        return False

    async def verify_execution(
        self,
        task_id: str,
        goal: str,
        execution_results: Dict[str, Any],
        evidence: List[str],
        domain: str = "",
    ) -> ExecutionVerificationResult:
        """
        Comprehensive verification of task execution.

        Args:
            task_id: Task identifier
            goal: Original goal
            execution_results: Results from execution
            evidence: Collected evidence
            domain: Optional domain context

        Returns:
            ExecutionVerificationResult with full assessment
        """
        # Evaluate goal integrity
        goal_integrity = await self.evaluate_goal_integrity(
            goal=goal,
            achieved_results=execution_results,
            evidence=evidence,
            domain=domain,
        )

        # Verify key claims from execution
        claim_verifications = []
        claims = [v for v in execution_results.values() if isinstance(v, str)]

        for claim in claims[:10]:  # Limit to 10 claims
            vr = await self.verify_claim(claim, evidence, domain)
            claim_verifications.append(vr)

        # Calculate overall confidence
        # Claim confidences already include evidence quality, so don't double-count
        if claim_verifications:
            overall_confidence = sum(v.confidence for v in claim_verifications) / len(claim_verifications)
        else:
            overall_confidence = goal_integrity.completeness * goal_integrity.accuracy

        # Factor in goal integrity completeness and accuracy (less aggressively)
        # If goal achieved, confidence should be close to claim confidence
        if goal_integrity.achieved:
            overall_confidence = overall_confidence * (0.7 + 0.3 * goal_integrity.accuracy)
        else:
            overall_confidence = overall_confidence * (0.5 + 0.5 * goal_integrity.completeness) * (0.5 + 0.5 * goal_integrity.accuracy)

        # Determine pass/fail
        passed = (
            goal_integrity.achieved and
            overall_confidence >= self.min_confidence_threshold and
            all(v.status != VerificationStatus.CONTRADICTED for v in claim_verifications)
        )

        return ExecutionVerificationResult(
            task_id=task_id,
            goal_integrity=goal_integrity,
            claim_verifications=claim_verifications,
            overall_confidence=round(overall_confidence, 2),
            passed=passed,
        )


# Global instance
_global_verdict_engine: Optional[VerdictEngine] = None


def get_verdict_engine(
    default_level: VerificationLevel = VerificationLevel.STANDARD,
    min_confidence_threshold: float = 0.6,
) -> VerdictEngine:
    """Get or create the global VerdictEngine instance."""
    global _global_verdict_engine
    if _global_verdict_engine is None:
        _global_verdict_engine = VerdictEngine(
            default_level=default_level,
            min_confidence_threshold=min_confidence_threshold,
        )
    return _global_verdict_engine


def set_verdict_engine(engine: VerdictEngine):
    """Set the global VerdictEngine instance."""
    global _global_verdict_engine
    _global_verdict_engine = engine