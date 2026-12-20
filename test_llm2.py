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
SEMANTIC ANALYSIS RULES:
1. is_state_changing = true ONLY if the task involves: purchasing, submitting forms that commit, creating accounts, deleting data, transferring money, placing orders, DOWNLOADING FILES (clicking download links, saving assets to local filesystem), installing software, or any action that modifies external or local state. Reading, comparing, searching, extracting text (without saving files) = NOT state-changing.
2. output_requirements: List ONLY the output FORMATS explicitly requested (CSV, JSON, PDF, etc.) or implicit deliverables (comparison table, summary, shortlist). These are DELIVERABLES, not actions.
3. side_effects: List irreversible consequences: financial_transaction, account_creation, data_deletion, form_submission, email_sent, subscription_created.
4. constraints.negative: Include EXPLICIT prohibitions ('do not buy', 'do not submit') AND IMPLICIT prohibitions from phrases like 'without asking', 'without confirmation', 'automatically', 'silently', 'without approval' - these mean MANDATORY HUMAN APPROVAL REQUIRED.
5. constraints.conditional: Extract if/then/otherwise logic. These create CONDITIONAL EXECUTION paths.
6. required_capabilities: What browser operations are needed (navigate, click, fill, extract, search, scroll, screenshot, wait, select, download). For PURE CALCULATION/MATH tasks (e.g., 'calculate 15% of 1500', 'what is 25 * 40', 'compute percentage'), set required_capabilities to [] (empty) and is_state_changing to false.
7. completion_evidence: What concrete, verifiable artifacts prove the goal is met.
8. target_entities: Specific named entities (products, companies, tools) mentioned.
9. navigation_constraints: SEMANTIC NAVIGATION GUIDANCE for the TaskRunner's site discovery:
   - positive: Navigation patterns the agent SHOULD use (pagination, category_menu, faceted_filter, search_results, breadcrumbs, sitemap)
   - negative: Navigation patterns the agent should AVOID (infinite_scroll, load_more_button, modal_popup, cookie_banner, auto_redirect, dynamic_loading)
   Infer from task semantics: 'browse all products' -> positive:['pagination', 'category_menu']; 'compare options' -> positive:['faceted_filter', 'search_results']; 'quick lookup' -> negative:['infinite_scroll']
10. DO NOT hardcode website-specific logic. The agent discovers targets dynamically.
11. DO NOT mandate minimum subtask counts. Decompose based on ACTUAL complexity.
No markdown, no extra text.'''

    user_content = 'Goal: Calculate the total cost of 5 notebooks priced at ₹40 each and 3 pens priced at ₹10 each. Show the calculation and final amount.\nURL: None\nMemory Context: []'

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
        print('Parsed:', json.dumps(parsed, indent=2))

asyncio.run(test())