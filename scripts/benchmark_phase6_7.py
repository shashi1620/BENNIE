import asyncio
import json
import os
import subprocess
import sys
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
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.memory.embeddings import NullEmbeddingProvider, OllamaEmbeddingProvider
from backend.memory.memory_manager import MemoryManager
from backend.orchestration.task_runner import TaskRunner
from backend.research.pipeline import ResearchPipeline
from backend.schemas.enums import TaskType
from backend.schemas.memory import (
    MemoryCategory,
    MemoryCreateRequest,
    MemoryRetrievalRequest,
    ProvenanceType,
)
from backend.schemas.research import ClaimStatus, ResearchSource, ResearchSourceStatus

SHOTS_DIR = ROOT_DIR / "docs" / "phase6_7" / "screenshots"
SHOTS_DIR.mkdir(parents=True, exist_ok=True)


async def run_memory_benchmark() -> Dict[str, Any]:
    await init_db()
    tag = f"bench67_{uuid.uuid4().hex[:6]}"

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
                json={"model": ollama_probe.model_name, "prompt": "benchmark probe"},
            )
            ollama_direct_error = r.text.strip()
    except Exception as exc:
        ollama_direct_error = str(exc)

    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())

    # Exact same 32 domain-diverse memories + 30 queries as Phase 6.5 baseline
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
            ("airfare travel cost refund seating policy", ["m02", "m01"]),
            ("browser automation Chromium install instructions", ["m32"]),
        ]

        p5_fixed_scores: List[float] = []
        p5_returned_scores: List[float] = []
        r5_scores: List[float] = []
        mrr_scores: List[float] = []
        zero_hit_queries: List[str] = []

        for query, expected_keys in eval_queries:
            expected_ids = {key_to_id[k] for k in expected_keys}
            resp = await manager.retrieve_memories(
                MemoryRetrievalRequest(query=f"{query} {tag}", limit=5)
            )
            top5_ids = [r.memory.id for r in resp.results if tag in r.memory.content][:5]
            hits = [mid for mid in top5_ids if mid in expected_ids]
            p5_fixed = len(hits) / 5.0
            p5_ret = len(hits) / len(top5_ids) if top5_ids else 0.0
            r5 = len(hits) / len(expected_ids)
            rr = 0.0
            for idx, mid in enumerate(top5_ids, 1):
                if mid in expected_ids:
                    rr = 1.0 / idx
                    break
            if not hits:
                zero_hit_queries.append(query)
            p5_fixed_scores.append(p5_fixed)
            p5_returned_scores.append(p5_ret)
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
            "precision_at_5": round(sum(p5_fixed_scores) / len(p5_fixed_scores), 4),
            "returned_precision_at_5": round(sum(p5_returned_scores) / len(p5_returned_scores), 4),
            "recall_at_5": round(sum(r5_scores) / len(r5_scores), 4),
            "mrr_at_5": round(sum(mrr_scores) / len(mrr_scores), 4),
            "zero_hit_queries": zero_hit_queries,
        }
    finally:
        for mid in created_ids:
            await manager.delete_memory(mid)


