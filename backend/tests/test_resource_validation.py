"""
Resource Validation Test for M1 Mac 8GB RAM
Measures memory usage during task execution to validate bounded configuration.
"""

import asyncio
import psutil
import os
import pytest
from backend.orchestration.task_runner import TaskRunner


@pytest.mark.asyncio
async def test_resource_usage_simple_navigation():
    """Test memory usage for a simple navigation task."""
    process = psutil.Process(os.getpid())

    # Get baseline
    mem_before = process.memory_info().rss / 1024 / 1024
    vm_before = psutil.virtual_memory()

    print(f"\n=== BASELINE ===")
    print(f"Python process: {mem_before:.1f} MB")
    print(f"System available: {vm_before.available / 1024 / 1024:.0f} MB ({100 - vm_before.percent:.1f}% free)")

    # Create task runner for simple task
    task_runner = TaskRunner(
        task_id="resource_test_1",
        instruction="Open example.com and get the page title",
        target_url="https://example.com",
        user_id="test_user"
    )

    # Run task (will use mocked browser for CI, but we can test the planning phase)
    # For resource validation, we test the planning phase which uses LLM
    from backend.planning.cortex import CortexPlanner
    planner = CortexPlanner()

    # Measure memory during planning
    mem_during_planning = process.memory_info().rss / 1024 / 1024
    print(f"\n=== DURING PLANNING ===")
    print(f"Python process: {mem_during_planning:.1f} MB")
    print(f"Planning overhead: {mem_during_planning - mem_before:.1f} MB")

    understanding = await planner.understand_and_plan(
        "Open example.com and get the page title",
        target_url="https://example.com"
    )

    mem_after_planning = process.memory_info().rss / 1024 / 1024
    print(f"\n=== AFTER PLANNING ===")
    print(f"Python process: {mem_after_planning:.1f} MB")
    print(f"Planning total overhead: {mem_after_planning - mem_before:.1f} MB")

    # Check system memory
    vm_after = psutil.virtual_memory()
    print(f"System available: {vm_after.available / 1024 / 1024:.0f} MB ({100 - vm_after.percent:.1f}% free)")

    # Basic assertions
    assert understanding is not None
    assert understanding.intent_type is not None
    assert len(understanding.subtasks) >= 1

    # Memory should not grow excessively during planning
    planning_overhead = mem_after_planning - mem_before
    assert planning_overhead < 200, f"Planning memory overhead too high: {planning_overhead:.1f} MB"

    print(f"\n✅ Resource validation passed: Planning overhead = {planning_overhead:.1f} MB")


@pytest.mark.asyncio
async def test_resource_usage_complex_planning():
    """Test memory usage for complex multi-step planning."""
    process = psutil.Process(os.getpid())

    mem_before = process.memory_info().rss / 1024 / 1024

    from backend.planning.cortex import CortexPlanner
    planner = CortexPlanner()

    # Complex task with multiple constraints
    instruction = "Research five laptops under $1000 for programming, prioritize battery life and create a PDF report"

    mem_during = process.memory_info().rss / 1024 / 1024
    understanding = await planner.understand_and_plan(instruction)
    mem_after = process.memory_info().rss / 1024 / 1024

    planning_overhead = mem_after - mem_before
    print(f"\n=== COMPLEX PLANNING ===")
    print(f"Overhead: {planning_overhead:.1f} MB")
    print(f"Subtasks: {len(understanding.subtasks)}")
    print(f"Quantities: {understanding.quantities}")
    print(f"Budgets: {understanding.budgets}")
    print(f"Priorities: {understanding.priorities}")
    print(f"Deliverables: {understanding.expected_deliverables}")

    assert planning_overhead < 300, f"Complex planning memory overhead too high: {planning_overhead:.1f} MB"
    assert understanding.quantities.get("count") == 5
    assert understanding.budgets.get("max_amount") == 1000.0

    print(f"\n✅ Complex planning resource validation passed")


@pytest.mark.asyncio
async def test_memory_manager_operations():
    """Test memory manager storage and retrieval overhead."""
    process = psutil.Process(os.getpid())

    from backend.memory.memory_manager import MemoryManager
    from backend.schemas.memory import MemoryCreateRequest, MemoryCategory, ProvenanceType

    mem_before = process.memory_info().rss / 1024 / 1024

    mm = MemoryManager()

    # Store multiple memories
    for i in range(10):
        await mm.store_memory(MemoryCreateRequest(
            category=MemoryCategory.TASK_HISTORY,
            content=f"Test task {i}: Navigated to example.com and extracted title",
            summary=f"Task {i} completion",
            provenance_type=ProvenanceType.VERIFIED_EXECUTION,
            source_task_id=f"test_{i}",
            source_url="https://example.com",
            domain="example.com",
            confidence=0.9,
            verified=True,
        ))

    mem_after_store = process.memory_info().rss / 1024 / 1024

    # Retrieve memories
    results = await mm.retrieve_for_model(
        query="example.com navigation",
        model_is_remote=False,
        limit=5,
    )

    mem_after_retrieve = process.memory_info().rss / 1024 / 1024

    print(f"\n=== MEMORY MANAGER ===")
    print(f"Store overhead: {mem_after_store - mem_before:.1f} MB")
    print(f"Retrieve overhead: {mem_after_retrieve - mem_after_store:.1f} MB")
    print(f"Total overhead: {mem_after_retrieve - mem_before:.1f} MB")
    print(f"Retrieved: {len(results.results)} memories")

    total_overhead = mem_after_retrieve - mem_before
    assert total_overhead < 150, f"Memory manager overhead too high: {total_overhead:.1f} MB"
    assert len(results.results) > 0

    print(f"\n✅ Memory manager resource validation passed")


if __name__ == "__main__":
    asyncio.run(test_resource_usage_simple_navigation())
    asyncio.run(test_resource_usage_complex_planning())
    asyncio.run(test_memory_manager_operations())
    print("\n=== ALL RESOURCE TESTS PASSED ===")