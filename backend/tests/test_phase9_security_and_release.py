import os
from pathlib import Path
import httpx
import pytest

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.main import app
from backend.safety.security import SecurityGuard


@pytest.mark.asyncio
async def test_phase9_download_traversal_executable_and_metadata_guards(tmp_path: Path):
    # 1. Metadata host blocking
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "javascript:alert(1)",
    ):
        ok, _, reason = SecurityGuard.validate_navigation_url(bad_url)
        assert ok is False
        assert reason

    # 2. Download filename sanitization & dangerous extension blocking
    ok_safe, cleaned, _ = SecurityGuard.sanitize_download_filename("../../subdir/report final.pdf")
    assert ok_safe is True
    assert "/" not in cleaned and ".." not in cleaned
    assert cleaned.endswith(".pdf")

    for bad_name in ("payload.exe", "installer.dmg", "script.sh", "..", ""):
        ok_bad, _, err = SecurityGuard.sanitize_download_filename(bad_name)
        assert ok_bad is False
        assert err

    # 3. Live Playwright download containment
    dl_page = tmp_path / "dl.html"
    dl_page.write_text(
        '<a id="dl" href="data:text/plain;charset=utf-8,hello" download="safe_note.txt">Download</a>',
        encoding="utf-8",
    )
    bm = BrowserManager.get_instance()
    page = await bm.get_page("p9_dl")
    try:
        await page.goto(dl_page.as_uri())
        res = await BrowserPrimitives.download_file(page, "#dl", target_filename="../../escape_attempt.txt")
        assert res["success"] is True
        saved = Path(res["path"]).resolve()
        assert saved.name == "escape_attempt.txt"
        assert saved.parent.name == "downloads"
    finally:
        await bm.close_session("p9_dl")


@pytest.mark.asyncio
async def test_phase9_research_ownership_and_rate_limit():
    await init_db()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Create research task as owner_alpha
        resp = await client.post(
            "/api/research",
            headers={"X-Bennie-Owner": "owner_alpha"},
            json={"question": "Test ownership isolation", "urls": []},
        )
        assert resp.status_code == 200
        tid = resp.json()["id"]

        # Owner_beta must be rejected with 403 on research report
        forbidden = await client.get(f"/api/research/{tid}", headers={"X-Bennie-Owner": "owner_beta"})
        assert forbidden.status_code == 403

        # Owner_alpha gets 404 (not yet generated) or 200 — never 403
        allowed = await client.get(f"/api/research/{tid}", headers={"X-Bennie-Owner": "owner_alpha"})
        assert allowed.status_code in (200, 404)

        # Rate limit enforcement test with strict env override
        orig_limit = os.environ.get("BENNIE_RATE_LIMIT_PER_MIN")
        os.environ["BENNIE_RATE_LIMIT_PER_MIN"] = "1"
        try:
            r1 = await client.post(
                "/api/tasks",
                headers={"X-Bennie-Owner": "rate_test_owner"},
                json={"instruction": "First allowed task"},
            )
            assert r1.status_code == 200
            r2 = await client.post(
                "/api/tasks",
                headers={"X-Bennie-Owner": "rate_test_owner"},
                json={"instruction": "Second rate-limited task"},
            )
            assert r2.status_code == 429
        finally:
            if orig_limit is None:
                os.environ.pop("BENNIE_RATE_LIMIT_PER_MIN", None)
            else:
                os.environ["BENNIE_RATE_LIMIT_PER_MIN"] = orig_limit


def test_phase9_ssrf_ipv4_ipv6_alternate_and_file_path_blocking():
    from backend.safety.security import SecurityGuard

    blocked_urls = [
        "http://127.0.0.1:8000/",
        "http://localhost:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://2852039166/",
        "http://0xa9fea9fe/",
        "http://0251.0376.0251.0376/",
        "http://127.1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ]
    for bad in blocked_urls:
        ok, _, reason = SecurityGuard.validate_navigation_url(bad)
        assert not ok, f"Expected SSRF/unsafe URL to be blocked: {bad} (reason={reason})"

    ok_pub, _, _ = SecurityGuard.validate_navigation_url("https://example.com/")
    assert ok_pub


@pytest.mark.asyncio
async def test_phase9_exact_extension_cors_and_hmac_owner_token():
    import hashlib
    import hmac
    import importlib
    import httpx
    import backend.main as bmain

    await init_db()
    orig_ext = os.environ.get("BENNIE_EXTENSION_ID")
    orig_secret = os.environ.get("BENNIE_OWNER_SECRET")
    os.environ["BENNIE_EXTENSION_ID"] = "abcdefghijklmnopabcdefghijklmnop"
    importlib.reload(bmain)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bmain.app),
            base_url="http://testserver",
        ) as client:
            ok_ext = await client.options(
                "/api/health",
                headers={
                    "Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert ok_ext.headers.get("access-control-allow-origin") == "chrome-extension://abcdefghijklmnopabcdefghijklmnop"

            bad_ext = await client.options(
                "/api/health",
                headers={
                    "Origin": "chrome-extension://zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert "access-control-allow-origin" not in bad_ext.headers

            created = await client.post(
                "/api/tasks",
                headers={"X-Bennie-Owner": "hmac_alice"},
                json={"instruction": "Verify example.com"},
            )
            assert created.status_code == 200
            tid = created.json()["id"]

            os.environ["BENNIE_OWNER_SECRET"] = "test-hmac-secret"
            no_tok = await client.get(f"/api/tasks/{tid}", headers={"X-Bennie-Owner": "hmac_alice"})
            assert no_tok.status_code == 403

            sig = hmac.new(b"test-hmac-secret", b"hmac_alice", hashlib.sha256).hexdigest()
            with_tok = await client.get(
                f"/api/tasks/{tid}",
                headers={"X-Bennie-Owner": "hmac_alice", "X-Bennie-Owner-Token": sig},
            )
            assert with_tok.status_code == 200
    finally:
        if orig_ext is None:
            os.environ.pop("BENNIE_EXTENSION_ID", None)
        else:
            os.environ["BENNIE_EXTENSION_ID"] = orig_ext
        if orig_secret is None:
            os.environ.pop("BENNIE_OWNER_SECRET", None)
        else:
            os.environ["BENNIE_OWNER_SECRET"] = orig_secret
        importlib.reload(bmain)


def test_phase9_research_contradiction_unit_category_precision():
    from backend.research.pipeline import ResearchPipeline

    # Additional non-conflicting spec (512GB SSD) must NOT trigger false contradiction
    assert not ResearchPipeline._are_contradictory(
        "Price is $1299 for 16GB RAM and 512GB SSD.",
        "Retail price is $1299 for 16GB RAM.",
    )
    # Genuine conflict in same unit category (hours) MUST trigger contradiction
    assert ResearchPipeline._are_contradictory(
        "Battery life is 18 hours on video playback.",
        "Measured battery life is 14 hours in web browsing.",
    )

