# Bennie Phase 8.5 — Model & Routing Evaluation

## 1. Leak-Free Evaluation Suite
- **Dataset:** `training/evaluation/phase8_5_cases.py` (**54** held-out cases across navigation, form filling, submission, observation/extraction, and completion).
- **Leakage Check:** Verified against the **9** training goals in `training/datasets/train.jsonl` — **`0` overlaps**.
- **Metrics:** Added `invalid_action_count` and `invalid_action_rate` to `training/evaluation/evaluator.py` (`ModelOptimizationEvaluator`) alongside `schema_validity_rate`, `action_accuracy`, `target_grounding_accuracy`, `avg_latency_ms`, `p95_latency_ms`, and `process_rss_mb`.

## 2. Live Benchmark Results (`scripts/evaluate_phase8_5.py`)

| Candidate | Schema Valid | Invalid Action Rate | Action Accuracy | Target Grounding Accuracy | Avg Latency (ms) | P95 Latency (ms) | RSS (MB) | Failures |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `LocalHeuristicProvider` | 1.0000 (54/54) | 0.0000 | 1.0000 (54/54) | 0.9722 (35/36) | 0.04 | 0.10 | 58.52 | 1 (`sub_02_go` target id `5` vs `6`) |
| `Ollama(qwen2.5:3b)` | 1.0000 (54/54) | 0.0000 | 0.6296 (34/54) | 0.8108 (30/37) | 7428.22 | 9311.62 | 63.62 | 20 |
| `ModelRouter(auto)` | 1.0000 (54/54) | 0.0000 | 0.6296 (34/54) | 0.8108 (30/37) | 7422.48 | 9395.07 | 63.62 | 20 |

### Router Telemetry (`ModelRouter(auto)`)
- `policy`: `auto`
- `primary_provider`: `APIModelProvider` (`qwen2.5:3b`)
- `fallback_provider`: `LocalHeuristicProvider` (`deterministic_local_heuristic`)
- `circuit_open`: `false`
- `consecutive_primary_failures`: `0`
- `calls_by_provider`: `{"APIModelProvider": 54}`
- `fallbacks_triggered`: `0`
- `last_route_reason`: `primary_healthy`

## 3. Error Analysis (`qwen2.5:3b`)
All **20** failures from `qwen2.5:3b` were schema-valid (`invalid_action_rate = 0.0`) but semantically suboptimal action choices:
- **8/8 `fill_*` misses:** Predicted `click` (often on an adjacent element ID) instead of `fill`/`type`.
- **8/8 `fin_*` misses:** Predicted `extract_text` (6 cases) or `click` (2 cases) when evidence was already sufficient to `finish`.
- **3 `obs_*` misses:** Predicted `click` (2 cases) or `wait_for_element` (1 case) instead of `extract_text`.
- **1 `sub_06_enter_no_btn` miss:** Predicted `click` on target `7` instead of `press_key`.

## 4. Automated Test Verification
- `test_54_example_leak_free_routing_evaluation_and_fallback`: **PASSED**
- `test_phase8_model_router_fallback_and_circuit_breaker`: **PASSED**

