# BENNIE — Visual Perception Benchmark Report

**Project Title:** On Device Visual Perception for Light-Weight Browser Agents  
**Project Name:** BENNIE  
**Hardware:** Apple M1, 8 GB Unified Memory (macOS)  
**Local Models:** `qwen2.5:3b` (1.9 GB), `qwen2.5vl:3b` (3.2 GB), `nomic-embed-text:latest` (274 MB) via Ollama  
**Repository Checkpoint:** branch `recovery-parts-a-to-f`, commit `bf5a5b8a`  

---

## 1. Benchmark Methodology
We evaluated element grounding across **30 independently annotated target-identification cases** (`C01`–`C30`) on a controlled Playwright-rendered HTML testbed (`1280×800` viewport) covering 9 interface categories:
- Buttons (`C01`–`C04`)
- Hyperlinks (`C05`–`C08`)
- Text input fields (`C09`–`C12`, including unlabeled input)
- Dropdown menus (`C13`–`C15`)
- Checkboxes (`C16`–`C18`)
- Icon-only SVG controls with empty DOM text/labels (`C19`–`C22`)
- Visually similar repeated controls (`C23`–`C25`)
- Dynamic interface changes (`C26` modal, `C27` banner)
- Visual-context controls (`C28`–`C30`)

Ground-truth bounding boxes `(x, y, width, height)` were captured directly via `getBoundingClientRect()`. A prediction was counted as matched when `IoU >= 0.30` or the predicted bounding-box center fell inside the ground-truth box. Raw per-case results are recorded in [BENNIE_EXPERIMENTAL_RESULTS.csv](BENNIE_EXPERIMENTAL_RESULTS.csv).

---

## 2. Perception Modes Compared
1. **Mode A — DOM-Only Perception (Implemented & Active):** `DOMExtractor.extract_interactive_elements` (Oculus) + `GroundingResolver.resolve_target` (Crosshair), evaluated on all **30/30** cases.
2. **Mode B — Vision-Only Perception (Implemented in `VisionProvider`, Evaluated on n=9 Stratified Subset):** `VisionProvider.analyze_screenshot` using local `qwen2.5vl:3b` with `dom_summary=""` (`timeout_s=90.0`). Because each vision call took `26.6s–91.2s` on M1 8 GB RAM, 9 stratified cases were run and the remaining 21 vision-only cases are marked `NOT TESTED` (empty in CSV).
3. **Mode C — Hybrid DOM-First with Conditional Vision Fallback (Evaluated on n=30):** Runs Mode A first; invokes `qwen2.5vl:3b` only when DOM grounding fails or confidence `< 0.5`, then maps the returned bounding box via `GroundingResolver` coordinate fallback. *(Note: `VisionProvider` is implemented and tested here, while live `TaskRunner` target resolution currently uses DOM-first grounding with `VisionProvider` integration remaining **PARTIALLY IMPLEMENTED** in `BrowserPrimitives`.)*

---

## 3. Quantitative Results

| Metric | DOM-Only (`n=30`) | Vision-Only (`n=9` subset) | Hybrid DOM+Vision (`n=30`) |
|---|---:|---:|---:|
| **Grounding Accuracy** | **66.7%** (20/30) | **44.4%** (4/9) | **76.7%** (23/30) |
| **Mean Latency** | **93.03 ms** | **70,423.10 ms** | **17,242.75 ms** |
| **Median Latency** | **61.68 ms** | **83,853.19 ms** | **120.10 ms** |
| **P95 Latency** | **262.20 ms** | **91,155.93 ms** | **90,439.10 ms** |
| **Vision Fallback Rate** | 0.0% | 100.0% | **23.3%** (7/30) |

![Grounding Accuracy Comparison](research_charts/accuracy_comparison.svg)

![Perception Latency Comparison](research_charts/latency_comparison.svg)

---

## 4. Key Scientific Findings & Limitations
- **DOM-first is fast and reliable for semantic controls:** DOM-only achieved `100%` accuracy on standard buttons, links, dropdowns, checkboxes, and dynamic modal/banner controls in `< 100 ms` median latency.
- **Hybrid fallback adds +10.0 percentage points accuracy:** Conditional `qwen2.5vl:3b` fallback recovered `C19` (search icon), `C22` (close icon), and `C28` (blue Cloud Tier card) where DOM-only failed (`0/4` on icon-only controls), lifting overall accuracy from `66.7%` to `76.7%` while keeping median latency at `120.10 ms`.
- **Visually similar elements (`C23`–`C25`) remain a failure mode for confidence-gated DOM-first:** Because DOM matching found a matching text label (`"Add to Cart"` on the wrong sibling card) with high confidence, vision fallback was not triggered (`HYB=False`) even though Vision-only (`C23`) localized the right card.
- **Hardware bottleneck on 8 GB RAM:** Running `qwen2.5vl:3b` (3.2 GB) alongside `qwen2.5:3b` (1.9 GB) and Chromium caused `4/9` vision-only calls to hit the `90s` timeout under macOS swap pressure (`~6.0–6.3 GB` swap used).
