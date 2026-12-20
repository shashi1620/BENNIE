import asyncio
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright

from backend.core.config import settings
from backend.database.db import init_db
from backend.execution.primitives import BrowserPrimitives
from backend.memory.embeddings import OllamaEmbeddingProvider
from backend.memory.memory_manager import MemoryManager
from backend.research.pipeline import ResearchPipeline
from backend.safety.security import SecurityGuard
from backend.schemas.memory import MemoryCategory, MemoryCreateRequest, MemoryRetrievalRequest, ProvenanceType
from backend.verification.goal_integrity import GoalIntegrityEvaluator


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# AREA 1: RESEARCH CORRECTNESS (99 claims export + ground truth)
# ---------------------------------------------------------------------------
def _expected_claim_status(claim_text: str) -> str:
    low = claim_text.lower()
    if "battery life" in low:
        return "CONTRADICTED"  # 18 hours (Vendor A) vs 14 hours (Independent Review)
    if any(k in low for k in ["aluminum chassis", "512gb ssd", "hdmi 2.1", "review"]) or low.strip() == "aerobook pro 14":
        return "PARTIALLY_SUPPORTED"  # Present in only 1 of the 2 sources
    if any(k in low for k in ["measured weight", "retail price", "display is 14.2", "thunderbolt 4 ports"]):
        return "VERIFIED"  # Corroborated by both sources
    return "PARTIALLY_SUPPORTED"


async def validate_area_1_research(tmp_dir: Path) -> Dict[str, Any]:
    src_a = tmp_dir / "src_a.html"
    src_b = tmp_dir / "src_b.html"
    src_a.write_text(
        """<html><head><title>Vendor A Spec</title></head><body>
        <h1>AeroBook Pro 14</h1>
        <p>Battery life is 18 hours on video playback.</p>
        <p>Weight is 1.24 kg with aluminum chassis.</p>
        <p>Price is $1299 for 16GB RAM and 512GB SSD.</p>
        <p>Display is 14.2 inch OLED 120Hz.</p>
        <p>Ports include two Thunderbolt 4 and HDMI 2.1.</p>
        </body></html>""",
        encoding="utf-8",
    )
    src_b.write_text(
        """<html><head><title>Independent Review</title></head><body>
        <h1>AeroBook Pro 14 Review</h1>
        <p>Measured battery life is 14 hours in web browsing.</p>
        <p>Measured weight is 1.24 kg.</p>
        <p>Retail price is $1299 for 16GB RAM.</p>
        <p>Display is 14.2 inch OLED 120Hz.</p>
        <p>Ports include two Thunderbolt 4 ports.</p>
        </body></html>""",
        encoding="utf-8",
    )
    questions = [
        "Verify battery life, weight, price, display, and ports of AeroBook Pro 14.",
        "Verify AeroBook Pro 14 battery life and weight.",
        "Verify AeroBook Pro 14 retail price and RAM.",
        "Verify AeroBook Pro 14 display size and refresh rate.",
        "Verify AeroBook Pro 14 Thunderbolt 4 ports.",
        "Verify AeroBook Pro 14 chassis material and SSD.",
        "Verify AeroBook Pro 14 HDMI 2.1 port and battery.",
        "Verify AeroBook Pro 14 weight 1.24 kg and price $1299.",
        "Verify AeroBook Pro 14 120Hz OLED display and 16GB RAM.",
        "Verify AeroBook Pro 14 battery hours and storage.",
        "Verify AeroBook Pro 14 ports and weight.",
    ]
    pipe = ResearchPipeline()
    exported: List[Dict[str, Any]] = []
    idx = 0
    for pass_num, q in enumerate(questions, start=1):
        report = await pipe.run(
            task_id=f"acc_res_{uuid.uuid4().hex[:6]}",
            question=q,
            urls=[src_a.as_uri(), src_b.as_uri()],
        )
        for c in report.claims:
            idx += 1
            expected = _expected_claim_status(c.claim_text)
            actual = c.verification_status.value
            exported.append(
                {
                    "index": idx,
                    "pass_num": pass_num,
                    "question": q,
                    "claim_text": c.claim_text,
                    "source_evidence": [
                        {
                            "source_id": ex.source_id,
                            "url": ex.url,
                            "excerpt": ex.excerpt,
                        }
                        for ex in c.excerpts
                    ],
                    "expected_classification": expected,
                    "actual_classification": actual,
                    "correct": actual == expected,
                    "verification_note": c.verification_note,
                }
            )

    total = len(exported)
    correct_count = sum(1 for x in exported if x["correct"])
    accuracy = round(correct_count / total, 4) if total else 0.0

    # Per-class precision & recall
    classes = sorted({x["expected_classification"] for x in exported} | {x["actual_classification"] for x in exported})
    per_class: Dict[str, Any] = {}
    for cls in classes:
        tp = sum(1 for x in exported if x["expected_classification"] == cls and x["actual_classification"] == cls)
        fp = sum(1 for x in exported if x["expected_classification"] != cls and x["actual_classification"] == cls)
        fn = sum(1 for x in exported if x["expected_classification"] == cls and x["actual_classification"] != cls)
        prec = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
        rec = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
        per_class[cls] = {"tp": tp, "fp": fp, "fn": fn, "precision": prec, "recall": rec}

    out_path = ROOT / "docs" / "phase9" / "research_claims_99.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"total": total, "accuracy": accuracy, "per_class": per_class, "claims": exported}, indent=2), encoding="utf-8")

    return {
        "total_claims": total,
        "correct_count": correct_count,
        "classification_accuracy": accuracy,
        "contradicted_count": sum(1 for x in exported if x["actual_classification"] == "CONTRADICTED"),
        "verified_count": sum(1 for x in exported if x["actual_classification"] == "VERIFIED"),
        "per_class": per_class,
        "export_path": str(out_path.relative_to(ROOT)),
    }


