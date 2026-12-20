from pathlib import Path
import json
import pytest

from backend.database.db import init_db
from backend.models.provider import LocalHeuristicProvider
from backend.optimization.hardware import HardwareProfiler
from training.datasets.collector import TrajectoryCollector, TrajectoryExample
from training.evaluation.evaluator import ModelOptimizationEvaluator
from training.preprocessing.pipeline import DatasetPreprocessor


@pytest.mark.asyncio
async def test_phase7_hardware_profiling_and_leak_free_dataset_pipeline(tmp_path: Path):
    await init_db()
    hw = await HardwareProfiler.profile(ollama_base="http://127.0.0.1:19999")
    assert hw.cpu_count >= 1
    assert hw.process_rss_mb > 0
    # Unreachable dummy port should cleanly report false without crashing
    assert hw.ollama_reachable is False

    # Build raw examples containing secrets and duplicate rows to test scrubbing + trajectory-grouped split
    raw = [
        TrajectoryExample(
            example_id="ex1",
            task_id="task_alpha",
            step_id="s1",
            task_type="ACTION",
            task_status="COMPLETED",
            goal="Login with api_key=sk-test-1234567890abcdef and submit form",
            current_url="https://app.example.com/login",
            visible_text="Enter Authorization: Bearer supersecrettoken999",
            dom_summary="[@id=1] <input> name='user'",
            action="fill",
            reason="Enter username; password=MySecretPassword9",
            expected_result="Username populated cleanly",
        ),
        # Exact duplicate of ex1 should be deduplicated
        TrajectoryExample(
            example_id="ex1_dup",
            task_id="task_alpha",
            step_id="s2",
            task_type="ACTION",
            task_status="COMPLETED",
            goal="Login with api_key=sk-test-1234567890abcdef and submit form",
            current_url="https://app.example.com/login",
            visible_text="Clean",
            dom_summary="[@id=1] <input> name='user'",
            action="fill",
            reason="Enter username again",
            expected_result="Username populated cleanly",
        ),
        TrajectoryExample(
            example_id="ex2",
            task_id="task_alpha",
            step_id="s3",
            task_type="ACTION",
            task_status="COMPLETED",
            goal="Click Sign In",
            current_url="https://app.example.com/login",
            dom_summary="[@id=2] <button> text='Sign In'",
            action="click",
            reason="Submit login",
            expected_result="Dashboard opens",
        ),
        TrajectoryExample(
            example_id="ex3",
            task_id="task_beta",
            step_id="s1",
            task_type="RESEARCH",
            task_status="COMPLETED",
            goal="Extract pricing summary",
            current_url="https://docs.example.com/pricing",
            dom_summary="[@id=1] <a> text='Compare'",
            action="extract_text",
            reason="Read pricing table",
            expected_result="Pricing captured",
        ),
        TrajectoryExample(
            example_id="ex4",
            task_id="task_gamma",
            step_id="s1",
            task_type="RESEARCH",
            task_status="COMPLETED",
            goal="Summarize extracted content",
            current_url="https://docs.example.com/pricing",
            dom_summary="",
            action="finish",
            reason="Complete with verified price evidence",
            expected_result="Completed",
            actual_result="Plan is $19/month.",
        ),
        # Invalid action should be filtered out as malformed
        TrajectoryExample(
            example_id="ex_bad",
            task_id="task_gamma",
            step_id="s2",
            task_type="ACTION",
            task_status="FAILED",
            goal="Bad row",
            current_url="https://docs.example.com/",
            action="nonexistent_action",
            reason="Bad",
            expected_result="None",
        ),
    ]

    split_dir = tmp_path / "splits"
    manifest = DatasetPreprocessor.prepare_splits(raw, split_dir, dataset_version="test_v1")
    assert manifest.duplicates_removed == 1
    assert manifest.malformed_removed == 1
    assert manifest.secrets_redacted_count >= 1
    assert manifest.accepted_count == 4
    # Zero task leakage across splits
    assert set(manifest.train_tasks).isdisjoint(set(manifest.val_tasks))
    assert set(manifest.train_tasks).isdisjoint(set(manifest.test_tasks))
    assert set(manifest.val_tasks).isdisjoint(set(manifest.test_tasks))

    # Secrets must not appear anywhere in written JSONL files
    for split_name in ("train", "val", "test"):
        txt = (split_dir / f"{split_name}.jsonl").read_text(encoding="utf-8")
        assert "sk-test-1234567890abcdef" not in txt
        assert "MySecretPassword9" not in txt
        assert "supersecrettoken999" not in txt
        val_check = ModelOptimizationEvaluator.validate_split_jsonl(split_dir / f"{split_name}.jsonl")
        assert val_check["validity_rate"] == (1.0 if val_check["total"] > 0 else 0.0)


@pytest.mark.asyncio
async def test_phase7_evaluator_and_finetuning_gate_on_live_db():
    await init_db()
    collector = TrajectoryCollector()
    collected = await collector.collect(limit_tasks=20)
    # Real repo DB may have historical tasks; collector handles empty or populated cleanly
    assert isinstance(collected, list)

    hw = await HardwareProfiler.profile(ollama_base="http://127.0.0.1:19999")
    heuristic = LocalHeuristicProvider()
    report = await ModelOptimizationEvaluator.evaluate_provider(heuristic, "local_heuristic_baseline")
    assert report.cases_total == 6
    assert report.schema_validity_rate == 1.0

    gate = ModelOptimizationEvaluator.decide_finetuning_gate(
        baseline=report,
        hardware=hw,
        dataset_count=len(collected),
    )
    # Must never trigger unverified local fine-tuning below 100 examples / on unreachable training stack
    assert gate.should_finetune_locally is False
    assert len(gate.reasons) >= 1
