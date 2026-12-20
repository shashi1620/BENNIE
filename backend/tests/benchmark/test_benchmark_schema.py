"""
Tests for the benchmark schema validation.
"""

import pytest
from backend.benchmark.schema import (
    BenchmarkCase,
    ConstraintSpec,
    SafetySpec,
    EvidenceRequirement,
    DeliverableSpec,
    EvaluationCriteria,
    CapabilityFamily,
    DomainCategory,
    ComplexityLevel,
    TaskSplit,
    EvaluationStatus,
    EvaluationMethod,
    validate_benchmark_case,
    load_benchmark_dataset,
    save_benchmark_dataset,
    get_split_distribution,
    get_capability_coverage,
    get_domain_coverage,
    get_complexity_distribution,
)


class TestBenchmarkSchema:
    """Test the benchmark case schema and validation."""

    def test_valid_benchmark_case(self):
        """Test creating a valid benchmark case."""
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
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_invalid_benchmark_id_format(self):
        """Test that benchmark_id must follow format."""
        case = BenchmarkCase(
            benchmark_id="invalid_id",
            split=TaskSplit.DEVELOPMENT,
            user_request="Test task",
            capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="Test outcome",
        )

        errors = validate_benchmark_case(case)
        assert any("benchmark_id must start with 'bench_'" in e for e in errors)

    def test_missing_user_request(self):
        """Test that user_request is required."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="",
            capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="Test outcome",
        )

        errors = validate_benchmark_case(case)
        assert any("user_request is required" in e for e in errors)

    def test_missing_capability_families(self):
        """Test that at least one capability_family is required."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="Test task",
            capability_families=[],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="Test outcome",
        )

        errors = validate_benchmark_case(case)
        assert any("At least one capability_family is required" in e for e in errors)

    def test_missing_expected_outcome(self):
        """Test that expected_outcome is required."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="Test task",
            capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="",
        )

        errors = validate_benchmark_case(case)
        assert any("expected_outcome is required" in e for e in errors)

    def test_negative_constraint_must_have_is_negative_true(self):
        """Test that negative_constraints must have is_negative=True."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="Test task",
            capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="Test outcome",
            negative_constraints=[
                ConstraintSpec(constraint_type="negative", description="Don't do X", is_negative=False)
            ],
        )

        errors = validate_benchmark_case(case)
        assert any("negative_constraints must have is_negative=True" in e for e in errors)

    def test_invalid_risk_level(self):
        """Test that safety risk_level must be valid."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="Test task",
            capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.SIMPLE,
            expected_outcome="Test outcome",
            safety=SafetySpec(risk_level="INVALID"),
        )

        errors = validate_benchmark_case(case)
        assert any("Invalid risk_level" in e for e in errors)

    def test_benchmark_case_serialization(self):
        """Test that benchmark case can be serialized and deserialized."""
        case = BenchmarkCase(
            benchmark_id="bench_development_technology_001",
            split=TaskSplit.DEVELOPMENT,
            user_request="Research the best laptops under $1000",
            capability_families=[
                CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING,
                CapabilityFamily.MULTI_SOURCE_RESEARCH,
            ],
            domain=DomainCategory.TECHNOLOGY,
            complexity=ComplexityLevel.RESEARCH,
            expected_outcome="Research report with sources",
            explicit_constraints=[
                ConstraintSpec(constraint_type="budget", description="Maximum budget $1000", expected_value=1000)
            ],
            negative_constraints=[
                ConstraintSpec(constraint_type="negative", description="Don't include sponsored results", is_negative=True)
            ],
        )

        # Serialize
        data = case.to_dict()
        assert data["benchmark_id"] == "bench_development_technology_001"
        assert data["split"] == "development"
        assert len(data["capability_families"]) == 2
        assert data["domain"] == "technology"
        assert data["complexity"] == "research"

        # Deserialize
        restored = BenchmarkCase.from_dict(data)
        assert restored.benchmark_id == case.benchmark_id
        assert restored.split == case.split
        assert len(restored.capability_families) == len(case.capability_families)
        assert restored.domain == case.domain
        assert restored.complexity == case.complexity
        assert len(restored.explicit_constraints) == 1
        assert len(restored.negative_constraints) == 1
        assert restored.negative_constraints[0].is_negative is True

    def test_split_distribution(self):
        """Test getting split distribution."""
        cases = [
            BenchmarkCase(
                benchmark_id="bench_development_technology_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 1",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                expected_outcome="Outcome 1",
            ),
            BenchmarkCase(
                benchmark_id="bench_validation_science_001",
                split=TaskSplit.VALIDATION,
                user_request="Test 2",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.SCIENCE,
                expected_outcome="Outcome 2",
            ),
            BenchmarkCase(
                benchmark_id="bench_holdout_finance_001",
                split=TaskSplit.HOLDOUT,
                user_request="Test 3",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.FINANCE,
                expected_outcome="Outcome 3",
            ),
        ]

        dist = get_split_distribution(cases)
        assert dist["development"] == 1
        assert dist["validation"] == 1
        assert dist["holdout"] == 1

    def test_capability_coverage(self):
        """Test getting capability coverage."""
        cases = [
            BenchmarkCase(
                benchmark_id="bench_development_technology_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 1",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING, CapabilityFamily.MULTI_SOURCE_RESEARCH],
                domain=DomainCategory.TECHNOLOGY,
                expected_outcome="Outcome 1",
            ),
            BenchmarkCase(
                benchmark_id="bench_development_science_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 2",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING, CapabilityFamily.STRUCTURED_DATA_GENERATION],
                domain=DomainCategory.SCIENCE,
                expected_outcome="Outcome 2",
            ),
        ]

        coverage = get_capability_coverage(cases)
        assert coverage["natural_language_understanding"] == 2
        assert coverage["multi_source_research"] == 1
        assert coverage["structured_data_generation"] == 1

    def test_domain_coverage(self):
        """Test getting domain coverage."""
        cases = [
            BenchmarkCase(
                benchmark_id="bench_development_technology_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 1",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                expected_outcome="Outcome 1",
            ),
            BenchmarkCase(
                benchmark_id="bench_development_technology_002",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 2",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                expected_outcome="Outcome 2",
            ),
            BenchmarkCase(
                benchmark_id="bench_development_science_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 3",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.SCIENCE,
                expected_outcome="Outcome 3",
            ),
        ]

        coverage = get_domain_coverage(cases)
        assert coverage["technology"] == 2
        assert coverage["science"] == 1

    def test_complexity_distribution(self):
        """Test getting complexity distribution."""
        cases = [
            BenchmarkCase(
                benchmark_id="bench_development_technology_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 1",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                complexity=ComplexityLevel.SIMPLE,
                expected_outcome="Outcome 1",
            ),
            BenchmarkCase(
                benchmark_id="bench_development_technology_002",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 2",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                complexity=ComplexityLevel.MULTI_STEP,
                expected_outcome="Outcome 2",
            ),
            BenchmarkCase(
                benchmark_id="bench_development_science_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test 3",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.SCIENCE,
                complexity=ComplexityLevel.COMPLEX,
                expected_outcome="Outcome 3",
            ),
        ]

        dist = get_complexity_distribution(cases)
        assert dist["simple"] == 1
        assert dist["multi_step"] == 1
        assert dist["complex"] == 1


class TestBenchmarkDatasetIO:
    """Test loading and saving benchmark datasets."""

    def test_save_and_load_dataset(self, tmp_path):
        """Test saving and loading a benchmark dataset."""
        cases = [
            BenchmarkCase(
                benchmark_id="bench_development_technology_001",
                split=TaskSplit.DEVELOPMENT,
                user_request="Test task 1",
                capability_families=[CapabilityFamily.NATURAL_LANGUAGE_UNDERSTANDING],
                domain=DomainCategory.TECHNOLOGY,
                expected_outcome="Outcome 1",
            ),
            BenchmarkCase(
                benchmark_id="bench_validation_science_001",
                split=TaskSplit.VALIDATION,
                user_request="Test task 2",
                capability_families=[CapabilityFamily.MULTI_SOURCE_RESEARCH],
                domain=DomainCategory.SCIENCE,
                expected_outcome="Outcome 2",
            ),
        ]

        file_path = tmp_path / "benchmark.jsonl"
        save_benchmark_dataset(cases, str(file_path))

        loaded = load_benchmark_dataset(str(file_path))
        assert len(loaded) == 2
        assert loaded[0].benchmark_id == "bench_development_technology_001"
        assert loaded[1].benchmark_id == "bench_validation_science_001"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])