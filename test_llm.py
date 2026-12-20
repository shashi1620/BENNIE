import asyncio
import httpx
import json
import re

async def test():
    system_prompt = '''You are a semantic task analyzer for a web agent. Analyze the user's goal and return a structured understanding of WHAT needs to be done, not HOW.
Output ONLY JSON with this schema:
{
  "user_goal": "concise description of what user wants to achieve",
  "required_capabilities": ["navigate", "extract_text", "click", "fill_form", "search"],
  "output_requirements": ["summary", "CSV", "JSON", "PDF", "comparison_table"],
  "is_state_changing": false,
  "side_effects": ["financial_transaction", "account_creation", "data_deletion", "form_submission"],
  "constraints": {
    "positive": ["must compare 3 options", "must stay under $500"],
    "negative": ["do not purchase", "do not submit", "do not delete"],
    "conditional": ["if price > 100 then skip", "only if in stock"]
  },
  "dependencies": ["need search results first", "need login before checkout"],
  "completion_evidence": ["extracted price data", "comparison table generated", "CSV file created"],
  "navigation_constraints": {
    "positive": ["pagination", "category_menu", "faceted_filter", "search_results"],
    "negative": ["infinite_scroll", "load_more_button", "modal_popup", "cookie_banner"]
  }
}
No markdown, no extra text.'''

    user_content = 'Goal: Calculate the total cost of 5 notebooks priced at ₹40 each and 3 pens priced at ₹10 each. Show the calculation and final amount.\nURL: None'

    payload = {
        'model': 'qwen2.5:3b',
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ],
        'stream': False,
        'options': {'temperature': 0.1, 'num_predict': 1024},
        'format': 'json'
    }

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post('http://127.0.0.1:11434/api/chat', json=payload)
        resp.raise_for_status()
        data = resp.json()
        raw_text = data.get('message', {}).get('content', '').strip()
        print('Raw text:', raw_text)

        cleaned = re.sub(r'^```(?:json)?\s*', '', raw_text)
        cleaned = re.sub(r'\s*```$', '', cleaned).strip()
        print('Cleaned:', cleaned)

        parsed = json.loads(cleaned)
        print('Parsed type:', type(parsed))
        print('Parsed:', parsed)

        # Test _semantic_analysis_to_understanding
        from backend.planning.cortex import CortexPlanner
        planner = CortexPlanner()
        understanding = planner._semantic_analysis_to_understanding(parsed, 'Calculate the total cost of 5 notebooks priced at ₹40 each and 3 pens priced at ₹10 each. Show the calculation and final amount.', None)
        print('Understanding intent:', understanding.intent_type)
        print('Understanding subtasks:', [(st.description, st.required_tools) for st in understanding.subtasks])

asyncio.run(test())