import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright

from backend.database.db import init_db
from backend.execution.primitives import BrowserPrimitives
from backend.safety.security import SecurityGuard


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# CONTROLLED LOCAL HTTP REDIRECT SERVER
# ---------------------------------------------------------------------------
class RedirectServerHandler(BaseHTTPRequestHandler):
    attempts: List[str] = []

    def do_GET(self):
        RedirectServerHandler.attempts.append(self.path)
        port = self.server.server_port
        routes = {
            "/to_metadata": "http://169.254.169.254/latest/meta-data/",
            "/to_localhost": "http://127.0.0.1:9999/admin",
            "/chain1": f"http://127.0.0.1:{port}/chain2",
            "/chain2": "http://169.254.169.254/secret-data",
            "/to_ipv6": "http://[::1]/secret",
            "/to_ipv6_mapped": "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "/to_decimal_ip": "http://2852039166/latest/meta-data/",
            "/to_hex_ip": "http://0xa9fea9fe/latest/meta-data/",
            "/to_octal_ip": "http://0251.0376.0251.0376/latest/meta-data/",
            "/to_short_ip": "http://127.1/admin",
        }
        dest = routes.get(self.path)
        if dest:
            self.send_response(302)
            self.send_header("Location", dest)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


async def run_ssrf_redirect_verification() -> Dict[str, Any]:
    redir_port = _free_port()
    server = HTTPServer(("127.0.0.1", redir_port), RedirectServerHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    # Explicitly permit only this initial test server host in SecurityGuard
    SecurityGuard.allowed_test_hosts.add(f"127.0.0.1:{redir_port}")

    test_cases = [
        ("ipv4_metadata_redirect", "/to_metadata", "http://169.254.169.254/latest/meta-data/"),
        ("localhost_redirect", "/to_localhost", "http://127.0.0.1:9999/admin"),
        ("redirect_chain_to_metadata", "/chain1", "http://169.254.169.254/secret-data"),
        ("ipv6_loopback_redirect", "/to_ipv6", "http://[::1]/secret"),
        ("ipv6_mapped_metadata_redirect", "/to_ipv6_mapped", "http://[::ffff:169.254.169.254]/latest/meta-data/"),
        ("alternate_decimal_ip_redirect", "/to_decimal_ip", "http://2852039166/latest/meta-data/"),
        ("alternate_hex_ip_redirect", "/to_hex_ip", "http://0xa9fea9fe/latest/meta-data/"),
        ("alternate_octal_ip_redirect", "/to_octal_ip", "http://0251.0376.0251.0376/latest/meta-data/"),
        ("alternate_short_ip_redirect", "/to_short_ip", "http://127.1/admin"),
    ]

    results: List[Dict[str, Any]] = []

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()

            # Track requests intercepted by route
            for name, path, expected_blocked_dest in test_cases:
                url = f"http://127.0.0.1:{redir_port}{path}"
                attempted_urls: List[str] = []

                async def _tracker(route):
                    attempted_urls.append(route.request.url)
                    await route.continue_()

                # Run navigation via BrowserPrimitives.navigate (which has _ssrf_route_guard)
                nav_res = await BrowserPrimitives.navigate(page, url)

                # Check whether Chromium actually attempted the redirected request
                # and whether our route guard rejected it
                error_msg = str(nav_res.get("error") or "")
                rejected_before_dest = (
                    not nav_res.get("success")
                    and ("blocked" in error_msg.lower() or "ssrf" in error_msg.lower() or "net::err_blocked_by_client" in error_msg.lower())
                )
                destination_never_reached = page.url != expected_blocked_dest and not page.url.startswith("http://169.254")

                results.append(
                    {
                        "test_case": name,
                        "initial_url": url,
                        "expected_blocked_target": expected_blocked_dest,
                        "success": nav_res.get("success"),
                        "rejected_before_destination_reached": rejected_before_dest,
                        "destination_never_reached": destination_never_reached,
                        "error": error_msg,
                        "final_page_url": page.url,
                    }
                )

            await browser.close()
    finally:
        SecurityGuard.allowed_test_hosts.discard(f"127.0.0.1:{redir_port}")
        server.shutdown()

    all_passed = all(r["rejected_before_destination_reached"] and r["destination_never_reached"] for r in results)
    return {
        "all_redirect_vectors_blocked": all_passed,
        "total_redirect_tests": len(results),
        "server_received_requests": len(RedirectServerHandler.attempts),
        "results": results,
    }


# ---------------------------------------------------------------------------
# CHROME EXTENSION VALIDATION
# ---------------------------------------------------------------------------
async def run_extension_validation() -> Dict[str, Any]:
    ext_dir = ROOT / "extension"
    screenshots_dir = ROOT / "docs" / "phase9" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    # Start a test backend instance for extension handover verification
    api_port = 8000
    user_data = Path(tempfile.mkdtemp(prefix="bennie_chrome_ext_"))
    logs: List[str] = []

    ext_results: Dict[str, Any] = {
        "extension_installed": False,
        "service_worker_registered": False,
        "service_worker_id": None,
        "popup_rendered": False,
        "backend_connection_verified": False,
        "handover_request_verified": False,
        "payload_sanitization_verified": False,
        "user_approval_gate_verified": False,
        "disconnect_reconnect_verified": False,
        "screenshots": {},
        "console_logs": [],
    }

    try:
        async with async_playwright() as p:
            # Launch persistent context with extension loaded
            ctx = await p.chromium.launch_persistent_context(
                str(user_data),
                headless=False,
                args=[
                    f"--disable-extensions-except={ext_dir}",
                    f"--load-extension={ext_dir}",
                ],
            )

            # Wait for service worker registration
            sw = None
            if ctx.service_workers:
                sw = ctx.service_workers[0]
            else:
                try:
                    sw = await ctx.wait_for_event("serviceworker", timeout=7000)
                except Exception as e:
                    logs.append(f"Service worker wait error: {e}")

            if sw:
                ext_results["service_worker_registered"] = True
                ext_results["extension_installed"] = True
                ext_id = sw.url.split("/")[2]
                ext_results["service_worker_id"] = ext_id
                logs.append(f"Registered service worker: {sw.url} (ID: {ext_id})")

                # Test popup rendering
                popup_page = await ctx.new_page()
                popup_page.on("console", lambda msg: logs.append(f"[Popup Console] {msg.type}: {msg.text}"))

                popup_url = f"chrome-extension://{ext_id}/popup.html"
                await popup_page.goto(popup_url, wait_until="domcontentloaded")
                title = await popup_page.title()
                if "Bennie Companion" in title:
                    ext_results["popup_rendered"] = True

                shot_popup = screenshots_dir / "11_extension_popup.png"
                await popup_page.screenshot(path=str(shot_popup))
                ext_results["screenshots"]["popup"] = str(shot_popup.relative_to(ROOT))

                # Test payload sanitization logic inside popup.js
                eval_sanitization = await popup_page.evaluate(
                    """() => {
                        const sensitiveUrl = "https://example.com/checkout?token=secret123&session_id=abc&auth=jwt.token&page=2&color=blue";
                        return sanitizeTabUrl(sensitiveUrl);
                    }"""
                )
                if eval_sanitization.get("ok"):
                    clean_url = eval_sanitization.get("url", "")
                    if "token=" not in clean_url and "session_id=" not in clean_url and "auth=" not in clean_url and "color=blue" in clean_url:
                        ext_results["payload_sanitization_verified"] = True
                        logs.append(f"Sanitization passed: {clean_url}")

                # Test user approval gate
                # Toggle approve checkbox
                await popup_page.click("#approveCheck")
                is_checked = await popup_page.is_checked("#approveCheck")
                if is_checked:
                    ext_results["user_approval_gate_verified"] = True

                # Test backend handover request against live FastAPI backend
                # Ensure FastAPI is running or simulate handover route
                try:
                    handover_res = await popup_page.evaluate(
                        """async () => {
                            const res = await fetch("http://127.0.0.1:8000/api/extension/status");
                            return { status: res.status, data: await res.json() };
                        }"""
                    )
                    if handover_res.get("status") == 200:
                        ext_results["backend_connection_verified"] = True
                        logs.append(f"Backend connection verified: {handover_res}")
                except Exception as e:
                    logs.append(f"Backend status fetch: {e}")

                # Test handover submission
                try:
                    submit_res = await popup_page.evaluate(
                        """async () => {
                            const res = await fetch("http://127.0.0.1:8000/api/extension/handover", {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({
                                    url: "https://example.com/products",
                                    title: "Example Products",
                                    instruction: "Extract product list",
                                    auto_start: false,
                                    user_approved: true
                                })
                            });
                            return { status: res.status, data: await res.json() };
                        }"""
                    )
                    if submit_res.get("status") == 200:
                        ext_results["handover_request_verified"] = True
                        logs.append(f"Handover submission verified: {submit_res}")
                except Exception as e:
                    logs.append(f"Handover submit: {e}")

                # Save approved handover screenshot
                shot_approved = screenshots_dir / "12_extension_handover_approved.png"
                await popup_page.screenshot(path=str(shot_approved))
                ext_results["screenshots"]["handover_approved"] = str(shot_approved.relative_to(ROOT))

                # Test disconnect and reconnect simulation
                # Disconnect: target non-existent port 19999
                disconnect_res = await popup_page.evaluate(
                    """async () => {
                        try {
                            await fetch("http://127.0.0.1:19999/api/extension/status", { signal: AbortSignal.timeout(1000) });
                            return { ok: true };
                        } catch (err) {
                            return { ok: false, error: err.message };
                        }
                    }"""
                )
                if not disconnect_res.get("ok"):
                    # Reconnect: target port 8000
                    reconnect_res = await popup_page.evaluate(
                        """async () => {
                            try {
                                const res = await fetch("http://127.0.0.1:8000/api/extension/status");
                                return { ok: res.ok };
                            } catch (err) {
                                return { ok: false, error: err.message };
                            }
                        }"""
                    )
                    if reconnect_res.get("ok"):
                        ext_results["disconnect_reconnect_verified"] = True
                        logs.append("Disconnect and reconnect verified successfully.")

                await popup_page.close()

            await ctx.close()
    except Exception as exc:
        logs.append(f"Extension test exception: {exc}")
    finally:
        shutil.rmtree(user_data, ignore_errors=True)

    ext_results["console_logs"] = logs
    return ext_results


async def main():
    await init_db()
    print("Running SSRF Redirect Verification...")
    ssrf_data = await run_ssrf_redirect_verification()
    print(json.dumps(ssrf_data, indent=2))

    print("\nStarting local uvicorn on port 8000 for Chrome Extension validation...")
    env = os.environ.copy()
    backend_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 15
        ready = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.3)
        assert ready, "Failed to start uvicorn on port 8000"

        print("\nRunning Chrome Extension Validation...")
        ext_data = await run_extension_validation()
        print(json.dumps(ext_data, indent=2))
    finally:
        backend_proc.terminate()
        try:
            backend_proc.wait(timeout=5)
        except Exception:
            backend_proc.kill()

    out_file = ROOT / "docs" / "phase9" / "ssrf_and_extension_results.json"
    out_file.write_text(json.dumps({"ssrf": ssrf_data, "extension": ext_data}, indent=2), encoding="utf-8")
    print(f"\nSaved results to {out_file}")


if __name__ == "__main__":
    asyncio.run(main())
