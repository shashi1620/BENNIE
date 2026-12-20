# BENNIE — Exhibition Demo Guide

**Project:** BENNIE — On Device Visual Perception for Light-Weight Browser Agents  
**Target Machine:** Apple M1, 8 GB RAM (Local Ollama + FastAPI + Playwright Chromium)

---

## 1. Pre-Demo Startup Check
1. Verify Ollama is running and models are present:
   ```bash
   ollama list
   # Expected: qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text:latest
   ```
2. Start the BENNIE FastAPI backend on port `8011`:
   ```bash
   BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8011
   ```
3. Open `http://127.0.0.1:8011/` in Chrome/Chromium and click **Continue as guest**.

---

## 2. Reproducible Live Exhibition Sequence

### Demo A — Chat Mode Separation (No Browser Launched)
1. Switch the segmented toggle to **Chat**.
2. Ask: `"What is the difference between TCP and UDP?"` → **Expected:** Direct local `qwen2.5:3b` conversational reply; no browser task created.
3. Ask: `"Find current weather in Bengaluru."` → **Expected:** Polite redirection asking the user to switch to **Work Mode**.

### Demo B — Work Mode: Official Documentation & Source Provenance
1. Switch to **Work**.
2. Submit: `"Find official React documentation and summarize its main topics."`
3. **Expected:** `Completed` Result Card showing React overview from `https://react.dev/` (or `https://react.dev/learn`) with clickable **Sources** link.

### Demo C — Work Mode: Live Weather Extraction
1. Click **+ New Task** (demonstrating clean task isolation — previous Result Card clears).
2. Submit: `"Find current weather in Bengaluru."`
3. **Expected:** `Completed` Weather Result Card (`Bengaluru`, live temperature in `°C`, `wttr.in` source).

### Demo D — Work Mode: Honest Partial Comparison (Evidence Integrity Gate)
1. Click **+ New Task**.
2. Submit: `"Compare Python and Java based on performance, syntax and use cases."`
3. **Expected:** Structured comparison table showing verified cells and `"Missing evidence"` where unverified, with status `Partial` (demonstrating BENNIE refuses to fabricate missing dimensions).

### Demo E — Visual Perception Benchmark Evidence
- Present `VISUAL_PERCEPTION_BENCHMARK_REPORT.md` and `BENNIE_EXPERIMENTAL_RESULTS.csv`: DOM-only (`66.7%`, `61.7 ms` median) vs. Hybrid DOM+Vision (`76.7%`, `120.1 ms` median, `23.3%` `qwen2.5vl:3b` fallback).
