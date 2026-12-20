# BENNIE — Resource Utilization Report (Apple M1, 8 GB RAM)

**Project:** BENNIE  
**Hardware:** Apple M1, 8 GB Unified Memory  
**Measurement Tools:** `psutil` process RSS (`python`, `ollama`, `chromium`/`chrome`) and macOS `sysctl vm.swapusage`

---

## 1. Measured Memory & Swap Profile

| Execution State | Python RSS (MB) | Chromium RSS (MB) | Ollama RSS (MB) | macOS Swap Used (MB) | Sample Inference / Perception Latency |
|---|---:|---:|---:|---:|---:|
| **Idle Application** | 92.4 | — | 2,604.0 | 6,593.81 | — |
| **Reasoning Inference (`qwen2.5:3b`)** | 87.7 | — | 2,142.5 | 4,764.12 | 4.331 s (short prompt) |
| **DOM-Only Perception** | 146.5 | 1,474.5 | 2,079.9 | 4,700.12 | 61.68 ms (median) |
| **Vision-Assisted (`qwen2.5vl:3b`)** | 17.5 | 226.2 | 2,643.2 | 6,072.19 | 83,853.19 ms (median) |
| **Hybrid Execution (DOM + Conditional Vision)** | 39.3 | 345.4 | 2,745.7 | 6,303.38 | 120.10 ms (median) |

![Memory Utilization Chart](research_charts/memory_utilization.svg)

---

## 2. Bottlenecks & Practical Controls
1. **Dual-Model Swap Pressure:** Keeping `qwen2.5:3b` (1.9 GB) and `qwen2.5vl:3b` (3.2 GB) resident simultaneously on an 8 GB unified-memory Mac pushes macOS swap usage to `6.0–6.6 GB`, inflating `qwen2.5vl:3b` screenshot inference to `26.6–91.2s`.
2. **Existing Implemented Controls:**
   - `VisionProvider` (`backend/perception/vision_provider.py`) implements DOM-first gating (`should_use_vision_fallback`) and `ResourceEnforcer` memory-pressure shedding (reducing JPEG quality from `75` → `60` → `40`, and disabling vision at `CRITICAL` pressure).
   - In the 30-case benchmark, DOM-first gating restricted vision calls to `23.3%` (`7/30`) of targets, keeping median perception latency at `120.10 ms`.
3. **Limitation:** Energy consumption and battery savings were **NOT MEASURED** and are therefore not claimed.
