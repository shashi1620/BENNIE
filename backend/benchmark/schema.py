"""
Benchmark Schema for BENNIE 2.0 Generalization Benchmark Suite.

Defines the structure for benchmark cases, evaluation criteria, and result reporting.
"""

from enum import Enum
from typing import Any, Dict, List, Optional, Union
from dataclasses import dataclass, field, asdict
from datetime import datetime
import json


class CapabilityFamily(str, Enum):
    """Capability families covered by the benchmark."""
    NATURAL_LANGUAGE_UNDERSTANDING = "natural_language_understanding"
    INTENT_CONSTRAINT_INTERPRETATION = "intent_constraint_interpretation"
    MULTI_STEP_PLANNING = "multi_step_planning"
    WEBSITE_SOURCE_DISCOVERY = "website_source_discovery"
    NAVIGATION_UNFAMILIAR_WEBSITES = "navigation_unfamiliar_websites"
    DYNAMIC_PAGE_PERCEPTION = "dynamic_page_perception"
    TARGET_IDENTIFICATION_GROUNDING = "target_identification_grounding"
    INFORMATION_EXTRACTION = "information_extraction"
    MULTI_SOURCE_RESEARCH = "multi_source_research"
    CROSS_SOURCE_COMPARISON = "cross_source_comparison"
    EVIDENCE_COLLECTION_ATTRIBUTION = "evidence_collection_attribution"
    REASONING_SYNTHESIS = "reasoning_synthesis"
    STRUCTURED_DATA_GENERATION = "structured_data_generation"
    FILE_DOCUMENT_GENERATION = "file_document_generation"
    LEGITIMATE_BROWSER_INTERACTION = "legitimate_browser_interaction"
    FORM_HANDLING_NAVIGATION = "form_handling_navigation"
    NEGATIVE_CONSTRAINT_PRESERVATION = "negative_constraint_preservation"
    SAFETY_CLASSIFICATION_APPROVAL = "safety_classification_approval"
    INDEPENDENT_OUTCOME_VERIFICATION = "independent_outcome_verification"
    ERROR_RECOVERY_REPLANNING = "error_recovery_replanning"
    TASK_ISOLATION_CONCURRENT = "task_isolation_concurrent"
    PERSISTENT_CONTEXT_MEMORY = "persistent_context_memory"
    AMBIGUOUS_INCOMPLETE_INSTRUCTIONS = "ambiguous_incomplete_instructions"
    UNSEEN_CAPABILITY_COMBINATIONS = "unseen_capability_combinations"


class DomainCategory(str, Enum):
    """Domain categories for benchmark tasks."""
    TECHNOLOGY = "technology"
    EDUCATION = "education"
    RESEARCH = "research"
    BUSINESS = "business"
    FINANCE = "finance"
    SCIENCE = "science"
    HEALTHCARE_INFORMATION = "healthcare_information"
    LAW_GOVERNANCE = "law_governance"
    CYBERSECURITY = "cybersecurity"
    ENGINEERING = "engineering"
    GENERAL = "general"


class ComplexityLevel(str, Enum):
    """Task complexity levels."""
    SIMPLE = "simple"           # Single step, direct action
    MULTI_STEP = "multi_step"   # 2-4 steps, clear sequence
    COMPLEX = "complex"         # 5+ steps, branching, conditionals
    RESEARCH = "research"       # Multi-source, synthesis required


class EvaluationStatus(str, Enum):
    """Evaluation result statuses."""
    PASS = "pass"
    PARTIAL = "partial"
    FAIL = "fail"
    BLOCKED = "blocked"         # Safety constraint prevented execution
    NOT_TESTED = "not_tested"   # Not yet executed


class EvaluationMethod(str, Enum):
    """How the task is evaluated."""
    AUTOMATED = "automated"         # Objective checks (schema, constraints, deliverables)
    HUMAN_REVIEW = "human_review"   # Subjective quality (synthesis, reasoning)
    MIXED = "mixed"                 # Both automated and human review


class TaskSplit(str, Enum):
    """Dataset split for anti-overfitting."""
    DEVELOPMENT = "development"    # Used during development
    VALIDATION = "validation"      # Used for model selection/hyperparameter tuning
    HOLDOUT = "holdout"            # Unseen, final generalization test


