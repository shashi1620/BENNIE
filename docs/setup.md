# Bennie Setup and Development Guide

## Environment Verification
- **Host OS:** macOS (Apple M1)
- **Host RAM:** 8 GB
- **Python Version:** 3.13+
- **Playwright Chromium:** `~/Library/Caches/ms-playwright/chromium-1248`

## Database Architecture
Bennie uses a local SQLite database (`data/database/bennie.db`) managed via `aiosqlite`.
Tables include:
- `tasks`: Tracks user requests, normalized goals, status, and completion timestamps.
- `plans`: Hierarchical multi-step plan versions.
- `subtasks`: Decomposed sequential subtasks with success criteria.
- `steps`: Atomic browser actions, inputs, actual results, and verification statuses.
- `observations`: URL, title, DOM summary, and screenshot references.
- `evidence`: Verified fact extractions, URLs, titles, and content snippets.
- `approvals`: Human-in-the-loop decisions for medium/high risk actions.
- `memories`: Long-term procedural and semantic knowledge with privacy redaction.

## Running Tests
To run all automated test suites:
```bash
python3 -m pytest backend/tests/ -v
```

## Running the Application
```bash
python3 run.py
```
Visit `http://127.0.0.1:8000/`.

