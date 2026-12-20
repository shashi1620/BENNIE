# Bennie Phase 9 — Known Limitations

1. **Local `3B` Model Latency & Multi-Step Reasoning (`qwen2.5:3b`):**
   - On Apple M1 (8 GB RAM), `qwen2.5:3b` averages `~5.8–7.5 s` per decision and achieved `74.07%` action accuracy on the 54-case routing benchmark (`LocalHeuristicProvider` achieved `100%` at `0.02 ms`). While `books.toscrape.com` Travel succeeded in Phase 9 (`p9_live_books_travel_qwen_b540d`), `qwen2.5:3b` can still pick wrong links or over-call `extract_text` on unfamiliar pages; `GoalIntegrityEvaluator` prevents false `COMPLETED` states in those cases.
2. **Semantic Embeddings Require Pulling `nomic-embed-text`:**
   - In the current local environment, `nomic-embed-text` was not installed in Ollama (`semantic_embeddings_available: false`), so memory retrieval automatically used `lexical_fallback`. Semantic vector search activates automatically once `ollama pull nomic-embed-text` is run.
3. **Extension Interactive GUI Click:**
   - `extension/manifest.json`, `extension/popup.js`, `node --check extension/popup.js`, and `/api/extension/handover` security/sanitization are verified by automated tests, but interactive clicking of the unpacked popup inside a desktop Chrome window was not executed in this headless run.
4. **Coordinate Grounding Scope:**
   - `BrowserPrimitives.inspect_coordinate_target` validates coordinates using live DOM geometry (`getBoundingClientRect` + `document.elementFromPoint`) rather than a separate pixel-level vision model.
5. **Local Single-User Trust Model & Unencrypted SQLite:**
   - `X-Bennie-Owner` enforces session/task isolation cooperatively for local use; Bennie should remain bound to `127.0.0.1` only. `bennie.db` is unencrypted on disk (secrets are redacted before storage).
6. **CAPTCHA / MFA / Anti-Bot Gates:**
   - Bennie intentionally refuses to bypass CAPTCHAs, OTPs, or MFA; users must take manual control via **Browser → Take Over Control**.