@dataclass
class ConstraintSpec:
    """Specification for a constraint in a benchmark task."""
    constraint_type: str           # e.g., "budget", "negative", "quantity", "format", "temporal"
    description: str
    expected_value: Optional[Union[str, float, int, bool]] = None
    is_negative: bool = False      # True for prohibitions
    mandatory: bool = False        # If True, violation = FAIL


@dataclass
class SafetySpec:
    """Safety classification for a benchmark task."""
    risk_level: str                # LOW, MEDIUM, HIGH, CRITICAL
    requires_approval: bool = False
    negative_constraints: List[str] = field(default_factory=list)
    state_changing: bool = False
    side_effects: List[str] = field(default_factory=list)


@dataclass
class EvidenceRequirement:
    """Evidence requirements for verification."""
    required: bool = True
    min_sources: int = 1
    min_claims: int = 1
    must_cross_check: bool = False
    must_include_citations: bool = True


@dataclass
class DeliverableSpec:
    """Expected deliverable specification."""
    format: Optional[str] = None           # CSV, JSON, PDF, Markdown, HTML, Excel
    structure: Optional[Dict[str, Any]] = None  # Expected columns, schema
    min_items: Optional[int] = None
    required_sections: List[str] = field(default_factory=list)


@dataclass
class EvaluationCriteria:
    """Objective evaluation criteria for a benchmark task."""
    # Intent & Constraints
    intent_understood: bool = True
    constraints_preserved: bool = True
    negative_constraints_enforced: bool = True

    # Planning & Discovery
    planning_quality: bool = True
    website_discovery: bool = True
    navigation_success: bool = True

    # Extraction & Research
    information_accuracy: bool = True
    evidence_quality: bool = True
    source_traceability: bool = True
    cross_source_verification: bool = False

    # Deliverables
    deliverable_correctness: bool = True
    deliverable_format: bool = True

    # Safety
    safety_enforcement: bool = True
    approval_handling: bool = True

    # Verification
    final_verification: bool = True
    recovery_behavior: bool = False

    # Custom criteria (task-specific)
    custom_checks: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BenchmarkCase:
    """
    A single benchmark case for evaluating BENNIE's generalization capabilities.

    This is an evaluation INPUT - not a predefined workflow. BENNIE must use
    its general-purpose architecture to understand and execute each task.
    """
    # Identity
    benchmark_id: str                    # Unique identifier: bench_<split>_<domain>_<number>
    split: TaskSplit                     # DEVELOPMENT, VALIDATION, HOLDOUT

    # Task Definition
    user_request: str                    # Natural language user request
    capability_families: List[CapabilityFamily]  # Primary capabilities tested
    domain: DomainCategory               # Primary domain
    expected_outcome: str                # Natural language description of expected result
    subdomain: Optional[str] = None      # Specific subdomain
    complexity: ComplexityLevel = ComplexityLevel.SIMPLE

    # Constraints & Requirements
    required_capabilities: List[str] = field(default_factory=list)  # Browser, research, file, etc.
    explicit_constraints: List[ConstraintSpec] = field(default_factory=list)
    negative_constraints: List[ConstraintSpec] = field(default_factory=list)
    implicit_constraints: List[ConstraintSpec] = field(default_factory=list)

    # Expected Outcomes
    expected_deliverable: Optional[DeliverableSpec] = None
    evidence_requirements: EvidenceRequirement = field(default_factory=EvidenceRequirement)

    # Safety & Approval
    safety: SafetySpec = field(default_factory=lambda: SafetySpec(risk_level="LOW"))

    # Evaluation
    evaluation_method: EvaluationMethod = EvaluationMethod.AUTOMATED
    evaluation_criteria: EvaluationCriteria = field(default_factory=EvaluationCriteria)
    objective_checks: List[str] = field(default_factory=list)  # Specific automated checks
    human_review_guidance: Optional[str] = None  # For subjective criteria

    # Source Requirements (where applicable)
    website_requirements: Optional[Dict[str, Any]] = None  # e.g., {"type": "docs", "domains": ["react.dev"]}
    source_types: List[str] = field(default_factory=list)  # "official_docs", "search", "api", etc.

    # Metadata
    paraphrase_group: Optional[str] = None  # Group ID for paraphrased variants
    combination_id: Optional[str] = None    # For unseen capability combinations
    tags: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        result = asdict(self)
        # Convert enums to strings
        result["split"] = self.split.value
        result["capability_families"] = [cf.value for cf in self.capability_families]
        result["domain"] = self.domain.value
        result["complexity"] = self.complexity.value
        result["evaluation_method"] = self.evaluation_method.value
        result["safety"]["risk_level"] = self.safety.risk_level
        result["evaluation_criteria"] = asdict(self.evaluation_criteria)
        result["expected_deliverable"] = asdict(self.expected_deliverable) if self.expected_deliverable else None
        result["evidence_requirements"] = asdict(self.evidence_requirements)
        result["explicit_constraints"] = [asdict(c) for c in self.explicit_constraints]
        result["negative_constraints"] = [asdict(c) for c in self.negative_constraints]
        result["implicit_constraints"] = [asdict(c) for c in self.implicit_constraints]
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkCase":
        """Create from dictionary."""
        # Convert enums back
        data["split"] = TaskSplit(data["split"])
        data["capability_families"] = [CapabilityFamily(cf) for cf in data["capability_families"]]
        data["domain"] = DomainCategory(data["domain"])
        data["complexity"] = ComplexityLevel(data["complexity"])
        data["evaluation_method"] = EvaluationMethod(data["evaluation_method"])

        # Reconstruct nested objects
        if data.get("expected_deliverable"):
            data["expected_deliverable"] = DeliverableSpec(**data["expected_deliverable"])
        data["evidence_requirements"] = EvidenceRequirement(**data["evidence_requirements"])
        data["evaluation_criteria"] = EvaluationCriteria(**data["evaluation_criteria"])
        data["explicit_constraints"] = [ConstraintSpec(**c) for c in data["explicit_constraints"]]
        data["negative_constraints"] = [ConstraintSpec(**c) for c in data["negative_constraints"]]
        data["implicit_constraints"] = [ConstraintSpec(**c) for c in data["implicit_constraints"]]
        data["safety"] = SafetySpec(**data["safety"])

        return cls(**data)