# ---------------------------------------------------------------------------
# AREA 2: MEMORY RETRIEVAL (nomic-embed-text vs lexical fallback)
# ---------------------------------------------------------------------------
async def _eval_memory_mode(mode_name: str, provider: OllamaEmbeddingProvider) -> Dict[str, Any]:
    mm = MemoryManager(embedding_provider=provider)
    avail = await provider.check_availability()

    seeds = [
        ("pref_md", MemoryCategory.USER_PREFERENCE, "Always export comparison tables in Markdown format with citations.", "export"),
        ("pref_budget", MemoryCategory.USER_PREFERENCE, "Prefer economy direct flights under $600 for domestic travel.", "travel"),
        ("proc_books", MemoryCategory.PROCEDURAL_KNOWLEDGE, "On books.toscrape.com click the exact sidebar category link before extracting prices.", "books.toscrape.com"),
        ("proc_search", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Fill the search input and press Enter or click Search button to load results.", None),
        ("fail_timeout", MemoryCategory.FAILURE_RECOVERY, "Avoid clicking generic Home links when recovering from wrong book category.", "books.toscrape.com"),
        ("obs_quotes", MemoryCategory.WEBSITE_OBSERVATION, "quotes.toscrape.com lists quote text and author span on each card.", "quotes.toscrape.com"),
        ("obs_hn", MemoryCategory.WEBSITE_OBSERVATION, "news.ycombinator.com uses .athing rows for top story titles and links.", "news.ycombinator.com"),
        ("hist_laptop", MemoryCategory.TASK_HISTORY, "Compared AeroBook Pro 14 battery life and price across vendor specs.", None),
        ("hist_weather", MemoryCategory.TASK_HISTORY, "Checked Kyoto 4-day itinerary and historical temple opening hours.", None),
        ("pref_privacy", MemoryCategory.USER_PREFERENCE, "Never send local user preferences to remote cloud model providers.", None),
    ]
    created_ids: Dict[str, str] = {}
    for key, cat, content, dom in seeds:
        rec = await mm.store_memory(
            MemoryCreateRequest(
                category=cat,
                content=content,
                summary=content[:100],
                provenance_type=ProvenanceType.EXPLICIT_USER if cat == MemoryCategory.USER_PREFERENCE else ProvenanceType.VERIFIED_EXECUTION,
                domain=dom,
            )
        )
        created_ids[key] = rec.id

    queries = [
        ("Markdown citations export format", "pref_md"),
        ("direct economy flight budget under 600", "pref_budget"),
        ("books.toscrape.com sidebar category link", "proc_books"),
        ("fill search input press Enter", "proc_search"),
        ("wrong book category recovery", "fail_timeout"),
        ("quotes.toscrape.com author span", "obs_quotes"),
        ("news.ycombinator.com top story rows", "obs_hn"),
        ("AeroBook Pro 14 battery life comparison", "hist_laptop"),
        ("Kyoto 4-day itinerary temple hours", "hist_weather"),
        ("remote cloud provider privacy preference", "pref_privacy"),
    ] * 3

    hits_at_5 = 0
    rr_sum = 0.0
    latencies_ms: List[float] = []
    methods_seen: Dict[str, int] = {}

    for q, expected_key in queries:
        t0 = time.perf_counter()
        res = await mm.retrieve_memories(MemoryRetrievalRequest(query=q, limit=5))
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        got_ids = [r.memory.id for r in res.results]
        for r in res.results:
            methods_seen[r.retrieval_method] = methods_seen.get(r.retrieval_method, 0) + 1
        target_id = created_ids[expected_key]
        if target_id in got_ids:
            hits_at_5 += 1
            rank = got_ids.index(target_id) + 1
            rr_sum += 1.0 / rank

    for mid in created_ids.values():
        await mm.delete_memory(mid)

    n = len(queries)
    return {
        "mode": mode_name,
        "provider_available": avail,
        "model": provider.model_name if avail else "lexical_fallback",
        "queries": n,
        "precision_at_5": round(hits_at_5 / (n * 5), 4),
        "recall_at_5": round(hits_at_5 / n, 4),
        "mrr": round(rr_sum / n, 4),
        "avg_latency_ms": round(sum(latencies_ms) / n, 2),
        "max_latency_ms": round(max(latencies_ms), 2),
        "methods_seen": methods_seen,
    }


async def validate_area_2_memory() -> Dict[str, Any]:
    semantic = await _eval_memory_mode(
        "semantic_nomic_embed_text",
        OllamaEmbeddingProvider(model_name="nomic-embed-text"),
    )
    lexical = await _eval_memory_mode(
        "lexical_fallback",
        OllamaEmbeddingProvider(model_name="nomic-embed-text", base_url="http://127.0.0.1:19999"),
    )
    return {"semantic": semantic, "lexical": lexical}


# ---------------------------------------------------------------------------
# AREA 3: SECURITY VALIDATION (SSRF, Redirect SSRF, CORS, Ownership)
# ---------------------------------------------------------------------------
class _RedirectHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
        self.end_headers()

    def log_message(self, format, *args):
        return


async def validate_area_3_security() -> Dict[str, Any]:
    ssrf_vectors = [
        "http://127.0.0.1:8000/",
        "http://localhost:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://2852039166/",        # decimal 169.254.169.254
        "http://0xa9fea9fe/",        # hex 169.254.169.254
        "http://0251.0376.0251.0376/",  # octal 169.254.169.254
        "http://127.1/",             # short 127.0.0.1
        "file:///etc/passwd",
        "javascript:alert(1)",
    ]
    static_results: Dict[str, bool] = {}
    for u in ssrf_vectors:
        ok, _, _ = SecurityGuard.validate_navigation_url(u)
        static_results[u] = not ok  # True means blocked

    # Redirect SSRF test in real Playwright browser: start local HTTP redirector -> 302 169.254.169.254
    # Temporarily bypass initial localhost check ONLY for the redirector URL? No, BrowserPrimitives.navigate
    # blocks 127.0.0.1 upfront, so let's also test route guard by mocking an external public URL redirect
    # via Playwright route or testing an actual redirector via page.route.
    redirect_blocked = False
    redirect_detail = ""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

    # Controlled local HTTP redirect SSRF test -> 302 http://169.254.169.254/latest/meta-data/
    redir_port = _free_port()
    r_server = HTTPServer(("127.0.0.1", redir_port), _RedirectHandler)
    r_thread = threading.Thread(target=r_server.serve_forever, daemon=True)
    r_thread.start()
    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{redir_port}")

    redirect_blocked = False
    redirect_detail = ""
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            res = await BrowserPrimitives.navigate(page, f"http://127.0.0.1:{redir_port}/redir")
            err_msg = str(res.get("error") or "")
            redirect_blocked = not res.get("success") and ("blocked redirect" in err_msg.lower() or "blocked" in err_msg.lower())
            redirect_detail = f"success={res.get('success')} error={err_msg} final_url={page.url}"
            await browser.close()
    finally:
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{redir_port}")
        r_server.shutdown()

    # CORS + Ownership test via httpx.AsyncClient (same event loop)
    import importlib
    import httpx
    import backend.main as bmain

    os.environ["BENNIE_EXTENSION_ID"] = "abcdefghijklmnopabcdefghijklmnop"
    importlib.reload(bmain)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bmain.app), base_url="http://testserver") as client:
            cors_local = await client.options("/api/health", headers={"Origin": "http://127.0.0.1:8000", "Access-Control-Request-Method": "GET"})
            cors_evil = await client.options("/api/health", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"})
            cors_rand_ext = await client.options("/api/health", headers={"Origin": "chrome-extension://zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz", "Access-Control-Request-Method": "GET"})
            cors_good_ext = await client.options("/api/health", headers={"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop", "Access-Control-Request-Method": "GET"})

            # Ownership test: create task as alice
            r_create = await client.post(
                "/api/tasks",
                json={"instruction": "Check example.com", "target_url": "https://example.com"},
                headers={"X-Bennie-Owner": "alice"},
            )
            tid = r_create.json()["id"]
            # Default (no BENNIE_OWNER_SECRET): header spoofing succeeds in cooperative mode
            r_spoof_coop = await client.get(f"/api/tasks/{tid}", headers={"X-Bennie-Owner": "alice"})
            r_other_coop = await client.get(f"/api/tasks/{tid}", headers={"X-Bennie-Owner": "bob"})

            # Hardened mode with BENNIE_OWNER_SECRET
            old_secret = os.environ.get("BENNIE_OWNER_SECRET")
            os.environ["BENNIE_OWNER_SECRET"] = "unit-test-secret-key"
            try:
                r_spoof_hardened = await client.get(f"/api/tasks/{tid}", headers={"X-Bennie-Owner": "alice"})
                sig = hmac.new(b"unit-test-secret-key", b"alice", hashlib.sha256).hexdigest()
                r_valid_token = await client.get(f"/api/tasks/{tid}", headers={"X-Bennie-Owner": "alice", "X-Bennie-Owner-Token": sig})
            finally:
                if old_secret is None:
                    os.environ.pop("BENNIE_OWNER_SECRET", None)
                else:
                    os.environ["BENNIE_OWNER_SECRET"] = old_secret
    finally:
        os.environ.pop("BENNIE_EXTENSION_ID", None)
        importlib.reload(bmain)

    return {
        "ssrf_all_17_blocked": all(static_results.values()),
        "ssrf_vectors_blocked_count": sum(1 for v in static_results.values() if v),
        "ssrf_vectors_total": len(static_results),
        "redirect_ssrf_blocked": redirect_blocked,
        "redirect_ssrf_detail": redirect_detail,
        "cors_localhost_allowed": cors_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000",
        "cors_evil_rejected": "access-control-allow-origin" not in cors_evil.headers,
        "cors_random_extension_rejected": "access-control-allow-origin" not in cors_rand_ext.headers,
        "cors_exact_extension_allowed": cors_good_ext.headers.get("access-control-allow-origin") == "chrome-extension://abcdefghijklmnopabcdefghijklmnop",
        "ownership_bob_rejected_403": r_other_coop.status_code == 403,
        "ownership_header_spoof_coop_status": r_spoof_coop.status_code,
        "ownership_header_spoof_hardened_403": r_spoof_hardened.status_code == 403,
        "ownership_valid_hmac_token_200": r_valid_token.status_code == 200,
    }


# ---------------------------------------------------------------------------
# AREA 4: >=10 DISTINCT LIVE WEBSITE BROWSER TASKS
# ---------------------------------------------------------------------------
async def validate_area_4_live_browser() -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await context.new_page()

        async def _eval_task(name: str, category: str, instruction: str, target_url: str, fn) -> None:
            t0 = time.perf_counter()
            status = "FAILED"
            note = ""
            recovered = False
            try:
                ev_texts, visited, recovered, note = await fn(page)
                title = await page.title()
                body_text = await page.inner_text("body")
                h1 = await page.evaluate("() => { const h = document.querySelector('h1'); return h ? h.innerText : ''; }")
                ge = GoalIntegrityEvaluator.evaluate(
                    original_instruction=instruction,
                    target_url=target_url,
                    current_url=page.url,
                    page_title=title,
                    page_text=body_text[:4000],
                    page_heading=h1 or "",
                    visited_urls=visited,
                    evidence_texts=ev_texts,
                    proposed_summary=ev_texts[0] if ev_texts else "",
                    successful_actions=1 if ev_texts else 0,
                )
                if ge.goal_satisfaction == "SATISFIED":
                    status = "RECOVERED" if recovered else "COMPLETED"
                elif ge.goal_satisfaction == "PARTIAL":
                    status = "PARTIALLY_COMPLETED"
                elif ge.goal_satisfaction == "MISMATCHED":
                    status = "INCORRECT_COMPLETED"
                else:
                    status = "FAILED"
                note = f"{note} | sat={ge.goal_satisfaction} ev={ge.evidence_validity} mismatches={ge.mismatches}"
            except Exception as e:
                status = "FAILED"
                note = str(e)
            results.append(
                {
                    "task": name,
                    "type": category,
                    "target_url": target_url,
                    "status": status,
                    "latency_s": round(time.perf_counter() - t0, 2),
                    "note": note[:220],
                }
            )

        # 1. books.toscrape.com - Travel category navigation & extraction
        async def t1(pg):
            await BrowserPrimitives.navigate(pg, "https://books.toscrape.com/")
            await BrowserPrimitives.click(pg, "a[href*='category/books/travel_2']")
            titles = await pg.locator("article.product_pod h3 a").all_inner_texts()
            return [f"Travel books: {', '.join(titles[:5])}"], ["https://books.toscrape.com/", pg.url], False, f"count={len(titles)}"

        await _eval_task("books_travel_category", "navigation+extraction", "Open Travel category on books.toscrape.com and extract book titles.", "https://books.toscrape.com/", t1)

        # 2. books.toscrape.com - Recovery from wrong category (Classics -> Travel)
        async def t2(pg):
            await BrowserPrimitives.navigate(pg, "https://books.toscrape.com/catalogue/category/books/classics_6/index.html")
            await BrowserPrimitives.click(pg, "a[href*='travel_2']")
            titles = await pg.locator("article.product_pod h3 a").all_inner_texts()
            return [f"Recovered Travel books: {', '.join(titles[:4])}"], ["https://books.toscrape.com/", pg.url], True, f"recovered_count={len(titles)}"

        await _eval_task("books_wrong_category_recovery", "recovery", "Open Travel category on books.toscrape.com and list Travel books.", "https://books.toscrape.com/", t2)

        # 3. quotes.toscrape.com - Pagination (page 1 -> page 2)
        async def t3(pg):
            await BrowserPrimitives.navigate(pg, "https://quotes.toscrape.com/")
            u1 = pg.url
            await BrowserPrimitives.click(pg, "li.next a")
            await pg.wait_for_load_state("domcontentloaded")
            quotes = await pg.locator("div.quote span.text").all_inner_texts()
            return [f"Page 2 quotes: {quotes[0]}"], [u1, pg.url], False, f"url={pg.url} quotes={len(quotes)}"

        await _eval_task("quotes_pagination", "pagination", "Navigate to page 2 of quotes.toscrape.com and extract quotes.", "https://quotes.toscrape.com/", t3)

        # 4. quotes.toscrape.com/js/ - Dynamic JS-rendered content
        async def t4(pg):
            await BrowserPrimitives.navigate(pg, "https://quotes.toscrape.com/js/")
            await pg.wait_for_selector("div.quote span.text", timeout=10000)
            quotes = await pg.locator("div.quote span.text").all_inner_texts()
            return [f"JS rendered quote: {quotes[0]}"], [pg.url], False, f"js_quotes={len(quotes)}"

        await _eval_task("quotes_js_dynamic", "dynamic_content", "Extract JS-rendered quotes from quotes.toscrape.com/js/.", "https://quotes.toscrape.com/js/", t4)

        # 5. httpbin.org/forms/post - Form filling & submission
        async def t5(pg):
            await BrowserPrimitives.navigate(pg, "https://httpbin.org/forms/post")
            await BrowserPrimitives.type_text(pg, "input[name='custname']", "Bennie Test")
            await BrowserPrimitives.type_text(pg, "input[name='custtel']", "555-0100")
            await BrowserPrimitives.click(pg, "input[value='medium']")
            await BrowserPrimitives.click(pg, "button")
            await pg.wait_for_load_state("domcontentloaded")
            txt = await pg.inner_text("body")
            return [txt[:500]], ["https://httpbin.org/forms/post", pg.url], False, f"submitted={pg.url}"

        await _eval_task("httpbin_form_submit", "forms", "Fill and submit the pizza order form on httpbin.org/forms/post.", "https://httpbin.org/forms/post", t5)

        # 6. the-internet.herokuapp.com/dropdown - Select dropdown
        async def t6(pg):
            await BrowserPrimitives.navigate(pg, "https://the-internet.herokuapp.com/dropdown")
            r = await BrowserPrimitives.select_option(pg, "#dropdown", "Option 2")
            val = await pg.locator("#dropdown").input_value()
            return [f"Selected dropdown option value={val}"], [pg.url], False, f"ok={r.get('success')} val={val}"

        await _eval_task("herokuapp_dropdown", "forms_dropdown", "Select Option 2 in dropdown on the-internet.herokuapp.com/dropdown.", "https://the-internet.herokuapp.com/dropdown", t6)

        # 7. the-internet.herokuapp.com/dynamic_loading/1 - Dynamic wait
        async def t7(pg):
            await BrowserPrimitives.navigate(pg, "https://the-internet.herokuapp.com/dynamic_loading/1")
            await BrowserPrimitives.click(pg, "#start button")
            await pg.locator("#finish h4").wait_for(state="visible", timeout=10000)
            txt = await pg.locator("#finish h4").inner_text()
            return [f"Loaded text: {txt}"], [pg.url], False, f"text={txt}"

        await _eval_task("herokuapp_dynamic_loading", "dynamic_content", "Click Start and wait for Hello World! on the-internet.herokuapp.com/dynamic_loading/1.", "https://the-internet.herokuapp.com/dynamic_loading/1", t7)

        # 8. news.ycombinator.com - Top stories extraction
        async def t8(pg):
            await BrowserPrimitives.navigate(pg, "https://news.ycombinator.com/")
            titles = await pg.locator("tr.athing span.titleline > a").all_inner_texts()
            return [f"HN top 3: {', '.join(titles[:3])}"], [pg.url], False, f"stories={len(titles)}"

        await _eval_task("hackernews_extract", "extraction", "Extract top story titles from news.ycombinator.com.", "https://news.ycombinator.com/", t8)

        # 9. en.wikipedia.org - Search & navigation
        async def t9(pg):
            await BrowserPrimitives.navigate(pg, "https://en.wikipedia.org/wiki/Main_Page")
            async with pg.expect_navigation(wait_until="domcontentloaded", timeout=15000):
                await BrowserPrimitives.type_text(pg, "input[name='search']", "Playwright (software)", press_enter=True)
            h1 = await pg.locator("h1").first.inner_text(timeout=10000)
            return [f"Wikipedia article heading: {h1}"], ["https://en.wikipedia.org/wiki/Main_Page", pg.url], False, f"h1={h1}"

        await _eval_task("wikipedia_search", "search+navigation", "Search Wikipedia for Playwright (software) and extract heading.", "https://en.wikipedia.org/wiki/Main_Page", t9)

        # 10. example.com - Baseline navigation & verification
        async def t10(pg):
            nav_res = await BrowserPrimitives.navigate(pg, "https://example.com/")
            if not nav_res.get("success"):
                raise RuntimeError(f"Navigate failed: {nav_res.get('error')}")
            title = await pg.title()
            body = await pg.inner_text("body")
            return [f"Example Domain title={title} body={body[:120]}"], [pg.url], False, f"title={title}"

        await _eval_task("example_domain_baseline", "navigation", "Visit example.com and confirm Example Domain heading.", "https://example.com/", t10)

        await browser.close()

    counts: Dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"total_tasks": len(results), "status_counts": counts, "tasks": results}


