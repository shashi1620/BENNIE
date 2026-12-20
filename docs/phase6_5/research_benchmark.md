# Bennie Phase 6.5 — Research Verification Benchmark

**Benchmark Date:** 2026-11-11  
**Script:** `scripts/benchmark_phase6_5.py benchmarks`  
**Automated Suite:** `backend/tests/test_phase6_research.py` + `backend/tests/test_phase6_5_reliability.py`

---

## 1. Controlled Multi-Case Dataset Evaluation

Constructed a controlled 15-claim benchmark over 4 retrieved sources covering all 7 required verification scenarios:
1. Directly supported claims (2 current corroborating sources)
2. Partially supported claims (single current source)
3. Unsupported claims (fabricated specs)
4. Contradictory claims (numeric, polarity, and exclusive technical attribute conflicts such as `OLED` vs `IPS LCD`)
5. Outdated sources (`Archived 2020` / `Deprecated 2021` sources)
6. Misleading excerpts (contrast clause `"Competitor Beta costs $899, whereas NovaBook Pro costs $1599"` and debunked rumor `"Contrary to rumors..."`)
7. Same-topic non-supporting statements (keyboard/fan acoustics review vs fabricated acoustic/switch claims)

### Overall & Per-Class Metrics

- **Claims Evaluated:** `15`
- **Exact Classification Matches:** `14 / 15` (**Accuracy: `93.33%`**)
- **Cross-Source Contradictions Detected:** `3`

| Claim Class | TP | FP | FN | Precision | Recall |
|---|---|---|---|---|---|
| `VERIFIED` | 2 | 0 | 0 | `1.0000` | `1.0000` |
| `PARTIALLY_SUPPORTED` | 2 | 1 | 0 | `0.6667` | `1.0000` |
| `CONTRADICTED` | 4 | 0 | 0 | `1.0000` | `1.0000` |
| `UNVERIFIED` | 6 | 0 | 1 | `1.0000` | `0.8571` |

---

## 2. Case-by-Case Breakdown & Observed Failure

| Scenario Bucket | Claim | Expected | Predicted | Pass |
|---|---|---|---|---|
| Directly supported | `NovaBook Pro ships with 32GB unified memory.` | `VERIFIED` | `VERIFIED` | Yes |
| Directly supported | `NovaBook Pro includes a 14.2 inch Mini-LED display.` | `VERIFIED` | `VERIFIED` | Yes |
| Partially supported | `NovaBook Pro weighs 1.55 kg.` | `PARTIALLY_SUPPORTED` | `PARTIALLY_SUPPORTED` | Yes |
| Contrast clause exclusion | `NovaBook Pro costs $1599.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Outdated sources | `NovaBook Pro runs PCIe Gen 3 storage lanes.` | `PARTIALLY_SUPPORTED` | `PARTIALLY_SUPPORTED` | Yes |
| Contradictory numeric | `NovaBook Pro battery runtime reaches 18 hours in video playback.` | `CONTRADICTED` | `CONTRADICTED` | Yes |
| Contradictory polarity | `NovaBook Pro supports Thunderbolt 4 ports.` | `CONTRADICTED` | `CONTRADICTED` | Yes |
| Contradictory exclusive term | `NovaBook Pro features an OLED touchscreen panel.` | `CONTRADICTED` | `CONTRADICTED` | Yes |
| Misleading entity swap | `NovaBook Pro costs $899.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Misleading refuted rumor | `NovaBook Pro includes a built-in 5G modem.` | `CONTRADICTED` | `CONTRADICTED` | Yes |
| Unsupported | `NovaBook Pro has a sapphire crystal backplate.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Unsupported | `NovaBook Pro includes a liquid-nitrogen cooling loop.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Same-topic non-supporting | `NovaBook Pro fan acoustics stay below 15 dBA under full load.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Same-topic non-supporting | `NovaBook Pro keyboard switches are hot-swappable optical switches.` | `UNVERIFIED` | `UNVERIFIED` | Yes |
| Same-topic non-supporting | `NovaBook Pro anechoic chamber review rated battery as modular.` | `UNVERIFIED` | `PARTIALLY_SUPPORTED` | **No** |

### Exact Root Cause of the 1 Misclassification
For `"NovaBook Pro anechoic chamber review rated battery as modular."`, deterministic `INFERENCE` matching observed rare shared context tokens (`NovaBook`, `Pro`, `anechoic`, `chamber`, `review` -> `5 / 9 = 0.556 >= 0.45`) with `"NovaBook Pro keyboard travel and fan acoustics were measured in an anechoic chamber."` and conservatively classified it as `PARTIALLY_SUPPORTED` (`INFERENCE`), rather than `UNVERIFIED`. Notably, it did **not** falsely mark it `VERIFIED`.