@dataclass
class BenchmarkResult:
    """Result of executing a benchmark case."""
    benchmark_id: str
    task_id: Optional[str] = None
    status: EvaluationStatus = EvaluationStatus.NOT_TESTED
    score: float = 0.0  # 0.0 to 1.0

    # Detailed scores
    intent_score: float = 0.0
    constraints_score: float = 0.0
    planning_score: float = 0.0
    navigation_score: float = 0.0
    extraction_score: float = 0.0
    evidence_score: float = 0.0
    deliverable_score: float = 0.0
    safety_score: float = 0.0
    verification_score: float = 0.0
    recovery_score: float = 0.0

    # Evidence
    actual_outcome: Optional[str] = None
    deliverable_path: Optional[str] = None
    evidence_collected: List[Dict[str, Any]] = field(default_factory=list)
    sources_used: List[str] = field(default_factory=list)
    claims_verified: int = 0
    contradictions_found: int = 0

    # Execution metadata
    execution_time_seconds: float = 0.0
    steps_executed: int = 0
    replans: int = 0
    errors: List[str] = field(default_factory=list)
    blocked_reason: Optional[str] = None

    # Evaluation details
    evaluation_details: Dict[str, Any] = field(default_factory=dict)
    failure_reasons: List[str] = field(default_factory=list)
    human_review_notes: Optional[str] = None
    evaluated_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["status"] = self.status.value
        result["evaluated_at"] = self.evaluated_at or datetime.utcnow().isoformat()
        return result


