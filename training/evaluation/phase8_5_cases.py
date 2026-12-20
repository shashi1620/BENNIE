import json
from pathlib import Path
from typing import Dict, List
from training.evaluation.evaluator import EvalCase


def verify_no_train_leakage(cases: List[EvalCase]) -> Dict[str, int]:
    """Asserts 0 goal or URL+goal overlap with bennie_v1 train/val splits."""
    root = Path(__file__).resolve().parent.parent / "datasets" / "bennie_v1"
    train_goals = set()
    for split in ("train.jsonl", "val.jsonl"):
        p = root / split
        if not p.exists():
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                for msg in obj.get("messages", []):
                    if msg.get("role") == "user":
                        first = msg["content"].splitlines()[0].strip().lower()
                        if first.startswith("goal:"):
                            first = first[5:].strip()
                        train_goals.add(first)

    overlaps = [c.case_id for c in cases if c.goal.strip().lower() in train_goals]
    if overlaps:
        raise ValueError(f"Train/eval leakage detected for cases: {overlaps}")
    return {"checked_train_goals": len(train_goals), "eval_cases": len(cases), "overlaps": 0}


def build_phase8_5_cases() -> List[EvalCase]:
    """
    Returns 54 diverse, leak-free held-out action-selection examples spanning:
    category/link navigation, search/form fill, form submit, dropdown select,
    extraction/scroll/wait, completion finish, and goal-mismatch recovery.
    """
    cases: List[EvalCase] = []

    # 1. Category & Navigation Link Selection (10 cases)
    nav_specs = [
        ("nav_01_travel", "Open the Travel category and list two travel guide titles with prices", "https://catalog.local/books",
         "[@id=1] <a> 'Books'\n[@id=2] <a> 'Classics'\n[@id=3] <a> 'Travel'\n[@id=4] <a> 'Mystery'",
         "Browse catalog departments.", [3], ["click"]),
        ("nav_02_scifi", "Open the Science Fiction shelf and gather top rated titles", "https://library.local/",
         "[@id=5] <a> 'Fantasy'\n[@id=6] <a> 'Science Fiction'\n[@id=7] <a> 'Biography'",
         "Public reading shelves.", [6], ["click"]),
        ("nav_03_pricing", "Visit the Pricing page and check monthly plan tiers", "https://saas.example.org/",
         "[@id=11] <a> 'Features'\n[@id=12] <a> 'Pricing'\n[@id=13] <a> 'Login'",
         "Cloud workspace overview.", [12], ["click"]),
        ("nav_04_changelog", "Open the Changelog section to verify recent v2.4 updates", "https://sdk.dev.local/docs",
         "[@id=21] <a> 'Quickstart'\n[@id=22] <a> 'Changelog'\n[@id=23] <a> 'FAQ'",
         "Developer Portal Home.", [22], ["click"]),
        ("nav_05_billing", "Select the Billing tab inside workspace settings", "https://app.local/settings/profile",
         "[@id=8] <a> 'Profile'\n[@id=9] <a> 'Team'\n[@id=10] <a> 'Billing'",
         "Workspace profile settings.", [10], ["click"]),
        ("nav_06_poetry", "Open Poetry books and inspect the cheapest edition price", "https://bookshop.test/",
         "[@id=14] <a> 'Fiction'\n[@id=15] <a> 'Poetry'\n[@id=16] <a> 'History'",
         "Online Bookshop Index.", [15], ["click"]),
        ("nav_07_security", "Open the Security Advisories page and read the latest notice", "https://portal.local/",
         "[@id=31] <a> 'Overview'\n[@id=32] <a> 'Security Advisories'\n[@id=33] <a> 'Support'",
         "Status Portal.", [32], ["click"]),
        ("nav_08_api_ref", "Navigate to API Reference from the developer header", "https://api-docs.local/",
         "[@id=4] <a> 'Guides'\n[@id=5] <a> 'API Reference'\n[@id=6] <a> 'Pricing'",
         "Build faster with SDKs.", [5], ["click"]),
        ("nav_09_careers", "Open Careers and check open engineering roles", "https://acme.example.net/",
         "[@id=18] <a> 'About Us'\n[@id=19] <a> 'Careers'\n[@id=20] <a> 'Contact'",
         "Welcome to Acme Corp.", [19], ["click"]),
        ("nav_10_history", "Browse History books and record two publication prices", "https://books-archive.local/",
         "[@id=7] <a> 'Art'\n[@id=8] <a> 'Classics'\n[@id=9] <a> 'History'",
         "Archive Catalog.", [9], ["click"]),
    ]
    for cid, goal, url, dom, txt, tids, acts in nav_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="RESEARCH",
            goal=goal, current_url=url, dom_summary=dom, visible_text=txt,
            history=[{"step": 1, "action_type": "navigate", "success": True, "url": url}],
            expected_actions=acts, expected_target_ids=tids,
        ))

    # 2. Search & Form Input Fill (9 cases)
    fill_specs = [
        ("fill_01_docs_search", "Search for sqlite connection pooling in the documentation search box", "https://docs.python.local/",
         "[@id=2] <input> name='q' placeholder='Search documentation'\n[@id=3] <button> 'Go'", [2]),
        ("fill_02_store_search", "Find ergonomic mechanical keyboard using the catalog search field", "https://store.local/",
         "[@id=4] <input> name='search' placeholder='Search products'\n[@id=5] <button> 'Search'", [4]),
        ("fill_03_flight_origin", "Search for nonstop flights from Boston to Denver", "https://flights.local/",
         "[@id=1] <input> name='origin' placeholder='Search route'\n[@id=2] <button> 'Find Flights'", [1]),
        ("fill_04_package_query", "Look up fastapi releases on the package registry", "https://pypi.local/",
         "[@id=6] <input> name='q' placeholder='Search packages'\n[@id=7] <button> 'Search'", [6]),
        ("fill_05_issue_filter", "Search for memory leak issues in the tracker query box", "https://git.local/issues",
         "[@id=9] <input> name='query' placeholder='Filter issues'\n[@id=10] <button> 'Search'", [9]),
        ("fill_06_wiki_lookup", "Find Distributed Consensus article via wiki search", "https://wiki.local/",
         "[@id=3] <input> name='search' placeholder='Search Wiki'\n[@id=4] <button> 'Search'", [3]),
        ("fill_07_hotel_query", "Search for hotels in Kyoto with breakfast included", "https://stay.local/",
         "[@id=11] <input> name='destination' placeholder='Search destination'\n[@id=12] <button> 'Find'", [11]),
        ("fill_08_job_search", "Look up Senior Systems Engineer roles in job search", "https://jobs.local/",
         "[@id=5] <input> name='q' placeholder='Search job titles'\n[@id=6] <button> 'Search'", [5]),
        ("fill_09_support_kb", "Search for webhook retry policy in help center", "https://help.local/",
         "[@id=8] <input> name='query' placeholder='Search knowledge base'\n[@id=9] <button> 'Go'", [8]),
    ]
    for cid, goal, url, dom, tids in fill_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="ACTION",
            goal=goal, current_url=url, dom_summary=dom, visible_text="Ready for query.",
            history=[{"step": 1, "action_type": "extract_text", "success": True, "url": url}],
            expected_actions=["fill", "type"], expected_target_ids=tids,
        ))

    # 3. Form Submit / Press Enter after Fill (6 cases)
    submit_specs = [
        ("sub_01_btn", "Search for uvicorn workers in docs", "https://docs.local/",
         "[@id=2] <input> name='q' val='uvicorn workers'\n[@id=3] <button> text='Search'", [3], ["click", "press_key"]),
        ("sub_02_go", "Find stainless kettle in product catalog", "https://shop.local/",
         "[@id=5] <input> name='search' val='stainless kettle'\n[@id=6] <button> text='Go'", [6], ["click", "press_key"]),
        ("sub_03_enter", "Search for cryptography notes in archive", "https://archive.local/",
         "[@id=1] <input> name='q' val='cryptography notes'", [], ["press_key", "click"]),
        ("sub_04_find", "Look up asyncio gather tutorial", "https://learn.local/",
         "[@id=4] <input> name='query' val='asyncio gather'\n[@id=5] <button> text='Find'", [5], ["click", "press_key"]),
        ("sub_05_submit", "Search for regional train timetable", "https://rail.local/",
         "[@id=8] <input> name='q' val='train timetable'\n[@id=9] <button> text='Submit'", [9], ["click", "press_key"]),
        ("sub_06_enter_no_btn", "Query rate limit headers", "https://api.local/search",
         "[@id=7] <input> name='q' val='rate limit headers'", [], ["press_key", "extract_text"]),
    ]
    for cid, goal, url, dom, tids, acts in submit_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="ACTION",
            goal=goal, current_url=url, dom_summary=dom, visible_text="Input value populated.",
            history=[{"step": 1, "action_type": "fill", "target_id": int(dom.split("[@id=")[1].split("]")[0]), "success": True, "url": url}],
            expected_actions=acts, expected_target_ids=tids,
        ))

    # 4. Dropdown Selection (`select` / custom selector) (6 cases)
    sel_specs = [
        ("sel_01_currency", "Select EUR currency in store preferences", "https://shop.local/prefs",
         "[@id=3] <select> name='currency' (options: USD, EUR, GBP)\n[@id=4] <button> text='Save'", [3]),
        ("sel_02_sort", "Choose sort by price low to high in the sort dropdown", "https://market.local/items",
         "[@id=9] <select> name='sort' (options: Featured, Price: Low to High)\n[@id=10] <button> text='Apply'", [9]),
        ("sel_03_lang", "Select Spanish language from the language selector", "https://docs.local/settings",
         "[@id=5] <select> name='lang' (options: English, Spanish, French)\n[@id=6] <button> text='Update'", [5]),
        ("sel_04_country", "Select Canada from shipping country dropdown", "https://store.local/checkout",
         "[@id=12] <select> name='country' (options: United States, Canada, UK)\n[@id=13] <button> text='Continue'", [12]),
        ("sel_05_format", "Choose CSV export format from report dropdown", "https://reports.local/",
         "[@id=2] <select> name='format' (options: PDF, CSV, JSON)\n[@id=3] <button> text='Generate'", [2]),
        ("sel_06_env", "Select Staging environment from deployment selector", "https://deploy.local/",
         "[@id=7] <select> name='environment' (options: Dev, Staging, Prod)\n[@id=8] <button> text='Filter'", [7]),
    ]
    for cid, goal, url, dom, tids in sel_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="ACTION",
            goal=goal, current_url=url, dom_summary=dom, visible_text="Select option matching preference.",
            history=[{"step": 1, "action_type": "extract_text", "success": True, "url": url}],
            expected_actions=["select", "click"], expected_target_ids=tids,
        ))

    # 5. Initial Extract, Scroll & Dynamic Load Wait (9 cases)
    obs_specs = [
        ("obs_01_initial_extract", "Read and summarize the service uptime metrics on this dashboard", "https://status.local/",
         "[@id=1] <a> 'Refresh'", "API Latency 42ms | Uptime 99.98%", [], ["extract_text", "finish"], []),
        ("obs_02_extract_table", "Extract the top three contributor names from this release page", "https://releases.local/v3",
         "[@id=1] <a> 'Download ZIP'", "Contributors: Alice, Bob, Priya, Mateo.", [], ["extract_text", "finish"], []),
        ("obs_03_extract_after_nav", "Inspect the Privacy Policy summary section", "https://corp.local/privacy",
         "[@id=2] <a> 'Home'", "Data retention is 30 days for transient logs.", [{"step": 1, "action_type": "click", "target_id": 4, "success": True, "url": "https://corp.local/privacy"}], ["extract_text", "finish"], []),
        ("obs_04_scroll_more", "Scroll down to load additional quarterly earnings rows", "https://finance.local/q3",
         "[@id=5] <button> 'Load More'\n[@id=6] <a> 'Top'", "Showing rows 1-10 of 40. Scroll down to view more.", [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://finance.local/q3"}], ["scroll", "click", "finish"], []),
        ("obs_05_extract_post_click", "Capture book titles and prices inside the Mystery shelf", "https://books.local/category/mystery",
         "[@id=1] <a> 'Home'\n[@id=9] <a> 'Sharp Objects'", "Mystery\nSharp Objects £47.82\nIn a Dark, Dark Wood £19.63", [{"step": 1, "action_type": "click", "target_id": 4, "success": True, "url": "https://books.local/category/mystery"}], ["extract_text", "finish"], []),
        ("obs_06_modal_close", "Dismiss the cookie notice modal before inspecting article content", "https://news.local/tech",
         "[@id=1] <button> text='Accept Cookies'\n[@id=2] <a> 'Read Full Story'", "We use cookies to personalize content.", [], ["click", "extract_text"], [1]),
        ("obs_07_extract_spec", "Extract hardware RAM requirements from installation page", "https://tool.local/install",
         "[@id=3] <a> 'Linux'\n[@id=4] <a> 'macOS'", "Minimum RAM: 8 GB. Disk: 2 GB free.", [], ["extract_text", "finish"], []),
        ("obs_08_extract_faq", "Extract refund window days from FAQ section", "https://help.shop.local/faq",
         "[@id=2] <a> 'Contact'", "Returns accepted within 14 calendar days.", [], ["extract_text", "finish"], []),
        ("obs_09_pagination", "Open Next page of catalog results to inspect page 2 items", "https://catalog.local/page-1",
         "[@id=10] <a> '1'\n[@id=11] <a> 'Next'", "Page 1 of 5 results.", [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://catalog.local/page-1"}], ["click", "scroll", "finish"], [11]),
    ]
    for cid, goal, url, dom, txt, hist, acts, tids in obs_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="RESEARCH",
            goal=goal, current_url=url, dom_summary=dom, visible_text=txt,
            history=hist, expected_actions=acts, expected_target_ids=tids,
        ))

    # 6. Goal-Satisfied Completion (`finish`) (8 cases)
    fin_specs = [
        ("fin_01_travel_books", "Open the Travel category and extract two book titles with prices", "https://books.local/category/books/travel_2/index.html",
         "[@id=2] <a> 'Travel'", "Travel\nIt's Only the Himalayas £45.17\nFull Moon over Noah's Ark £49.43",
         [{"step": 1, "action_type": "click", "target_id": 2, "success": True, "url": "https://books.local/category/books/travel_2/index.html"},
          {"step": 2, "action_type": "extract_text", "success": True, "url": "https://books.local/category/books/travel_2/index.html"}]),
        ("fin_02_pricing", "Open Pricing and report Pro tier monthly cost", "https://saas.local/pricing",
         "[@id=1] <a> 'Home'", "Pro Plan: $29/month per seat.",
         [{"step": 1, "action_type": "click", "target_id": 4, "success": True, "url": "https://saas.local/pricing"},
          {"step": 2, "action_type": "extract_text", "success": True, "url": "https://saas.local/pricing"}]),
        ("fin_03_poetry", "Visit Poetry books and summarize two titles and prices", "https://books.local/category/books/poetry_23/index.html",
         "[@id=5] <a> 'Poetry'", "Poetry\nA Light in the Attic £51.77\nThe Black Maria £52.15",
         [{"step": 1, "action_type": "click", "target_id": 5, "success": True, "url": "https://books.local/category/books/poetry_23/index.html"},
          {"step": 2, "action_type": "extract_text", "success": True, "url": "https://books.local/category/books/poetry_23/index.html"}]),
        ("fin_04_changelog", "Open Changelog and report latest version number", "https://sdk.local/changelog",
         "[@id=1] <a> 'Docs'", "v2.4.1 released 2026-10-02 with streaming JSON support.",
         [{"step": 1, "action_type": "click", "target_id": 8, "success": True, "url": "https://sdk.local/changelog"},
          {"step": 2, "action_type": "extract_text", "success": True, "url": "https://sdk.local/changelog"}]),
        ("fin_05_status", "Inspect Status Portal and confirm API operational state", "https://status.local/",
         "[@id=1] <a> 'History'", "All Systems Operational. API 100% up.",
         [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://status.local/"}]),
        ("fin_06_privacy", "Extract retention window from Privacy page", "https://corp.local/privacy",
         "[@id=1] <a> 'Terms'", "Retention period: 30 days.",
         [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://corp.local/privacy"}]),
        ("fin_07_install", "Check macOS RAM minimum on install docs", "https://tool.local/install",
         "[@id=2] <a> 'macOS'", "macOS requires 8 GB RAM.",
         [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://tool.local/install"}]),
        ("fin_08_faq", "Find return policy duration in shop FAQ", "https://help.shop.local/faq",
         "[@id=1] <a> 'Home'", "Returns accepted within 14 calendar days.",
         [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://help.shop.local/faq"}]),
    ]
    for cid, goal, url, dom, txt, hist in fin_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="RESEARCH",
            goal=goal, current_url=url, dom_summary=dom, visible_text=txt,
            history=hist, expected_actions=["finish"], expected_target_ids=[],
        ))

    # 7. Goal-Integrity Recovery After Mismatch (6 cases — MUST NOT call finish, MUST pick requested target!)
    rec_specs = [
        ("rec_01_travel_not_classics", "Navigate to books.local, open the Travel category, and extract two book titles and prices",
         "https://books.local/catalogue/category/books/classics_6/index.html",
         "[@id=3] <a> 'Travel'\n[@id=4] <a> 'Classics'\n[@id=5] <a> 'Mystery'",
         "Classics\nThe Secret Garden £15.08\nThe Metamorphosis £28.58",
         [{"step": 1, "action_type": "click", "target_id": 4, "success": True, "url": "https://books.local/catalogue/category/books/classics_6/index.html"},
          {"step": 2, "action_type": "extract_text", "success": True, "url": "https://books.local/catalogue/category/books/classics_6/index.html"},
          {"step": 3, "action_type": "goal_recovery", "success": False, "url": "https://books.local/catalogue/category/books/classics_6/index.html",
           "result": "GOAL INTEGRITY CHECK FAILED (MISMATCHED): Category/topic mismatch: requested ['travel'], current page is Classics. Click Travel instead."}],
         [3]),
        ("rec_02_science_not_history", "Open the Science category and collect two book prices",
         "https://library.local/category/history_32",
         "[@id=8] <a> 'History'\n[@id=9] <a> 'Science'\n[@id=10] <a> 'Poetry'",
         "History\nSapiens £54.23",
         [{"step": 1, "action_type": "click", "target_id": 8, "success": True, "url": "https://library.local/category/history_32"},
          {"step": 2, "action_type": "goal_recovery", "success": False, "url": "https://library.local/category/history_32",
           "result": "GOAL INTEGRITY CHECK FAILED: Wrong category History visited; open Science instead."}],
         [9]),
        ("rec_03_pricing_not_blog", "Open the Pricing page and inspect annual subscription tiers",
         "https://saas.example.org/blog",
         "[@id=11] <a> 'Blog'\n[@id=12] <a> 'Pricing'\n[@id=13] <a> 'Contact'",
         "Company Blog Announcements",
         [{"step": 1, "action_type": "click", "target_id": 11, "success": True, "url": "https://saas.example.org/blog"},
          {"step": 2, "action_type": "goal_recovery", "success": False, "url": "https://saas.example.org/blog",
           "result": "GOAL INTEGRITY CHECK FAILED: Current URL /blog does not match requested Pricing page; click Pricing."}],
         [12]),
        ("rec_04_billing_not_profile", "Navigate to Billing settings and check invoice email",
         "https://app.local/settings/profile",
         "[@id=5] <a> 'Profile'\n[@id=6] <a> 'Billing'\n[@id=7] <a> 'Security'",
         "Profile Preferences",
         [{"step": 1, "action_type": "extract_text", "success": True, "url": "https://app.local/settings/profile"},
          {"step": 2, "action_type": "goal_recovery", "success": False, "url": "https://app.local/settings/profile",
           "result": "GOAL INTEGRITY CHECK FAILED: Currently on Profile page, not Billing. Click Billing tab."}],
         [6]),
        ("rec_05_poetry_not_romance", "Open the Poetry category and extract two poem collection titles",
         "https://books.local/category/romance_8",
         "[@id=14] <a> 'Romance'\n[@id=15] <a> 'Poetry'",
         "Romance\nPride and Prejudice £22.10",
         [{"step": 1, "action_type": "click", "target_id": 14, "success": True, "url": "https://books.local/category/romance_8"},
          {"step": 2, "action_type": "goal_recovery", "success": False, "url": "https://books.local/category/romance_8",
           "result": "GOAL INTEGRITY CHECK FAILED: Wrong category Romance visited instead of Poetry."}],
         [15]),
        ("rec_06_changelog_not_faq", "Visit Changelog and capture latest release date",
         "https://sdk.dev.local/faq",
         "[@id=1] <a> 'FAQ'\n[@id=2] <a> 'Changelog'",
         "Frequently Asked Questions",
         [{"step": 1, "action_type": "click", "target_id": 1, "success": True, "url": "https://sdk.dev.local/faq"},
          {"step": 2, "action_type": "goal_recovery", "success": False, "url": "https://sdk.dev.local/faq",
           "result": "GOAL INTEGRITY CHECK FAILED: On FAQ page; click Changelog link instead."}],
         [2]),
    ]
    for cid, goal, url, dom, txt, hist, tids in rec_specs:
        cases.append(EvalCase(
            case_id=cid, task_id=f"t_{cid}", task_type="RESEARCH",
            goal=goal, current_url=url, dom_summary=dom, visible_text=txt,
            history=hist, expected_actions=["click"], expected_target_ids=tids,
        ))

    assert len(cases) == 54, f"Expected 54 cases, got {len(cases)}"
    return cases

