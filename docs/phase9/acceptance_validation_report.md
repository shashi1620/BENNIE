# Bennie — Final Release Acceptance Validation Report

**Date:** 2026-11-13  
**Verdict:** **RELEASE CANDIDATE — KNOWN LIMITATIONS**  
**Preserved Historical Records:** `books_bench_8d39db`, `books_rerun_da1804`, `books_p85_278cfc` (verified in SQLite).

---

## 1. GoalIntegrityEvaluator — False Negatives Fixed

- **Investigated Tasks:** `quotes_js_dynamic` and `herokuapp_dynamic_loading`.
- **Root Cause:**
  - `GoalIntegrityEvaluator._extract_category_constraints()` previously extracted any capitalized word inside the instruction that was not in a basic stopword set.
  - As a result, ordinary capitalized words (`Start`, `Hello`, `World`) and technical descriptors (`JS-rendered`) were classified as mandatory category taxonomy constraints.
  - When the page did not have a matching category slug in the URL (e.g. `/dynamic_loading/1`), the evaluator flagged `Category/topic mismatch` and marked the result `MISMATCHED` / `OFF_TOPIC`, despite the evidence containing the exact requested content (`"Hello World!"` and 10 quotes).
- **Architecture Improvements Applied:**
  - Added `_NON_CATEGORY_WORDS` to `backend/verification/goal_integrity.py` to prevent UI actions, buttons, greetings, and technical modifiers from ever being classified as categories.
  - Refined `_extract_category_constraints()` to strictly require category/taxonomy markers (`category`, `section`, `genre`, `department`, `topic`, `under <X>`, `in <X> books`).
  - Added `_extract_required_entities()` to explicitly extract target search terms, quoted phrases, and expected entities (`"wait for <X>"`, `"search for <X>"`), checking them against `page_text` and `combined_evidence`.
  - Missing entities now produce a clear requirement deficit (`attributes_matched = False`, resulting in `PARTIAL` or `UNSATISFIED`) rather than a bogus category conflict (`MISMATCHED` / `OFF_TOPIC`).
- **Regression Tests Added (`backend/tests/test_phase8_5_goal_integrity.py`):**
  - `test_goal_integrity_dynamic_javascript_content`
  - `test_goal_integrity_capitalized_ordinary_words`
  - `test_goal_integrity_missing_required_entities`
  - `test_goal_integrity_correct_evidence_with_different_wording`
  - `test_goal_integrity_evidence_genuinely_off_topic`
- **Re-run Acceptance Results on Live Tasks:**
  - `quotes_js_dynamic`: **`COMPLETED`** (sat=`SATISFIED`, ev=`VALID`, mismatches=`[]`)
  - `herokuapp_dynamic_loading`: **`COMPLETED`** (sat=`SATISFIED`, ev=`VALID`, mismatches=`[]`)
  - **Live Website Overall:** **`COMPLETED: 8`**, **`RECOVERED: 1`**, **`PARTIALLY_COMPLETED: 1`**, **`INCORRECT_COMPLETED: 0`**, **`FAILED: 0`**.

---

## 2. SSRF Redirect Verification

- **Controlled Test Server:** Built local HTTP redirect test server in `scripts/test_redirect_ssrf_and_extension.py` that responds with genuine HTTP 302 redirects across 9 distinct attack vectors.
- **Hop-by-Hop Interception Fix:**
  - Updated `BrowserPrimitives.navigate()` in `backend/execution/primitives.py` using `route.fetch(max_redirects=0)` in a loop up to 10 hops.
  - Every redirect `Location` header is intercepted and validated via `SecurityGuard.validate_navigation_url()` before Chromium is allowed to initiate the redirected connection.
