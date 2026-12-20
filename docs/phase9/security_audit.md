# Bennie Phase 9 — Security & Privacy Audit

## 1. Threat Model & Implemented Controls

| Threat Vector | Control Implemented | File / Symbol |
| --- | --- | --- |
| Indirect prompt injection from webpages | Regex injection scanner (`inspect_untrusted_text`), `<untrusted_webpage_content>` boundary tags, and explicit instruction-hierarchy rule in LLM system prompt | `backend/safety/security.py`, `backend/models/provider.py` |
| Unsafe URL schemes & SSRF metadata | `validate_navigation_url` blocks `javascript:`, `data:`, `vbscript:`, `blob:`, control chars, and cloud metadata hosts (`169.254.169.254`, `metadata.google.internal`, `100.100.100.200`) | `backend/safety/security.py` |
| Download path traversal & executables | `sanitize_download_filename` strips directory paths, normalizes filenames, blocks `.exe`/`.bat`/`.cmd`/`.sh`/`.dmg`/`.pkg`/`.msi`/`.ps1`/`.vbs`/`.scr`, and verifies `is_relative_to(downloads_dir)` | `backend/safety/security.py`, `backend/execution/primitives.py` |
| High-risk unintended actions | `SecurityGuard.classify_risk` routes `HIGH` risk actions (purchase, payment, delete, send email) through explicit user approval (`AWAITING_APPROVAL`) and blocks them in unattended automations unless `allow_high_risk=true` | `backend/safety/security.py`, `backend/automations/scheduler.py` |
| Cross-task & WebSocket hijack | Per-task `BrowserContext` isolation; `X-Bennie-Owner` task & research ownership checks (`403` on mismatch); WebSocket `owner` query verification (`1008` close on mismatch) | `backend/api/routes.py`, `backend/api/websocket.py`, `backend/execution/browser.py` |
| Overly permissive CORS | Restricted to local desktop origins (`127.0.0.1:8000`, `localhost:8000`) + `chrome-extension://*` with `allow_credentials=False` | `backend/main.py` |
| Extension data leakage | Minimal metadata-only handover (`ConfigDict(extra="forbid")`), `user_approved` gate, and `sanitize_handover_url` stripping userinfo, fragments, and sensitive query keys (`token`, `session`, `key`, `code`, `auth`, `password`) | `extension/popup.js`, `backend/api/routes.py`, `backend/safety/security.py` |
| Memory & log secret leakage | `MemorySanitizer` & `SecurityGuard.sanitize_log_content` redact API keys, bearer tokens, passwords, and card numbers; `allow_remote_memory_context=false` prevents sending local memory to remote LLMs | `backend/memory/sanitizer.py`, `backend/models/provider.py` |
| Resource exhaustion / DoS | Sliding-window rate limiter (`BENNIE_RATE_LIMIT_PER_MIN=30`) and active runner cap (`BENNIE_MAX_ACTIVE_TASKS=5`) returning HTTP `429` | `backend/api/routes.py` |

## 2. Residual-Risk Register

| ID | Residual Risk | Likelihood | Impact | Mitigation / Honest Limitation |
| --- | --- | --- | --- | --- |
| RR-01 | Unauthenticated local multi-user access: `X-Bennie-Owner` is a cooperative session header rather than cryptographic JWT/OAuth | Low (local-first single user) | Medium | Bind server to `127.0.0.1` only; do not expose port `8000` to untrusted networks without adding an auth proxy. |
| RR-02 | Novel prompt-injection phrasings bypassing regex patterns | Medium | Medium | Mitigated via `<untrusted_webpage_content>` delimiters, `GoalIntegrityEvaluator`, and `HIGH` risk approval gates, but small local LLMs (`3B`) remain susceptible to subtle semantic distraction. |
| RR-03 | CAPTCHA / MFA / anti-bot gates | High on protected sites | Low (task stops) | Bennie intentionally **never** bypasses CAPTCHA, OTP, MFA, or access controls; users must use **Take Over Control**. |
| RR-04 | Plaintext local SQLite storage (`bennie.db`) | Low | Medium | Sensitive secrets are redacted before storage, but `bennie.db` is unencrypted on disk and relies on OS filesystem permissions. |

