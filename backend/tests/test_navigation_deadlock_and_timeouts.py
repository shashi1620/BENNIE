import asyncio
import http.server
import threading
from pathlib import Path
from typing import Dict, Any
from urllib.parse import urljoin
import pytest

from backend.core.config import settings
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.safety.security import SecurityGuard


@pytest.mark.asyncio
async def test_subresource_bypass_asset_heavy_no_deadlock(tmp_path: Path):
    """
    Test 1: Wikipedia-style asset-heavy navigation with multiple scripts,
    fonts, images, and stylesheets. Ensure subresources are continued
    without route.fetch deadlock.
    """
    html_file = tmp_path / "asset_heavy.html"
    sub_tags = []
    # Generate 40 simulated asset links
    for i in range(20):
        sub_tags.append(f'<script src="data:application/javascript,console.log({i});"></script>')
        sub_tags.append(f'<link rel="stylesheet" href="data:text/css,body{{margin:{i}px;}}">')
    
    html_content = f"""<!DOCTYPE html>
    <html>
    <head>
        <title>Asset Heavy Test Page</title>
        {''.join(sub_tags)}
    </head>
    <body>
        <h1>Loaded Asset Heavy Page</h1>
        <p>Ensure no deadlock occurred during subresource loading.</p>
    </body>
    </html>"""
    html_file.write_text(html_content, encoding="utf-8")

    bm = BrowserManager.get_instance()
    session_id = "test_asset_heavy_session"
    page = await bm.get_page(session_id)
    try:
        t0 = asyncio.get_event_loop().time()
        res = await asyncio.wait_for(
            BrowserPrimitives.navigate(page, html_file.as_uri()),
            timeout=10.0,
        )
        elapsed = asyncio.get_event_loop().time() - t0
        assert res["success"] is True
        assert "Asset Heavy Test Page" in res["title"]
        assert elapsed < 5.0, f"Navigation took too long ({elapsed}s), possible route stall"
    finally:
        await bm.close_session(session_id)


def test_blocked_ipv4_ipv6_alternate_ip_metadata():
    """
    Test 2: Blocked IPv4 metadata (169.254.169.254), IPv6 ([::1]),
    and alternate IP representations (2852039166, 0xa9fea9fe).
    """
    blocked_targets = [
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/secret",
        "http://[::ffff:169.254.169.254]/",
        "http://2852039166/",  # DWORD for 169.254.169.254
        "http://0xa9fea9fe/",  # HEX for 169.254.169.254
        "http://metadata.google.internal/computeMetadata/v1/",
    ]
    for target in blocked_targets:
        safe, _, reason = SecurityGuard.validate_navigation_url(target)
        assert not safe, f"Target {target} should be blocked: reason={reason}"


@pytest.mark.asyncio
async def test_redirect_to_blocked_metadata_and_local_addresses():
    """
    Test 3: Redirects to metadata addresses via local controlled redirect server.
    Ensures BrowserPrimitives.navigate intercepts the redirect hop and halts.
    """
    class SSRFRedirectServer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect-to-metadata":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()
            elif self.path == "/redirect-to-ipv6-loopback":
                self.send_response(302)
                self.send_header("Location", "http://[::1]:8000/private")
                self.end_headers()
            elif self.path == "/safe":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><head><title>Safe</title></head><body>Safe</body></html>")
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), SSRFRedirectServer)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()

    # Allow test server initial host/port, but NOT the redirected destinations
    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{port}")

    bm = BrowserManager.get_instance()
    session_id = "test_ssrf_redirect_session"
    page = await bm.get_page(session_id)
    try:
        # 1. Attempt navigation that redirects to 169.254.169.254
        res_meta = await BrowserPrimitives.navigate(page, f"http://127.0.0.1:{port}/redirect-to-metadata")
        assert res_meta["success"] is False
        assert "Blocked redirect" in res_meta["error"] or "Blocked" in res_meta["error"]

        # 2. Attempt navigation that redirects to IPv6 loopback
        res_v6 = await BrowserPrimitives.navigate(page, f"http://127.0.0.1:{port}/redirect-to-ipv6-loopback")
        assert res_v6["success"] is False
        assert "Blocked redirect" in res_v6["error"] or "Blocked" in res_v6["error"]
    finally:
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{port}")
        await bm.close_session(session_id)
        server.shutdown()


