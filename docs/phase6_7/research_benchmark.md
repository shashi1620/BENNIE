# Bennie Phase 6.7 — Research Evidence Verification Benchmark

**Validation Date:** 2026-11-12  
**Command:** `python3 scripts/benchmark_phase6_7.py benchmarks`  
**Automated Regression Test:** [`test_phase6_7_research_topic_similarity_vs_evidence_and_inference`](file://<repo-root>%202.0/backend/tests/test_phase6_7_dispatch_and_verification.py#L225-L274)

---

## 1. Fixes Addressing Phase 6.5 Verification Gaps ([pipeline.py](file://<repo-root>%202.0/backend/research/pipeline.py))

1. **Known Regression Fixed (`"NovaBook Pro anechoic chamber review rated battery as modular."`):**
   - Previously classified falsely as `PARTIALLY_SUPPORTED` (`INFERENCE`) because shared context tokens (`NovaBook Pro`, `anechoic`, `chamber`) exceeded `0.45`.
   - [`ResearchPipeline._extract_predicate_tokens()`](file://<repo-root>%202.0/backend/research/pipeline.py#L316-L343) and [`_predicate_overlap()`](file://<repo-root>%202.0/backend/research/pipeline.py#L361-L388) isolate the claim's asserted predicate/tail core (`rated battery modular`) from shared topic/subject anchors (`NovaBook Pro anechoic chamber`), classifying topic-only matches cleanly as **`UNVERIFIED` / `UNSUPPORTED`**.
2. **Subject-Entity Consistency Guard (`_subjects_compatible`):** Prevents statements about another product/subject (e.g., `"Competitor Air features an OLED touchscreen panel."`) from matching `"NovaBook Pro features an OLED touchscreen panel."`.
3. **Numeric Bound Entailment & Contradiction (`_check_numeric_entailment`):** Distinguishes valid quantitative inference (`"weighs under 2 kg"` entailed by `"1.55 kg"` -> `INFERENCE` / `PARTIALLY_SUPPORTED`) from genuine bound contradictions.
4. **Throughput vs Storage Unit Separation (`_unit_category`):** Separated `"MB/s"` / `"GB/s"` (`throughput`) from `"TB"` / `"GB"` (`storage`) so SSD speed claims do not falsely contradict capacity sentences (`"1TB"`).
5. **Candidate Proposition Preservation:** Caller-supplied `candidate_claims` are no longer dropped by fuzzy near-duplicate sentence collapsing or the `[:18]` auto-extraction cap.

---

## 2. Expanded 55-Claim Controlled Evaluation

Expanded from **15** claims (Phase 6.5) to **55** labeled claims covering: direct multi-source corroboration (`10`), single-source direct (`6`), logical inference bounds/paraphrases (`5`), outdated sources only (`3`), numeric/polarity/exclusive/rumor contradictions (`9`), entity-swap/wrong-subject misleading excerpts (`4`), and difficult same-topic negatives (`18`, including `"anechoic chamber review rated battery as modular"`).

### Overall Summary
- **Total Claims:** `55`
- **Exact Classification Matches:** **`54 / 55`**
- **Overall Accuracy:** **`98.18%`** (up from `93.33%` on the 15-claim Phase 6.5 set)
- **Cross-Source Contradictions Detected:** `4`

### 4×4 Confusion Matrix (`Rows = Expected`, `Columns = Predicted`)

| Expected \ Predicted | `VERIFIED` | `PARTIALLY_SUPPORTED` | `CONTRADICTED` | `UNVERIFIED` |
|---|---:|---:|---:|---:|
| **`VERIFIED`** (10) | **10** | 0 | 0 | 0 |
| **`PARTIALLY_SUPPORTED`** (14) | 0 | **14** | 0 | 0 |
| **`CONTRADICTED`** (9) | 0 | 0 | **9** | 0 |
| **`UNVERIFIED`** (22) | 0 | 1 | 0 | **21** |

### Per-Class Precision & Recall

| Claim Class | TP | FP | FN | Precision | Recall |
|---|---:|---:|---:|---:|---:|
| `VERIFIED` | 10 | 0 | 0 | `1.0000` | `1.0000` |
| `PARTIALLY_SUPPORTED` | 14 | 1 | 0 | `0.9333` | `1.0000` |
| `CONTRADICTED` | 9 | 0 | 0 | `1.0000` | `1.0000` |
| `UNVERIFIED` | 21 | 0 | 1 | `1.0000` | `0.9545` |

---

## 3. Single Observed Misclassification (`1 / 55`)

- **Claim:** `"NovaBook Pro supports eSIM dual-band."` (`expected: UNVERIFIED`, `predicted: PARTIALLY_SUPPORTED`)
- **Cause:** Outdated 2020/2021 sources contained `"NovaBook Pro ships with Bluetooth 4.2 dual-band module."`; shared compound `"dual-band"` + `"novabook pro"` matched the outdated sources as inferential support without checking `eSIM` entity specificity cleanly. All `21` other negative claims (including `"anechoic chamber review rated battery as modular"`) were correctly classified as `UNVERIFIED`.

