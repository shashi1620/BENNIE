# Bennie Phase 9 — Performance & Resource Efficiency Report

## 1. Target Hardware Profile (Observed)
- **Machine / CPU:** Apple M1 (`arm64`, 8 cores)
- **Unified RAM:** `8.0 GB`
- **Local LLM:** Ollama `qwen2.5:3b` (`3.1B` parameters, `Q4_K_M`, `1.8 GB` model file)
- **Local Fine-Tuning:** Disabled (`local_finetuning_feasible = false`; 8.0 GB < 16 GB minimum)

## 2. Measured Runtime & Latency Metrics (`scripts/evaluate_phase9.py`)
- **Database Initialization (`init_db()`):** `5.17 ms`
- **Python Process RSS (Start → Peak across 20 browser tasks + 54 routing evals + research + memory + UI):** `64.23 MB` → **`67.70 MB`** (excluding external Chromium & Ollama daemon processes)
- **Browser Observation Latency (DOM extraction avg across 20 tasks):** **`19.70 ms`**
- **Browser Execution Latency (avg across 20 tasks):** **`2647.12 ms`** (skewed by two 5s `<select>` timeout cases; median total task duration was **`769.50 ms`**)
- **Model Inference Latency (`qwen2.5:3b` on 54 held-out prompts):**
  - `Ollama(qwen2.5:3b)`: `avg = 7513.30 ms`, `p95 = 8498.57 ms`
  - `ModelRouter(auto)`: `avg = 5841.35 ms`, `p95 = 9097.04 ms`
  - `LocalHeuristicProvider`: `avg = 0.02 ms`, `p95 = 0.03 ms`
- **Live End-to-End Real-Website Task Latency (`qwen2.5:3b`):**
  - `quotes.toscrape.com`: `37678.63 ms` total (`29666.47 ms` model inference)
  - `books.toscrape.com` (Travel): `74854.20 ms` total (`69267.05 ms` model inference)

## 3. Phase 9 Efficiency Improvements
- **Active Runner Cleanup (`backend/api/routes.py`):** `_execute_runner_and_cleanup` pops completed/failed `TaskRunner` instances from `active_runners` in `finally`, preventing unbounded in-memory accumulation.
- **Fast-Fail `<select>` Timeout (`backend/execution/primitives.py`):** Added `timeout=5000` to `loc.select_option(...)` instead of waiting Playwright's default 30,000 ms on mismatched options.
- **Concurrency & Rate Guard (`backend/api/routes.py`):** Enforces `BENNIE_MAX_ACTIVE_TASKS=5` and `BENNIE_RATE_LIMIT_PER_MIN=30` to protect 8 GB unified memory from parallel Chromium/LLM exhaustion.