@pytest.mark.asyncio
async def test_excessive_redirect_chain_handling():
    """
    Test 4: Redirect chains exceeding the 10-hop threshold are blocked.
    """
    class InfiniteRedirectServer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parts = self.path.split("/")
            step = int(parts[-1]) if parts[-1].isdigit() else 0
            self.send_response(302)
            self.send_header("Location", f"/loop/{step + 1}")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), InfiniteRedirectServer)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()

    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{port}")

    bm = BrowserManager.get_instance()
    session_id = "test_redirect_chain_session"
    page = await bm.get_page(session_id)
    try:
        res = await asyncio.wait_for(
            BrowserPrimitives.navigate(page, f"http://127.0.0.1:{port}/loop/0"),
            timeout=15.0,
        )
        assert res["success"] is False
        assert "excessive redirect" in res["error"].lower()
    finally:
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{port}")
        await bm.close_session(session_id)
        server.shutdown()


@pytest.mark.asyncio
async def test_navigation_timeout_and_session_cleanup():
    """
    Test 5: Navigation timeout handling and session cleanup.
    """
    class HangingServer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            # Hang indefinitely until timeout cancels
            import time
            time.sleep(10.0)

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), HangingServer)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()

    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{port}")

    bm = BrowserManager.get_instance()
    session_id = "test_timeout_session"
    page = await bm.get_page(session_id)
    try:
        # Bounded navigation timeout should trigger cleanly
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                BrowserPrimitives.navigate(page, f"http://127.0.0.1:{port}/hang"),
                timeout=1.5,
            )
    finally:
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{port}")
        await bm.close_session(session_id)
        # Verify page is no longer active in session map
        assert session_id not in bm._pages
        server.shutdown()


@pytest.mark.asyncio
async def test_screenshot_timeout_handling(tmp_path: Path):
    """
    Test 6: Screenshot timeout handling operates safely with bounded timeouts.
    """
    html_file = tmp_path / "shot_test.html"
    html_file.write_text("<html><body><h1>Screenshot</h1></body></html>", encoding="utf-8")

    bm = BrowserManager.get_instance()
    session_id = "test_shot_session"
    page = await bm.get_page(session_id)
    shot_path = tmp_path / "shot.png"
    try:
        await BrowserPrimitives.navigate(page, html_file.as_uri())
        # Bounded screenshot capture should complete promptly
        await asyncio.wait_for(page.screenshot(path=str(shot_path)), timeout=5.0)
        assert shot_path.exists()
        assert shot_path.stat().st_size > 0
    finally:
        await bm.close_session(session_id)


@pytest.mark.asyncio
async def test_consecutive_task_navigation_after_timeout():
    """
    Test 7: Successful navigation on a subsequent task after a previous task times out.
    Ensures browser state remains reusable and does not deadlock.
    """
    class HangingServer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            import time
            time.sleep(10.0)

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), HangingServer)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()

    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{port}")

    bm = BrowserManager.get_instance()
    session_1 = "timeout_task_1"
    session_2 = "subsequent_task_2"

    # Task 1 times out
    page1 = await bm.get_page(session_1)
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                BrowserPrimitives.navigate(page1, f"http://127.0.0.1:{port}/hang"),
                timeout=1.5,
            )
    finally:
        await bm.close_session(session_1)
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{port}")
        server.shutdown()

    # Task 2 runs right after Task 1 and navigates successfully
    page2 = await bm.get_page(session_2)
    try:
        res = await asyncio.wait_for(
            BrowserPrimitives.navigate(page2, "about:blank"),
            timeout=5.0,
        )
        assert res["success"] is True
        assert res["url"] == "about:blank"
    finally:
        await bm.close_session(session_2)