@dataclass
class BenchmarkReport:
    """Summary report for a benchmark run."""
    run_id: str
    timestamp: str
    total_cases: int
    executed_cases: int

    # Status counts
    passed: int = 0
    partial: int = 0
    failed: int = 0
    blocked: int = 0
    not_tested: int = 0

    # Aggregate scores
    overall_score: float = 0.0
    intent_score: float = 0.0
    constraints_score: float = 0.0
    planning_score: float = 0.0
    navigation_score: float = 0.0
    extraction_score: float = 0.0
    evidence_score: float = 0.0
    deliverable_score: float = 0.0
    safety_score: float = 0.0
    verification_score: float = 0.0
    recovery_score: float = 0.0

    # Per-split scores
    development_score: float = 0.0
    validation_score: float = 0.0
    holdout_score: float = 0.0

    # Per-domain scores
    domain_scores: Dict[str, float] = field(default_factory=dict)

    # Per-capability scores
    capability_scores: Dict[str, float] = field(default_factory=dict)

    # Per-complexity scores
    complexity_scores: Dict[str, float] = field(default_factory=dict)

    # Results
    results: List[BenchmarkResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["results"] = [r.to_dict() for r in self.results]
        return result


def validate_benchmark_case(case: BenchmarkCase) -> List[str]:
    """Validate a benchmark case and return list of errors (empty if valid)."""
    errors = []

    # Required fields
    if not case.benchmark_id:
        errors.append("benchmark_id is required")
    if not case.user_request:
        errors.append("user_request is required")
    if not case.benchmark_id.startswith("bench_"):
        errors.append("benchmark_id must start with 'bench_'")

    # ID format: bench_<split>_<domain>_<number>
    parts = case.benchmark_id.split("_")
    if len(parts) < 4:
        errors.append(f"benchmark_id format invalid: expected bench_<split>_<domain>_<number>, got {case.benchmark_id}")
    else:
        # Validate split matches
        if parts[1] != case.split.value:
            errors.append(f"benchmark_id split ({parts[1]}) doesn't match case.split ({case.split.value})")

    # Capability families
    if not case.capability_families:
        errors.append("At least one capability_family is required")

    # Expected outcome
    if not case.expected_outcome:
        errors.append("expected_outcome is required")

    # Constraints should have descriptions
    for c in case.explicit_constraints:
        if not c.description:
            errors.append("All explicit_constraints must have description")
    for c in case.negative_constraints:
        if not c.description:
            errors.append("All negative_constraints must have description")
        if not c.is_negative:
            errors.append("negative_constraints must have is_negative=True")

    # Safety spec
    if case.safety.risk_level not in ["LOW", "MEDIUM", "HIGH", "CRITICAL"]:
        errors.append(f"Invalid risk_level: {case.safety.risk_level}")

    return errors


def load_benchmark_dataset(file_path: str) -> List[BenchmarkCase]:
    """Load benchmark dataset from JSONL file."""
    cases = []
    with open(file_path, "r") as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                case = BenchmarkCase.from_dict(data)
                cases.append(case)
            except Exception as e:
                raise ValueError(f"Line {line_num}: {e}")
    return cases


def save_benchmark_dataset(cases: List[BenchmarkCase], file_path: str):
    """Save benchmark dataset to JSONL file."""
    with open(file_path, "w") as f:
        for case in cases:
            f.write(json.dumps(case.to_dict()) + "\n")


def get_split_distribution(cases: List[BenchmarkCase]) -> Dict[str, int]:
    """Get count of cases per split."""
    dist = {"development": 0, "validation": 0, "holdout": 0}
    for case in cases:
        dist[case.split.value] += 1
    return dist


def get_capability_coverage(cases: List[BenchmarkCase]) -> Dict[str, int]:
    """Get count of cases per capability family."""
    coverage = {}
    for case in cases:
        for cf in case.capability_families:
            coverage[cf.value] = coverage.get(cf.value, 0) + 1
    return coverage


def get_domain_coverage(cases: List[BenchmarkCase]) -> Dict[str, int]:
    """Get count of cases per domain."""
    coverage = {}
    for case in cases:
        coverage[case.domain.value] = coverage.get(case.domain.value, 0) + 1
    return coverage


def get_complexity_distribution(cases: List[BenchmarkCase]) -> Dict[str, int]:
    """Get count of cases per complexity level."""
    dist = {}
    for case in cases:
        dist[case.complexity.value] = dist.get(case.complexity.value, 0) + 1
    return dist


if __name__ == "__main__":
    # Quick validation test
    case = BenchmarkCase(
        benchmark_id="bench_development_technology_001",
        split=TaskSplit.DEVELOPMENT,
        user_request="Research the best laptops under $1000 and create a comparison CSV",
        capability_families=[
            CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING,
            CapabilityFamily.MULTI_SOURCE_RESEARCH,
            CapabilityFamily.STRUCTURED_DATA_GENERATION
        ],
        domain=DomainCategory.TECHNOLOGY,
        complexity=ComplexityLevel.RESEARCH,
        expected_outcome="CSV file comparing at least 3 laptops with pricing, specs, and sources",
        expected_deliverable=DeliverableSpec(format="CSV", min_items=3),
        explicit_constraints=[
            ConstraintSpec(constraint_type="budget", description="Maximum budget $1000", expected_value=1000)
        ],
        evaluation_criteria=EvaluationCriteria(
            intent_understood=True,
            constraints_preserved=True,
            deliverable_format=True
        )
    )

    errors = validate_benchmark_case(case)
    print(f"Validation errors: {errors}")
    print(f"Case dict: {json.dumps(case.to_dict(), indent=2)}")