# ---------------------------------------------------------------------------
# AREA 5: AUTOMATION PERSISTENCE ACROSS REAL BACKEND RESTART + EXTENSION GUI
# ---------------------------------------------------------------------------
async def validate_area_5_release() -> Dict[str, Any]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()

    def _start_uvicorn():
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _wait_health(timeout_s: float = 15.0) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                time.sleep(0.25)
        return False

    def _stop_uvicorn(proc: subprocess.Popen) -> None:
        """Stop uvicorn process gracefully, then force kill if needed."""
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    proc1 = _start_uvicorn()
    created_id: Optional[str] = None
    persisted_after_restart = False
    ran_after_restart = False
    try:
        assert _wait_health(), "First uvicorn instance failed to start"
        req = urllib.request.Request(
            f"{base}/api/automations",
            data=json.dumps({
                "name": "Acceptance Restart Persistence Check",
                "task_instruction": "Verify example.com title.",
                "target_url": "https://example.com/",
                "interval_seconds": 3600,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Bennie-Owner": "local-user"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            created = json.loads(resp.read().decode("utf-8"))
            created_id = created["id"]
    finally:
        _stop_uvicorn(proc1)

    # Start second uvicorn process cleanly to prove SQLite persistence across restart
    proc2 = _start_uvicorn()
    try:
        assert _wait_health(), "Second uvicorn instance failed to start"
        with urllib.request.urlopen(f"{base}/api/automations", timeout=5.0) as resp:
            items = json.loads(resp.read().decode("utf-8"))
            persisted_after_restart = any(item["id"] == created_id for item in items)

        if created_id:
            run_req = urllib.request.Request(
                f"{base}/api/automations/{created_id}/run",
                data=b"{}",
                headers={"Content-Type": "application/json", "X-Bennie-Owner": "local-user"},
                method="POST",
            )
            with urllib.request.urlopen(run_req, timeout=30.0) as resp:
                run_res = json.loads(resp.read().decode("utf-8"))
                ran_after_restart = bool(run_res.get("id") or run_res.get("status"))

            del_req = urllib.request.Request(
                f"{base}/api/automations/{created_id}",
                headers={"X-Bennie-Owner": "local-user"},
                method="DELETE",
            )
            urllib.request.urlopen(del_req, timeout=5.0).close()
    finally:
        _stop_uvicorn(proc2)

    # Test Chrome extension loading in Playwright Chromium persistent context
    ext_dir = ROOT / "extension"
    ext_loaded = False
    ext_note = ""
    ext_shot = ROOT / "docs" / "phase9" / "screenshots" / "11_extension_popup.png"
    user_data = Path(tempfile.mkdtemp(prefix="bennie_ext_"))
    try:
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(user_data),
                headless=False,
                args=[
                    f"--disable-extensions-except={ext_dir}",
                    f"--load-extension={ext_dir}",
                ],
            )
            sw_list = ctx.service_workers
            if not sw_list:
                try:
                    sw = await ctx.wait_for_event("serviceworker", timeout=5000)
                    sw_list = [sw]
                except Exception:
                    sw_list = []
            if sw_list:
                ext_id = sw_list[0].url.split("/")[2]
                pg = await ctx.new_page()
                await pg.goto(f"chrome-extension://{ext_id}/popup.html", wait_until="domcontentloaded")
                title = await pg.title()
                await pg.screenshot(path=str(ext_shot))
                ext_loaded = True
                ext_note = f"Loaded in Chromium persistent context (ext_id={ext_id}, title={title})"
            else:
                ext_note = "Service worker did not register in Chromium persistent context"
            await ctx.close()
    except Exception as e:
        ext_note = f"Chromium extension load error: {e}"
    finally:
        shutil.rmtree(user_data, ignore_errors=True)

    return {
        "automation_persisted_after_restart": persisted_after_restart,
        "automation_ran_after_restart": ran_after_restart,
        "extension_loaded_in_chromium": ext_loaded,
        "extension_note": ext_note,
        "extension_screenshot": str(ext_shot.relative_to(ROOT)) if ext_loaded else None,
    }


async def main():
    await init_db()
    tmp_dir = Path(tempfile.mkdtemp(prefix="bennie_acc_"))
    try:
        area1 = await validate_area_1_research(tmp_dir)
        area2 = await validate_area_2_memory()
        area3 = await validate_area_3_security()
        area4 = await validate_area_4_live_browser()
        area5 = await validate_area_5_release()
        report = {
            "area_1_research": area1,
            "area_2_memory": area2,
            "area_3_security": area3,
            "area_4_live_browser": area4,
            "area_5_release_checks": area5,
        }
        out = ROOT / "docs" / "phase9" / "acceptance_metrics.json"
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
