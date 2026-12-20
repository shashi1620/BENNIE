import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'backend'))

# Force reload
import importlib
import backend.planning.cortex as cortex_module
importlib.reload(cortex_module)

from backend.planning.cortex import CortexPlanner

async def test():
    planner = CortexPlanner()
    understanding = await planner.understand_and_plan(
        "Calculate the total cost of 5 notebooks priced at ₹40 each and 3 pens priced at ₹10 each. Show the calculation and final amount.",
        target_url=None,
        memory_context=[],
        clarification_history=[]
    )
    print('Intent:', understanding.intent_type)
    print('Required tools:', understanding.required_tools)
    print('Expected deliverables:', understanding.expected_deliverables)
    print('Subtasks:')
    for st in understanding.subtasks:
        print(f'  - {st.description} | tools: {st.required_tools}')

asyncio.run(test())