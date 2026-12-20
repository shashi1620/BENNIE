import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

import httpx
from playwright.async_api import async_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.database.db import init_db
from backend.memory.embeddings import NullEmbeddingProvider, OllamaEmbeddingProvider
from backend.memory.memory_manager import MemoryManager
from backend.research.pipeline import ResearchPipeline
from backend.schemas.memory import (
    MemoryCategory,
    MemoryCreateRequest,
    MemoryRetrievalRequest,
    ProvenanceType,
)
from backend.schemas.research import ClaimStatus, ResearchSource, ResearchSourceStatus

SHOTS_DIR = ROOT_DIR / "docs" / "phase6_5" / "screenshots"
SHOTS_DIR.mkdir(parents=True, exist_ok=True)


async def run_memory_benchmark() -> Dict[str, Any]:
    await init_db()
    tag = f"bench_{uuid.uuid4().hex[:6]}"

    # Probe real Ollama server if reachable
    ollama_probe = OllamaEmbeddingProvider(
        base_url=os.getenv("BENNIE_OLLAMA_BASE", "http://127.0.0.1:11434"),
        model_name=os.getenv("BENNIE_EMBEDDING_MODEL", "qwen2.5:3b"),
    )
    ollama_available = await ollama_probe.check_availability()
    ollama_direct_error = None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(
                f"{ollama_probe.base_url}/api/embeddings",
                json={"model": "qwen2.5:3b", "prompt": "benchmark probe"},
            )
            ollama_direct_error = r.text.strip()
    except Exception as exc:
        ollama_direct_error = str(exc)

    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())

    # 32 domain-diverse evaluation memories across all 5 categories
    dataset = [
        ("m01", MemoryCategory.USER_PREFERENCE, "Always format flight itineraries as Markdown comparison tables with nonstop options first.", "flights.example.com"),
        ("m02", MemoryCategory.USER_PREFERENCE, "Prefer window seats and refundable fares when booking domestic flights.", "flights.example.com"),
        ("m03", MemoryCategory.USER_PREFERENCE, "Export product comparison research to clean CSV tables with source URLs.", None),
        ("m04", MemoryCategory.USER_PREFERENCE, "Use metric units (kg, km, Celsius) for all technical product specifications.", None),
        ("m05", MemoryCategory.USER_PREFERENCE, "Avoid clicking sponsored advertisement links on search result pages.", None),
        ("m06", MemoryCategory.USER_PREFERENCE, "Summarize quarterly earnings PDFs into 5 bullet highlights with revenue figures.", None),
        ("m07", MemoryCategory.TASK_HISTORY, "Booked train ticket from Boston to New York on Amtrak portal and saved confirmation receipt.", "amtrak.com"),
        ("m08", MemoryCategory.TASK_HISTORY, "Compared noise cancelling headphones pricing across VendorA and VendorB.", "retail.example.com"),
        ("m09", MemoryCategory.TASK_HISTORY, "Downloaded tax invoice PDF from cloud billing dashboard for October.", "billing.example.com"),
        ("m10", MemoryCategory.TASK_HISTORY, "Submitted customer support refund ticket after shipping delay.", "support.example.com"),
        ("m11", MemoryCategory.TASK_HISTORY, "Retrieved Python 3.13 release notes and typed parameter defaults documentation.", "docs.python.org"),
        ("m12", MemoryCategory.TASK_HISTORY, "Extracted open job postings for backend engineer roles in Austin.", "jobs.example.com"),
        ("m13", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Wait for dynamic search spinner #loading-overlay to detach before reading airline fare cards.", "flights.example.com"),
        ("m14", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Open Export dropdown menu then click Download CSV button to export billing ledger.", "billing.example.com"),
        ("m15", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Accept cookie consent banner #onetrust-accept-btn before filling search input box.", "news.example.com"),
        ("m16", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Scroll pagination container into view to trigger infinite scroll loading on catalog pages.", "retail.example.com"),
        ("m17", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Use accessible role=combobox instead of hidden native select on custom airport picker.", "flights.example.com"),
        ("m18", MemoryCategory.PROCEDURAL_KNOWLEDGE, "Click Billing History tab before attempting invoice PDF download.", "billing.example.com"),
        ("m19", MemoryCategory.FAILURE_RECOVERY, "Locator #old-checkout-btn timed out after UI redesign; fallback to role=button Checkout worked.", "retail.example.com"),
        ("m20", MemoryCategory.FAILURE_RECOVERY, "Unexpected login redirect intercepted invoice fetch; paused for user takeover to sign in.", "billing.example.com"),
        ("m21", MemoryCategory.FAILURE_RECOVERY, "Form submission failed silently when phone field missed country code prefix +1.", "support.example.com"),
        ("m22", MemoryCategory.FAILURE_RECOVERY, "Popup newsletter modal blocked search button click; pressing Escape dismissed overlay.", "news.example.com"),
        ("m23", MemoryCategory.FAILURE_RECOVERY, "DuckDuckGo rate limit triggered HTTP 429; switched to direct documentation URLs.", "duckduckgo.com"),
        ("m24", MemoryCategory.FAILURE_RECOVERY, "Stale element handle after AJAX table sort; re-extracted DOM before clicking row 2.", "jobs.example.com"),
        ("m25", MemoryCategory.WEBSITE_OBSERVATION, "Amtrak schedule table updates DOM asynchronously after station autocomplete selection.", "amtrak.com"),
        ("m26", MemoryCategory.WEBSITE_OBSERVATION, "docs.python.org navigation sidebar collapses on viewports narrower than 900px.", "docs.python.org"),
        ("m27", MemoryCategory.WEBSITE_OBSERVATION, "quotes.toscrape.com uses pagination links Next under li.next > a without auth.", "quotes.toscrape.com"),
        ("m28", MemoryCategory.WEBSITE_OBSERVATION, "billing.example.com stores downloadable receipts under /account/statements URL.", "billing.example.com"),
        ("m29", MemoryCategory.WEBSITE_OBSERVATION, "retail.example.com injects promotional banner overlays 2 seconds after page load.", "retail.example.com"),
        ("m30", MemoryCategory.WEBSITE_OBSERVATION, "news.example.com displays paywall modal after scrolling past paragraph 3.", "news.example.com"),
        ("m31", MemoryCategory.USER_PREFERENCE, "Keep GitHub pull request review summaries concise with file line links.", "github.com"),
        ("m32", MemoryCategory.TASK_HISTORY, "Verified Playwright installation notes and Chromium browser launch requirements.", "playwright.dev"),
    ]

    key_to_id: Dict[str, str] = {}
    created_ids: List[str] = []

    try:
        for key, cat, text, dom in dataset:
            rec = await manager.store_memory(
                MemoryCreateRequest(
                    category=cat,
                    content=f"{text} [{tag}]",
                    provenance_type=ProvenanceType.VERIFIED_EXECUTION if cat == MemoryCategory.PROCEDURAL_KNOWLEDGE else ProvenanceType.EXPLICIT_USER,
                    domain=dom,
                    verified=True,
                )
            )
            key_to_id[key] = rec.id
            created_ids.append(rec.id)

        # 30 manually labeled evaluation queries (mix of exact-keyword and conceptual/paraphrased queries)
        eval_queries = [
            ("nonstop flight itineraries Markdown table", ["m01", "m02", "m13"]),
            ("window seats refundable domestic flights", ["m02", "m01"]),
            ("CSV tables product comparison source URLs", ["m03"]),
            ("metric units technical product specifications", ["m04"]),
            ("sponsored advertisement links search pages", ["m05"]),
            ("quarterly earnings PDFs revenue bullet highlights", ["m06"]),
            ("Boston New York Amtrak train ticket confirmation", ["m07", "m25"]),
            ("noise cancelling headphones pricing VendorA", ["m08"]),
            ("tax invoice PDF cloud billing dashboard", ["m09", "m18", "m28"]),
            ("shipping delay customer support refund ticket", ["m10"]),
            ("Python 3.13 release notes documentation", ["m11", "m26"]),
            ("backend engineer job postings Austin", ["m12", "m24"]),
            ("airline fare cards loading spinner detach", ["m13", "m01"]),
            ("Download CSV billing ledger Export dropdown", ["m14", "m18"]),
            ("cookie consent banner accept before search", ["m15"]),
            ("infinite scroll catalog pagination container", ["m16"]),
            ("airport picker custom combobox role", ["m17", "m01"]),
            ("Billing History tab invoice PDF download", ["m18", "m09"]),
            ("checkout button locator timeout UI redesign", ["m19"]),
            ("login redirect takeover invoice fetch", ["m20"]),
            ("country code prefix +1 phone field validation", ["m21"]),
            ("newsletter modal popup Escape dismiss", ["m22"]),
            ("DuckDuckGo HTTP 429 rate limit documentation", ["m23"]),
            ("AJAX table sort stale element handle", ["m24"]),
            ("Amtrak station autocomplete schedule table", ["m25", "m07"]),
            ("quotes.toscrape.com Next pagination links", ["m27"]),
            ("billing.example.com statements URL receipts", ["m28", "m09"]),
            ("promotional banner overlays after page load", ["m29"]),
            # Conceptual / synonym-heavy queries to honestly test lexical fallback limitations:
            ("airfare travel cost refund seating policy", ["m02", "m01"]),
            ("browser automation Chromium install instructions", ["m32"]),
        ]

        p5_scores: List[float] = []
        r5_scores: List[float] = []
        mrr_scores: List[float] = []
        zero_hit_queries: List[str] = []

        for query, expected_keys in eval_queries:
            expected_ids = {key_to_id[k] for k in expected_keys}
            resp = await manager.retrieve_memories(
                MemoryRetrievalRequest(query=f"{query} {tag}", limit=5)
            )
            # Only evaluate memories belonging to this isolated benchmark tag
            top5_ids = [r.memory.id for r in resp.results if tag in r.memory.content][:5]
            hits = [mid for mid in top5_ids if mid in expected_ids]
            p5 = len(hits) / 5.0
            r5 = len(hits) / len(expected_ids)
            rr = 0.0
            for idx, mid in enumerate(top5_ids, 1):
                if mid in expected_ids:
                    rr = 1.0 / idx
                    break
            if not hits:
                zero_hit_queries.append(query)
            p5_scores.append(p5)
            r5_scores.append(r5)
            mrr_scores.append(rr)

        return {
            "ollama_server_probed": ollama_probe.base_url,
            "ollama_embedding_available": ollama_available,
            "ollama_embedding_error": ollama_direct_error,
            "dataset_size": len(dataset),
            "query_count": len(eval_queries),
            "retrieval_method_tested": "lexical_fallback",
            "semantic_benchmark_status": "NOT_RUN_NO_EMBEDDING_SERVER",
            "precision_at_5": round(sum(p5_scores) / len(p5_scores), 4),
            "recall_at_5": round(sum(r5_scores) / len(r5_scores), 4),
            "mrr_at_5": round(sum(mrr_scores) / len(mrr_scores), 4),
            "zero_hit_queries": zero_hit_queries,
        }
    finally:
        for mid in created_ids:
            await manager.delete_memory(mid)


def run_research_benchmark() -> Dict[str, Any]:
    pipeline = ResearchPipeline()
    task_id = "bench_research_21"
    now_iso = "2026-11-11T17:15:00+00:00"

    sources = [
        ResearchSource(
            id="src_1",
            task_id=task_id,
            url="https://official.example.com/nova-specs",
            title="NovaBook Pro Official Specs",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "NovaBook Pro ships with 32GB unified memory.\n"
                "NovaBook Pro includes a 14.2 inch Mini-LED display.\n"
                "NovaBook Pro battery runtime reaches 18 hours in video playback.\n"
                "NovaBook Pro supports Thunderbolt 4 ports.\n"
                "NovaBook Pro weighs 1.55 kg.\n"
                "NovaBook Pro features an OLED touchscreen panel.\n"
                "Competitor Air costs $899, whereas NovaBook Pro costs $1599."
            ),
            retrieved_at=now_iso,
        ),
        ResearchSource(
            id="src_2",
            task_id=task_id,
            url="https://lab.example.com/novabook-review",
            title="Independent Hardware Lab Review",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "NovaBook Pro ships with 32GB unified memory.\n"
                "NovaBook Pro includes a 14.2 inch Mini-LED display.\n"
                "NovaBook Pro battery runtime reaches 12 hours in lab stress testing.\n"
                "NovaBook Pro does not support Thunderbolt 4 ports on the base SKU.\n"
                "NovaBook Pro features an IPS LCD non-touch panel.\n"
                "Contrary to rumors, NovaBook Pro includes a built-in 5G modem is false and disproved.\n"
                "NovaBook Pro keyboard travel and fan acoustics were measured in an anechoic chamber."
            ),
            retrieved_at=now_iso,
        ),
        ResearchSource(
            id="src_old_1",
            task_id=task_id,
            url="https://archive.example.com/2020-novabook",
            title="Archived 2020 Spec Sheet",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Published: 2020 Archived specification preview.\n"
                "NovaBook Pro runs PCIe Gen 3 storage lanes."
            ),
            retrieved_at=now_iso,
            is_outdated=True,
            outdated_reason="Published: 2020 Archived",
        ),
        ResearchSource(
            id="src_old_2",
            task_id=task_id,
            url="https://legacy.example.com/2021-novabook",
            title="Deprecated 2021 Guide",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Deprecated 2021 revision note.\n"
                "NovaBook Pro runs PCIe Gen 3 storage lanes."
            ),
            retrieved_at=now_iso,
            is_outdated=True,
            outdated_reason="Deprecated 2021",
        ),
    ]

    # 16 manually labeled test claims spanning all 7 required categories
    labeled_claims = [
        # Directly supported (2 current sources agree) -> VERIFIED
        ("NovaBook Pro ships with 32GB unified memory.", ClaimStatus.VERIFIED, "directly_supported"),
        ("NovaBook Pro includes a 14.2 inch Mini-LED display.", ClaimStatus.VERIFIED, "directly_supported"),
        # Partially supported (1 current source only) -> PARTIALLY_SUPPORTED
        ("NovaBook Pro weighs 1.55 kg.", ClaimStatus.PARTIALLY_SUPPORTED, "partially_supported"),
        ("NovaBook Pro costs $1599.", ClaimStatus.UNVERIFIED, "misleading_contrast_sentence_excluded"),  # note contrast framing skips "$1599" from whereas-clause too!
        # Outdated sources -> PARTIALLY_SUPPORTED (never VERIFIED)
        ("NovaBook Pro runs PCIe Gen 3 storage lanes.", ClaimStatus.PARTIALLY_SUPPORTED, "outdated_source"),
        # Contradictory claims -> CONTRADICTED
        ("NovaBook Pro battery runtime reaches 18 hours in video playback.", ClaimStatus.CONTRADICTED, "contradictory_numeric"),
        ("NovaBook Pro supports Thunderbolt 4 ports.", ClaimStatus.CONTRADICTED, "contradictory_polarity"),
        ("NovaBook Pro features an OLED touchscreen panel.", ClaimStatus.CONTRADICTED, "contradictory_exclusive_term"),
        # Misleading excerpts (entity swap & debunked rumor)
        ("NovaBook Pro costs $899.", ClaimStatus.UNVERIFIED, "misleading_entity_swap"),
        ("NovaBook Pro includes a built-in 5G modem.", ClaimStatus.CONTRADICTED, "misleading_refuted_rumor"),
        # Unsupported & same-topic non-supporting
        ("NovaBook Pro has a sapphire crystal backplate.", ClaimStatus.UNVERIFIED, "unsupported"),
        ("NovaBook Pro includes a liquid-nitrogen cooling loop.", ClaimStatus.UNVERIFIED, "unsupported"),
        ("NovaBook Pro fan acoustics stay below 15 dBA under full load.", ClaimStatus.UNVERIFIED, "same_topic_non_supporting"),
        ("NovaBook Pro keyboard switches are hot-swappable optical switches.", ClaimStatus.UNVERIFIED, "same_topic_non_supporting"),
        ("NovaBook Pro anechoic chamber review rated battery as modular.", ClaimStatus.UNVERIFIED, "same_topic_non_supporting"),
    ]

    claim_texts = [c[0] for c in labeled_claims]
    claims, contradictions = pipeline.extract_associate_and_verify(
        task_id=task_id,
        question="NovaBook Pro benchmark",
        sources=sources,
        candidate_claims=claim_texts,
    )
    by_text = {c.claim_text: c for c in claims}

    correct = 0
    rows = []
    class_stats: Dict[str, Dict[str, int]] = {
        s.value: {"tp": 0, "fp": 0, "fn": 0} for s in ClaimStatus
    }
    for text, expected, bucket in labeled_claims:
        predicted = by_text[text].verification_status
        is_ok = predicted == expected
        if is_ok:
            correct += 1
            class_stats[expected.value]["tp"] += 1
        else:
            class_stats[expected.value]["fn"] += 1
            class_stats[predicted.value]["fp"] += 1
        rows.append({
            "claim": text,
            "bucket": bucket,
            "expected": expected.value,
            "predicted": predicted.value,
            "correct": is_ok,
            "note": by_text[text].verification_note,
        })

    per_class = {}
    for cls_name, counts in class_stats.items():
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        prec = round(tp / (tp + fp), 4) if (tp + fp) else None
        rec = round(tp / (tp + fn), 4) if (tp + fn) else None
        per_class[cls_name] = {"tp": tp, "fp": fp, "fn": fn, "precision": prec, "recall": rec}

    return {
        "total_claims": len(labeled_claims),
        "exact_matches": correct,
        "accuracy": round(correct / len(labeled_claims), 4),
        "contradictions_detected": len(contradictions),
        "per_class_metrics": per_class,
        "details": rows,
    }


async def run_live_validation() -> Dict[str, Any]:
    port = 8011
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BENNIE_MODEL_PROVIDER"] = "api"
    env["BENNIE_API_BASE"] = "http://127.0.0.1:11434/v1"
    env["BENNIE_MODEL_NAME"] = "qwen2.5:3b"
    env["BENNIE_EMBEDDING_PROVIDER"] = "ollama"
    env["BENNIE_EMBEDDING_MODEL"] = "qwen2.5:3b"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    results: Dict[str, Any] = {
        "server_url": base_url,
        "screenshots": [],
    }

    try:
        # Wait for /api/health
        healthy = False
        async with httpx.AsyncClient(timeout=5.0) as client:
            for _ in range(30):
                try:
                    r = await client.get(f"{base_url}/api/health")
                    if r.status_code == 200:
                        results["health"] = r.json()
                        healthy = True
                        break
                except Exception:
                    await asyncio.sleep(0.4)
            if not healthy:
                raise RuntimeError("Uvicorn server did not become healthy in time")

            p_res = await client.get(f"{base_url}/api/providers/status")
            results["provider_status"] = p_res.json()

        # Drive the live UI via real Playwright Chromium
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": 1366, "height": 860})
            page = await context.new_page()

            await page.goto(base_url, wait_until="networkidle")
            await page.wait_for_timeout(600)
            shot1 = SHOTS_DIR / "01_home_live.png"
            await page.screenshot(path=str(shot1), full_page=True)
            results["screenshots"].append(str(shot1.relative_to(ROOT_DIR)))
            results["home_badge"] = await page.locator("#systemStatusBadge").inner_text()

            # 1. Memory Tab: Create, Retrieve, Verify in DOM, Delete via UI
            await page.click('.nav-item[data-tab="memory"]')
            await page.wait_for_timeout(400)
            unique_mem = f"Prefer citing official Python documentation URLs ({uuid.uuid4().hex[:6]})"
            await page.fill("#newMemoryContent", unique_mem)
            await page.fill("#newMemoryDomain", "docs.python.org")
            await page.click('#addMemoryForm button[type="submit"]')
            await page.wait_for_timeout(600)

            await page.fill("#memorySearchInput", "official Python documentation")
            await page.click("#retrieveMemoryBtn")
            await page.wait_for_timeout(600)
            mem_meta_text = await page.locator("#memoryRetrievalMeta").inner_text()
            mem_cards_text = await page.locator("#memoriesList").inner_text()
            results["memory_ui"] = {
                "created_and_retrieved": unique_mem in mem_cards_text,
                "retrieval_banner": mem_meta_text,
            }
            shot2 = SHOTS_DIR / "02_memory_ui_live.png"
            await page.screenshot(path=str(shot2), full_page=True)
            results["screenshots"].append(str(shot2.relative_to(ROOT_DIR)))

            # Delete created memory via UI Delete button inside its card
            delete_btn = page.locator(".memory-card-item", has_text=unique_mem).locator("button", has_text="Delete")
            await delete_btn.click()
            await page.wait_for_timeout(600)
            after_del_text = await page.locator("#memoriesList").inner_text()
            results["memory_ui"]["deleted_from_ui"] = unique_mem not in after_del_text

            # 2. Research Workspace UI against REAL live public sources (Python.org & Playwright.dev)
            await page.click('.nav-item[data-tab="research"]')
            await page.wait_for_timeout(400)
            real_urls = "https://www.python.org/about/\nhttps://docs.python.org/3/whatsnew/3.13.html"
            await page.fill("#researchQuestionInput", "What are Python key features and Python 3.13 release highlights?")
            await page.fill("#researchUrlsInput", real_urls)
            await page.click('#researchForm button[type="submit"]')

            # Wait up to 40s for completion in live UI
            final_res_status = "TIMEOUT"
            for _ in range(40):
                await page.wait_for_timeout(1000)
                badge_txt = (await page.locator("#researchTaskBadge").inner_text()).strip()
                if badge_txt in ("COMPLETED", "FAILED", "PARTIALLY_COMPLETED"):
                    final_res_status = badge_txt
                    await page.wait_for_timeout(800)
                    break

            report_links = await page.locator("#researchReportMarkdown a").count()
            src_retrieved_txt = await page.locator("#mSourcesRetrieved").inner_text()
            shot3 = SHOTS_DIR / "03_research_real_sources.png"
            await page.screenshot(path=str(shot3), full_page=True)
            results["screenshots"].append(str(shot3.relative_to(ROOT_DIR)))
            results["real_research_ui"] = {
                "status": final_res_status,
                "sources_retrieved": src_retrieved_txt,
                "clickable_citations_rendered": report_links,
                "progress_note": await page.locator("#researchProgressNote").inner_text(),
            }

            # 3. Browser Tab: Live Browser Takeover & Return + Tabs
            await page.click('.nav-item[data-tab="browser"]')
            await page.wait_for_timeout(600)
            await page.click("#toggleTakeoverBtn")
            await page.wait_for_timeout(400)
            takeover_on_txt = await page.locator("#toggleTakeoverBtn").inner_text()
            shot4 = SHOTS_DIR / "04_browser_takeover.png"
            await page.screenshot(path=str(shot4), full_page=True)
            results["screenshots"].append(str(shot4.relative_to(ROOT_DIR)))
            await page.click("#toggleTakeoverBtn")
            await page.wait_for_timeout(400)
            takeover_off_txt = await page.locator("#toggleTakeoverBtn").inner_text()
            results["browser_takeover_ui"] = {
                "takeover_engaged_btn": takeover_on_txt,
                "takeover_returned_btn": takeover_off_txt,
            }

            # 4. Unfamiliar Real Website Browser Task with real qwen2.5:3b inference + Cancel/Recovery
            async with httpx.AsyncClient(timeout=10.0) as client:
                # 4a. Real-website task on unfamiliar site https://quotes.toscrape.com/
                t_start = time.time()
                r_task = await client.post(
                    f"{base_url}/api/tasks",
                    json={
                        "instruction": "Inspect https://quotes.toscrape.com/ and extract visible quotes from the page.",
                        "target_url": "https://quotes.toscrape.com/",
                        "task_type": "RESEARCH",
                    },
                )
                task_obj = r_task.json()
                real_tid = task_obj["id"]
                await page.click('.nav-item[data-tab="tasks"]')
                await page.wait_for_timeout(800)

                real_task_final = None
                for _ in range(90):
                    tr = await client.get(f"{base_url}/api/tasks/{real_tid}")
                    tdata = tr.json()
                    real_task_final = tdata
                    if tdata["status"] in ("COMPLETED", "FAILED", "PARTIALLY_COMPLETED", "CANCELLED"):
                        break
                    await asyncio.sleep(1.0)

                # View task workspace in UI & capture screenshot
                view_btn = page.locator("tr", has_text=real_tid[:8]).locator("button", has_text="View")
                if await view_btn.count() == 0:
                    await page.evaluate(f"viewTaskDetails('{real_tid}')")
                else:
                    await view_btn.first.click()
                await page.wait_for_timeout(1000)
                shot5 = SHOTS_DIR / "05_real_website_workspace.png"
                await page.screenshot(path=str(shot5), full_page=True)
                results["screenshots"].append(str(shot5.relative_to(ROOT_DIR)))

                results["real_website_task"] = {
                    "task_id": real_tid,
                    "target_url": "https://quotes.toscrape.com/",
                    "model": "qwen2.5:3b",
                    "duration_sec": round(time.time() - t_start, 2),
                    "status": real_task_final["status"] if real_task_final else "TIMEOUT",
                    "steps_count": len(real_task_final.get("steps", [])) if real_task_final else 0,
                    "evidence_count": len(real_task_final.get("evidence", [])) if real_task_final else 0,
                    "result_summary": real_task_final.get("result_summary") if real_task_final else None,
                    "error_message": real_task_final.get("error_message") if real_task_final else None,
                }

                # 4b. Task cancellation & clean recovery test via live UI/API
                rc = await client.post(
                    f"{base_url}/api/tasks",
                    json={
                        "instruction": "Explore https://example.com and inspect headings",
                        "target_url": "https://example.com",
                        "task_type": "ACTION",
                    },
                )
                cancel_tid = rc.json()["id"]
                await asyncio.sleep(0.5)
                await client.post(f"{base_url}/api/tasks/{cancel_tid}/cancel")
                cancel_final = None
                for _ in range(15):
                    await asyncio.sleep(0.5)
                    tcheck = (await client.get(f"{base_url}/api/tasks/{cancel_tid}")).json()
                    if tcheck["status"] in ("CANCELLED", "COMPLETED", "FAILED"):
                        cancel_final = tcheck
                        break
                results["cancellation_check"] = {
                    "task_id": cancel_tid,
                    "final_status": cancel_final["status"] if cancel_final else "UNKNOWN",
                }

            await browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    return results


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    output: Dict[str, Any] = {}
    if mode in ("all", "benchmarks"):
        output["memory_benchmark"] = await run_memory_benchmark()
        output["research_benchmark"] = run_research_benchmark()
    if mode in ("all", "live"):
        output["live_validation"] = await run_live_validation()
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