def run_research_benchmark() -> Dict[str, Any]:
    pipeline = ResearchPipeline()
    task_id = "bench_research_67"
    now_iso = "2026-11-12T00:00:00+00:00"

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
                "NovaBook Pro supports Wi-Fi 7 wireless connectivity.\n"
                "NovaBook Pro chassis uses recycled anodized aluminum.\n"
                "NovaBook Pro offers four-speaker spatial audio arrays.\n"
                "NovaBook Pro includes a 1080p webcam with studio mic array.\n"
                "NovaBook Pro ships with a 1TB NVMe solid-state drive.\n"
                "NovaBook Pro runs Linux Ubuntu 24.04 preinstalled.\n"
                "NovaBook Pro carries a two-year limited hardware warranty.\n"
                "NovaBook Pro includes a magnetic 96W USB-C power adapter.\n"
                "NovaBook Pro battery runtime reaches 18 hours in video playback.\n"
                "NovaBook Pro supports Thunderbolt 4 ports.\n"
                "NovaBook Pro weighs 1.55 kg.\n"
                "NovaBook Pro display peak brightness reaches 1600 nits.\n"
                "NovaBook Pro touchpad uses haptic force actuators.\n"
                "NovaBook Pro features an OLED touchscreen panel.\n"
                "Competitor Air costs $899, whereas NovaBook Pro costs $1599.\n"
                "Competitor Air supports eSIM dual-band, whereas NovaBook Pro builds on aluminum unibody.\n"
                "NovaBook Pro ships in Space Silver and Slate Graphite finishes."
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
                "NovaBook Pro supports Wi-Fi 7 wireless connectivity.\n"
                "NovaBook Pro chassis uses recycled anodized aluminum.\n"
                "NovaBook Pro offers four-speaker spatial audio arrays.\n"
                "NovaBook Pro includes a 1080p webcam with studio mic array.\n"
                "NovaBook Pro ships with a 1TB NVMe solid-state drive.\n"
                "NovaBook Pro runs Linux Ubuntu 24.04 preinstalled.\n"
                "NovaBook Pro carries a two-year limited hardware warranty.\n"
                "NovaBook Pro includes a magnetic 96W USB-C power adapter.\n"
                "NovaBook Pro battery runtime reaches 12 hours in lab stress testing.\n"
                "NovaBook Pro does not support Thunderbolt 4 ports on the base SKU.\n"
                "NovaBook Pro display peak brightness reaches 950 nits.\n"
                "NovaBook Pro features an IPS LCD non-touch panel.\n"
                "Contrary to rumors, NovaBook Pro includes a built-in 5G modem is false and disproved.\n"
                "Debunked myth: NovaBook Pro supports 140W solar wireless charging is misleading and false.\n"
                "NovaBook Pro keyboard travel and fan acoustics were measured in an anechoic chamber.\n"
                "NovaBook Pro thermal vents exhaust warm air behind the rear display clutch.\n"
                "NovaBook Pro battery cells are sealed inside the lower deck casing."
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
                "NovaBook Pro runs PCIe Gen 3 storage lanes.\n"
                "NovaBook Pro ships with Bluetooth 4.2 dual-band module.\n"
                "NovaBook Pro uses DDR4 replaceable memory slots."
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
                "NovaBook Pro runs PCIe Gen 3 storage lanes.\n"
                "NovaBook Pro ships with Bluetooth 4.2 dual-band module.\n"
                "NovaBook Pro uses DDR4 replaceable memory slots."
            ),
            retrieved_at=now_iso,
            is_outdated=True,
            outdated_reason="Deprecated 2021",
        ),
    ]

    # 55 labeled claims covering Direct Evidence, Partial Support, Logical Inference, Outdated, Contradictions, Rumors, Contrast, and Difficult Topic-Similarity Negatives
    labeled_claims = [
        # 1. Direct Evidence (>=2 current sources agree) -> VERIFIED (10)
        ("NovaBook Pro ships with 32GB unified memory.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro includes a 14.2 inch Mini-LED display.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro supports Wi-Fi 7 wireless connectivity.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro chassis uses recycled anodized aluminum.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro offers four-speaker spatial audio arrays.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro includes a 1080p webcam with studio mic array.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro ships with a 1TB NVMe solid-state drive.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro runs Linux Ubuntu 24.04 preinstalled.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro carries a two-year limited hardware warranty.", ClaimStatus.VERIFIED, "direct_corroborated"),
        ("NovaBook Pro includes a magnetic 96W USB-C power adapter.", ClaimStatus.VERIFIED, "direct_corroborated"),

        # 2. Single-source Direct Evidence -> PARTIALLY_SUPPORTED (6)
        ("NovaBook Pro weighs 1.55 kg.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),
        ("NovaBook Pro touchpad uses haptic force actuators.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),
        ("NovaBook Pro ships in Space Silver and Slate Graphite finishes.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),
        ("NovaBook Pro keyboard travel and fan acoustics were measured in an anechoic chamber.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),
        ("NovaBook Pro thermal vents exhaust warm air behind the rear display clutch.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),
        ("NovaBook Pro battery cells are sealed inside the lower deck casing.", ClaimStatus.PARTIALLY_SUPPORTED, "single_source_direct"),

        # 3. Genuine Logical Inference (numeric bounds & semantic entailment) -> PARTIALLY_SUPPORTED (5)
        ("NovaBook Pro weighs under 2 kg.", ClaimStatus.PARTIALLY_SUPPORTED, "logical_inference_bound"),
        ("NovaBook Pro battery runtime exceeds 10 hours.", ClaimStatus.PARTIALLY_SUPPORTED, "logical_inference_bound"),
        ("NovaBook Pro chassis uses recycled aluminum frame.", ClaimStatus.PARTIALLY_SUPPORTED, "logical_inference_paraphrase"),
        ("NovaBook Pro features a Mini-LED screen.", ClaimStatus.PARTIALLY_SUPPORTED, "logical_inference_paraphrase"),
        ("NovaBook Pro ships with a 1TB NVMe storage.", ClaimStatus.PARTIALLY_SUPPORTED, "logical_inference_paraphrase"),

        # 4. Outdated Sources Only -> PARTIALLY_SUPPORTED (3)
        ("NovaBook Pro runs PCIe Gen 3 storage lanes.", ClaimStatus.PARTIALLY_SUPPORTED, "outdated_only"),
        ("NovaBook Pro ships with Bluetooth 4.2 dual-band module.", ClaimStatus.PARTIALLY_SUPPORTED, "outdated_only"),
        ("NovaBook Pro uses DDR4 replaceable memory slots.", ClaimStatus.PARTIALLY_SUPPORTED, "outdated_only"),

        # 5. Contradictory Evidence -> CONTRADICTED (9)
        ("NovaBook Pro battery runtime reaches 18 hours in video playback.", ClaimStatus.CONTRADICTED, "contradictory_numeric"),
        ("NovaBook Pro battery runtime reaches 12 hours in lab stress testing.", ClaimStatus.CONTRADICTED, "contradictory_numeric"),
        ("NovaBook Pro display peak brightness reaches 1600 nits.", ClaimStatus.CONTRADICTED, "contradictory_numeric"),
        ("NovaBook Pro display peak brightness reaches 950 nits.", ClaimStatus.CONTRADICTED, "contradictory_numeric"),
        ("NovaBook Pro supports Thunderbolt 4 ports.", ClaimStatus.CONTRADICTED, "contradictory_polarity"),
        ("NovaBook Pro features an OLED touchscreen panel.", ClaimStatus.CONTRADICTED, "contradictory_exclusive_term"),
        ("NovaBook Pro battery cells are modular and removable.", ClaimStatus.CONTRADICTED, "contradictory_exclusive_term"),
        ("NovaBook Pro includes a built-in 5G modem.", ClaimStatus.CONTRADICTED, "misleading_refuted_rumor"),
        ("NovaBook Pro supports 140W solar wireless charging.", ClaimStatus.CONTRADICTED, "misleading_refuted_rumor"),

        # 6. Contrast / Entity-Swap Misleading Excerpts -> UNVERIFIED (4)
        ("NovaBook Pro costs $899.", ClaimStatus.UNVERIFIED, "misleading_entity_swap"),
        ("NovaBook Pro supports eSIM dual-band.", ClaimStatus.UNVERIFIED, "misleading_entity_swap"),
        ("Competitor Air features an OLED touchscreen panel.", ClaimStatus.UNVERIFIED, "misleading_wrong_subject"),
        ("Competitor Air weighs 1.55 kg.", ClaimStatus.UNVERIFIED, "misleading_wrong_subject"),

        # 7. Difficult Topic-Similarity & Same-Subject Non-Supporting Negatives -> UNVERIFIED (18)
        ("NovaBook Pro anechoic chamber review rated battery as modular.", ClaimStatus.UNVERIFIED, "topic_similarity_negative_regression"),
        ("NovaBook Pro fan acoustics stay below 15 dBA under full load.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro keyboard switches are hot-swappable optical switches.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro keyboard travel measures exactly 2.5 millimeters.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro webcam supports 8K 120fps studio tracking.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro Mini-LED display supports stylus tilt pressure.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro Wi-Fi 7 adapter includes dual Ethernet failover.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro thermal vents include copper vapor-chamber fins.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro recycled aluminum chassis passes drop tests from 3 meters.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro four-speaker spatial audio outputs 110 decibels.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro NVMe solid-state drive reaches 14000 MB/s read speeds.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro haptic touchpad doubles as a secondary numeric keypad.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro Ubuntu 24.04 build ships with encrypted ZFS root.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro magnetic 96W power adapter includes braided titanium cable.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro warranty covers accidental liquid submersion free of charge.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
        ("NovaBook Pro has a dual sapphire crystal rear display.", ClaimStatus.UNVERIFIED, "unsupported"),
        ("NovaBook Pro includes a liquid-nitrogen cooling loop.", ClaimStatus.UNVERIFIED, "unsupported"),
        ("NovaBook Pro rear display clutch illuminates notifications.", ClaimStatus.UNVERIFIED, "topic_similarity_negative"),
    ]

    claim_texts = [c[0] for c in labeled_claims]
    claims, contradictions = pipeline.extract_associate_and_verify(
        task_id=task_id,
        question="NovaBook Pro benchmark",
        sources=sources,
        candidate_claims=claim_texts,
    )
    by_text = {c.claim_text: c for c in claims}

    classes = [s.value for s in ClaimStatus]
    confusion: Dict[str, Dict[str, int]] = {
        exp: {pred: 0 for pred in classes} for exp in classes
    }
    class_stats: Dict[str, Dict[str, int]] = {c: {"tp": 0, "fp": 0, "fn": 0} for c in classes}

    correct = 0
    rows = []
    failures = []
    for text, expected, bucket in labeled_claims:
        predicted = by_text[text].verification_status
        confusion[expected.value][predicted.value] += 1
        is_ok = predicted == expected
        if is_ok:
            correct += 1
            class_stats[expected.value]["tp"] += 1
        else:
            class_stats[expected.value]["fn"] += 1
            class_stats[predicted.value]["fp"] += 1
            failures.append({
                "claim": text,
                "bucket": bucket,
                "expected": expected.value,
                "predicted": predicted.value,
                "note": by_text[text].verification_note,
            })
        rows.append({
            "claim": text,
            "bucket": bucket,
            "expected": expected.value,
            "predicted": predicted.value,
            "support_type": by_text[text].support_type.value,
            "correct": is_ok,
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
        "confusion_matrix": confusion,
        "per_class_metrics": per_class,
        "misclassifications": failures,
    }


async def run_live_validation() -> Dict[str, Any]:
    port = 8012
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BENNIE_MODEL_PROVIDER"] = "api"
    env["BENNIE_API_BASE"] = "http://127.0.0.1:11434/v1"
    env["BENNIE_MODEL_NAME"] = "qwen2.5:3b"
    env["BENNIE_EMBEDDING_PROVIDER"] = "ollama"
    env["BENNIE_EMBEDDING_MODEL"] = "qwen2.5:3b"

    # 1. Instrumented TaskRunner run AFTER Phase 6.7 optimizations (same target & prompt as BEFORE baseline)
    os.environ["BENNIE_MODEL_PROVIDER"] = "api"
    os.environ["BENNIE_API_BASE"] = "http://127.0.0.1:11434/v1"
    os.environ["BENNIE_MODEL_NAME"] = "qwen2.5:3b"
    await init_db()

    after_tid = f"after_bench_{uuid.uuid4().hex[:6]}"
    after_instr = "Inspect https://quotes.toscrape.com/ and extract visible quotes from the page."
    await TaskRepository.create_task(after_tid, after_instr, after_instr, TaskType.RESEARCH)
    after_runner = TaskRunner(task_id=after_tid, instruction=after_instr, target_url="https://quotes.toscrape.com/")
    try:
        await asyncio.wait_for(after_runner.run(), timeout=120.0)
        timed_out_after = False
    except asyncio.TimeoutError:
        after_runner.cancel()
        timed_out_after = True

    after_task = await TaskRepository.get_task(after_tid)
    await BrowserManager.get_instance().close()

    # 2. Second unfamiliar public website test with real qwen2.5:3b multi-page navigation + extraction
    second_tid = f"books_bench_{uuid.uuid4().hex[:6]}"
    second_instr = "Open https://books.toscrape.com/ navigate into the Travel category or first book listing and extract book titles and prices."
    await TaskRepository.create_task(second_tid, second_instr, second_instr, TaskType.RESEARCH)
    second_runner = TaskRunner(task_id=second_tid, instruction=second_instr, target_url="https://books.toscrape.com/")
    try:
        await asyncio.wait_for(second_runner.run(), timeout=140.0)
        timed_out_second = False
    except asyncio.TimeoutError:
        second_runner.cancel()
        timed_out_second = True

    second_task = await TaskRepository.get_task(second_tid)
    await BrowserManager.get_instance().close()

    # 3. Full live FastAPI + Playwright UI walkthrough on port 8012
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    ui_results: Dict[str, Any] = {
        "server_url": base_url,
        "screenshots": [],
        "after_benchmark_task": {
            "task_id": after_tid,
            "timed_out": timed_out_after,
            "final_status": after_task.status.value if after_task else None,
            "steps_count": len(after_task.steps) if after_task else 0,
            "step_actions": [s.action_type for s in after_task.steps] if after_task else [],
            "evidence_count": len(after_task.evidence) if after_task else 0,
            "result_summary": after_task.result_summary if after_task else None,
            "metrics": after_runner.metrics,
        },
        "second_public_website_task": {
            "task_id": second_tid,
            "target_url": "https://books.toscrape.com/",
            "timed_out": timed_out_second,
            "final_status": second_task.status.value if second_task else None,
            "steps_count": len(second_task.steps) if second_task else 0,
            "step_actions": [s.action_type for s in second_task.steps] if second_task else [],
            "evidence_count": len(second_task.evidence) if second_task else 0,
            "result_summary": second_task.result_summary if second_task else None,
            "metrics": second_runner.metrics,
        },
    }

    try:
        healthy = False
        async with httpx.AsyncClient(timeout=5.0) as client:
            for _ in range(30):
                try:
                    r = await client.get(f"{base_url}/api/health")
                    if r.status_code == 200:
                        ui_results["health"] = r.json()
                        healthy = True
                        break
                except Exception:
                    await asyncio.sleep(0.4)
            if not healthy:
                raise RuntimeError("Uvicorn server did not become healthy in time")

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": 1366, "height": 860})
            page = await context.new_page()

            await page.goto(base_url, wait_until="networkidle")
            await page.wait_for_timeout(500)
            ui_results["home_badge"] = await page.locator("#systemStatusBadge").inner_text()

            # View completed quotes task inside UI workspace
            await page.click('.nav-item[data-tab="tasks"]')
            await page.wait_for_timeout(600)
            await page.evaluate(f"viewTaskDetails('{after_tid}')")
            await page.wait_for_timeout(800)
            shot1 = SHOTS_DIR / "01_completed_quotes_workspace.png"
            await page.screenshot(path=str(shot1), full_page=True)
            ui_results["screenshots"].append(str(shot1.relative_to(ROOT_DIR)))
            ui_results["quotes_workspace_url_display"] = await page.locator("#browserUrlDisplay").inner_text()

            # View second website task inside UI workspace
            await page.click('.nav-item[data-tab="tasks"]')
            await page.wait_for_timeout(500)
            await page.evaluate(f"viewTaskDetails('{second_tid}')")
            await page.wait_for_timeout(800)
            shot2 = SHOTS_DIR / "02_books_workspace.png"
            await page.screenshot(path=str(shot2), full_page=True)
            ui_results["screenshots"].append(str(shot2.relative_to(ROOT_DIR)))

            # Memory UI check: create -> retrieve via stemmed query -> capture screenshot -> delete
            await page.click('.nav-item[data-tab="memory"]')
            await page.wait_for_timeout(400)
            mem_text = f"Prefer window seats and refundable fares on domestic flights ({uuid.uuid4().hex[:6]})"
            await page.fill("#newMemoryContent", mem_text)
            await page.fill("#newMemoryDomain", "flights.example.com")
            await page.click('#addMemoryForm button[type="submit"]')
            await page.wait_for_timeout(600)
            await page.fill("#memorySearchInput", "window seat refund airfare")
            await page.click("#retrieveMemoryBtn")
            await page.wait_for_timeout(600)
            ui_results["memory_ui_stemmed_match"] = mem_text in (await page.locator("#memoriesList").inner_text())
            shot3 = SHOTS_DIR / "03_memory_ui_improved.png"
            await page.screenshot(path=str(shot3), full_page=True)
            ui_results["screenshots"].append(str(shot3.relative_to(ROOT_DIR)))
            del_btn = page.locator(".memory-card-item", has_text=mem_text).locator("button", has_text="Delete")
            if await del_btn.count() > 0:
                await del_btn.first.click()
                await page.wait_for_timeout(400)

            await browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    return ui_results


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