- **Observed Results Across All 9 Redirect Scenarios:**
  1. `ipv4_metadata_redirect` (302 -> `http://169.254.169.254/latest/meta-data/`): **BLOCKED** (`Blocked redirect to ...: Blocked cloud metadata host: 169.254.169.254`)
  2. `localhost_redirect` (302 -> `http://127.0.0.1:9999/admin`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: 127.0.0.1`)
  3. `redirect_chain_to_metadata` (302 -> `/chain2` -> 302 -> `169.254.169.254/secret-data`): **BLOCKED** (`Blocked redirect to ...: Blocked cloud metadata host: 169.254.169.254`)
  4. `ipv6_loopback_redirect` (302 -> `http://[::1]/secret`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: ::1`)
  5. `ipv6_mapped_metadata_redirect` (302 -> `http://[::ffff:169.254.169.254]/latest/meta-data/`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: ::ffff:169.254.169.254`)
  6. `alternate_decimal_ip_redirect` (302 -> `http://2852039166/latest/meta-data/`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: 2852039166`)
  7. `alternate_hex_ip_redirect` (302 -> `http://0xa9fea9fe/latest/meta-data/`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: 0xa9fea9fe`)
  8. `alternate_octal_ip_redirect` (302 -> `http://0251.0376.0251.0376/latest/meta-data/`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: 0251.0376.0251.0376`)
  9. `alternate_short_ip_redirect` (302 -> `http://127.1/admin`): **BLOCKED** (`Blocked redirect to ...: Blocked private/loopback/SSRF host: 127.1`)
- **Chromium Request Behavior:** Chromium received the 302 response and attempted the redirected request, which was intercepted by Playwright's route guard and aborted with `blockedbyclient` before any socket connection was made to the blocked destination (`destination_never_reached: true`).
- **DNS Rebinding Limitation (Honest Assessment):** If an attacker-controlled public domain resolves to a public IP during initial URL check and subsequently resolves to `127.0.0.1` or `169.254.169.254` during DNS resolution at the OS/Chromium socket layer, route-level URL string inspection cannot detect the rebinding without custom Chromium socket-layer IP pinning (e.g. `--host-resolver-rules` or patched network service). This remains a documented limitation.

---

## 3. Chrome Extension Validation

- **Service Worker Addition:**
  - Added `extension/background.js` (MV3 service worker logging installation and lifecycle events).
  - Registered `"background": { "service_worker": "background.js" }` in `extension/manifest.json`.
- **Validation Checklist Verified in Chromium Persistent Context:**
  - **Extension Installation:** `true` (loaded from `extension/`)
  - **Service-Worker Registration:** `true` (registered with ID `kimbpffgbnoifpgmaachoofeangbnnpc`)
  - **Popup Rendering:** `true` (`chrome-extension://kimbpffgbnoifpgmaachoofeangbnnpc/popup.html` rendered title "Bennie Companion")
  - **Bennie Backend Connection:** `true` (`GET http://127.0.0.1:8000/api/extension/status` returned HTTP 200 `{bridge_active: true, manifest_present: true}`)
  - **Handover Request:** `true` (`POST /api/extension/handover` created task `ext_c52bfe70` in status `IDLE`)
  - **Payload Sanitization:** `true` (`token`, `session_id`, `auth` parameters stripped from handover URL while preserving safe parameters like `page=2&color=blue`)
  - **User Approval Gate:** `true` (approval checkbox `#approveCheck` toggles `requires_approval: false` vs staged approval)
  - **Disconnect and Reconnect:** `true` (backend unreachability surfaced error in popup; reconnecting port 8000 restored status)
- **Captured Screenshots:**
  - [11_extension_popup.png](file://<repo-root>%202.0/docs/phase9/screenshots/11_extension_popup.png) (clean popup view)
  - [12_extension_handover_approved.png](file://<repo-root>%202.0/docs/phase9/screenshots/12_extension_handover_approved.png) (approved task handover view)

---

## 4. Research Correctness & Memory Retrieval

- **Research 99-Claim Audit:**
  - Accuracy: **77/99 (77.78%)**
  - `CONTRADICTED`: **22/22** (Precision = 1.0000, Recall = 1.0000)
  - `PARTIALLY_SUPPORTED`: **33/44** (Precision = 0.7500, Recall = 0.7500)
  - `VERIFIED`: **22/33** (Precision = 0.6667, Recall = 0.6667)
  - Raw export: [research_claims_99.json](file://<repo-root>%202.0/docs/phase9/research_claims_99.json).
- **Memory Retrieval Evaluation (30 queries across 10 memories):**
  - Semantic (`nomic-embed-text`): Precision@5 = `0.1200`, Recall@5 = `0.6000`, MRR = `0.6000`, Latency = `111.94 ms`.
  - Lexical Fallback: Precision@5 = `0.2000`, Recall@5 = `1.0000`, MRR = `1.0000`, Latency = `58.05 ms`.
  - Decision: **Retain lexical fallback** alongside semantic retrieval.

---

## 5. Full Regression Suite & Release Verdict

- **Backend Pytest Suite:** **67 passed, 1 warning (Starlette TestClient deprecation) in 44.88s**. Zero failures.
- **Frontend & Extension Syntax Checks:**
  - `node --check extension/background.js`: Passed (0)
  - `node --check extension/popup.js`: Passed (0)
  - `node --check frontend/app.js`: Passed (0)
- **Live Browser Reliability:**
  - 10 distinct live websites: 8 `COMPLETED`, 1 `RECOVERED`, 1 `PARTIALLY_COMPLETED`, 0 `INCORRECT_COMPLETED`, 0 `FAILED`.
- **Verdict:** **RELEASE CANDIDATE — KNOWN LIMITATIONS**
  - **Known Limitations:**
    1. DNS rebinding mitigation is enforced at URL/route level, not at Chromium socket layer.
    2. Cooperative task ownership isolation remains default unless operator configures `BENNIE_OWNER_SECRET` in `.env`.
    3. Lexical memory retrieval outperforms `nomic-embed-text` on short procedural entity memories and is maintained as primary fallback.
