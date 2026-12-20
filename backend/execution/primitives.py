import asyncio
import logging
from pathlib import Path
from typing import Optional, Dict, Any, Callable, Awaitable, List, Tuple
from urllib.parse import urljoin
from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError, Error as PlaywrightError
from backend.core.config import settings
from backend.safety.security import SecurityGuard
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger(__name__)

class BrowserPrimitives:
    # 1. Navigation, Back, Forward, Reload
    @staticmethod
    async def navigate(page: Page, url: str) -> Dict[str, Any]:
        safe, norm_url, reason = SecurityGuard.validate_navigation_url(url)
        if not safe:
            return {"success": False, "url": url, "error": f"Navigation blocked: {reason}"}
        url = norm_url

        blocked_redirect: Dict[str, Optional[str]] = {"reason": None}
        final_dest: Dict[str, str] = {"url": url}

        async def _ssrf_route_guard(route):
            req_url = route.request.url
            ok_req, _, why = SecurityGuard.validate_navigation_url(req_url)
            if not ok_req:
                blocked_redirect["reason"] = f"Blocked request to {req_url}: {why}"
                await route.abort("blockedbyclient")
                return

            if not req_url.startswith(("http://", "https://")):
                await route.continue_()
                return

            # Subresources (scripts, styles, fonts, images, xhr/fetch, etc.)
            # NEVER refetch subresources - allow browser to load them directly once validated
            if not route.request.is_navigation_request():
                await route.continue_()
                return

            # Main document navigation: validate redirect chain without refetching subresources
            try:
                curr_url = req_url
                for _ in range(10):
                    response = await route.fetch(url=curr_url, max_redirects=0)
                    status = response.status
                    loc = response.headers.get("location")
                    if status in (301, 302, 303, 307, 308) and loc:
                        resolved_dest = urljoin(curr_url, loc)
                        ok_dest, _, why_dest = SecurityGuard.validate_navigation_url(resolved_dest)
                        if not ok_dest:
                            blocked_redirect["reason"] = f"Blocked redirect to {resolved_dest}: {why_dest}"
                            await route.abort("blockedbyclient")
                            return
                        curr_url = resolved_dest
                    else:
                        final_dest["url"] = curr_url
                        await route.fulfill(response=response)
                        return
                blocked_redirect["reason"] = f"Blocked: excessive redirect chain starting at {req_url}"
                await route.abort("blockedbyclient")
            except Exception:
                if blocked_redirect["reason"]:
                    await route.abort("blockedbyclient")
                else:
                    try:
                        await route.continue_()
                    except Exception:
                        pass

        try:
            if url.startswith("about:"):
                await page.goto(url)
                status_code = 200
            else:
                await page.route("**/*", _ssrf_route_guard)
                try:
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)
                finally:
                    await page.unroute("**/*", _ssrf_route_guard)
                if blocked_redirect["reason"]:
                    return {"success": False, "url": page.url, "error": blocked_redirect["reason"]}
                status_code = response.status if response is not None else None
                if status_code is not None and status_code >= 400:
                    return {
                        "success": False,
                        "error": f"HTTP {status_code} loading {page.url or url}",
                        "status_code": status_code,
                        "url": page.url,
                        "title": await page.title(),
                    }
            effective_url = page.url if page.url and page.url != "about:blank" else final_dest["url"]
            if not effective_url.startswith("file://"):
                ok_final, _, why_final = SecurityGuard.validate_navigation_url(effective_url)
                if not ok_final:
                    return {"success": False, "url": effective_url, "error": f"Blocked final URL: {why_final}"}

            # Post-action re-observation for navigation
            obs_result = await BrowserPrimitives.post_action_observe(page, "navigate", url)

            return {
                "success": True,
                "status_code": status_code,
                "url": effective_url,
                "title": await page.title(),
                "reobservation": obs_result,
            }
        except Exception as exc:
            if blocked_redirect["reason"]:
                return {"success": False, "url": url, "error": blocked_redirect["reason"]}
            return {"success": False, "url": url, "error": str(exc)}

    @staticmethod
    async def go_back(page: Page) -> Dict[str, Any]:
        try:
            await page.go_back(wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)
            obs_result = await BrowserPrimitives.post_action_observe(page, "navigate", "back")
            return {"success": True, "url": page.url, "title": await page.title(), "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def go_forward(page: Page) -> Dict[str, Any]:
        try:
            await page.go_forward(wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)
            obs_result = await BrowserPrimitives.post_action_observe(page, "navigate", "forward")
            return {"success": True, "url": page.url, "title": await page.title(), "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def reload(page: Page) -> Dict[str, Any]:
        try:
            await page.reload(wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)
            obs_result = await BrowserPrimitives.post_action_observe(page, "navigate", "reload")
            return {"success": True, "url": page.url, "title": await page.title(), "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 2. Dynamic state-aware waits
    @staticmethod
    async def wait_for_selector(page: Page, selector: str, state: str = "visible", timeout: int = 10000) -> bool:
        try:
            loc = page.locator(selector).first
            await loc.wait_for(state=state, timeout=timeout)
            return True
        except Exception:
            return False

    @staticmethod
    async def wait_for_network_idle(page: Page, timeout: int = 5000) -> bool:
        try:
            await page.wait_for_load_state("networkidle", timeout=timeout)
            return True
        except Exception:
            return False

    @staticmethod
    async def wait_for_dom_mutation(page: Page, timeout: int = 3000) -> bool:
        try:
            js_wait_mutation = """
            () => new Promise((resolve) => {
                const observer = new MutationObserver((mutations) => {
                    observer.disconnect();
                    resolve(true);
                });
                observer.observe(document.body, { childList: true, subtree: true, attributes: true });
                setTimeout(() => { observer.disconnect(); resolve(false); }, 2500);
            })
            """
            return await page.evaluate(js_wait_mutation)
        except Exception:
            return False

    # 3. Robust click with stale element detection & re-grounding
    @staticmethod
    async def click(page: Page, selector: str) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        retries = 2
        for attempt in range(retries + 1):
            try:
                loc = page.locator(selector).first
                await loc.wait_for(state="visible", timeout=8000)
                await loc.scroll_into_view_if_needed(timeout=4000)
                await loc.click(timeout=8000)
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=3000)
                except Exception:
                    pass

                # Post-action re-observation for state-mutating action
                obs_result = await BrowserPrimitives.post_action_observe(page, "click", selector)

                return {"success": True, "selector": selector, "reobservation": obs_result}
            except PlaywrightError as e:
                err_msg = str(e).lower()
                if "stale" in err_msg or "not attached" in err_msg or "detached" in err_msg:
                    if attempt < retries:
                        await asyncio.sleep(0.3)
                        continue
                if attempt == retries:
                    return {"success": False, "error": str(e), "selector": selector}
            except Exception as e:
                return {"success": False, "error": str(e), "selector": selector}

    @staticmethod
    async def inspect_coordinate_target(
        page: Page,
        x: float,
        y: float,
        expected_selector: Optional[str] = None,
        expected_text: Optional[str] = None,
        captured_scroll_x: Optional[float] = None,
        captured_scroll_y: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Cross-checks viewport coordinates against the live DOM hit-test (`document.elementFromPoint`)
        and scroll offsets to detect stale bounding boxes, overlapping overlays, or label mismatches.
        """
        try:
            res = await page.evaluate(
                """({x, y, expectedSelector, expectedText, capScrollX, capScrollY}) => {
                    const currScrollX = Math.round(window.scrollX || 0);
                    const currScrollY = Math.round(window.scrollY || 0);
                    const dx = capScrollX !== null && capScrollX !== undefined ? (currScrollX - capScrollX) : 0;
                    const dy = capScrollY !== null && capScrollY !== undefined ? (currScrollY - capScrollY) : 0;
                    const scrollDrifted = Math.abs(dx) > 25 || Math.abs(dy) > 25;
                    const testX = x - dx;
                    const testY = y - dy;
                    const inViewport = testX >= 0 && testY >= 0 && testX <= window.innerWidth && testY <= window.innerHeight;
                    const rawHit = document.elementFromPoint(testX, testY);
                    if (!rawHit) {
                        return {
                            valid: false,
                            stale_bbox: scrollDrifted || !inViewport,
                            occluded: false,
                            in_viewport: inViewport,
                            adjusted_x: testX,
                            adjusted_y: testY,
                            reason: "No element rendered at coordinate"
                        };
                    }
                    const interactive = rawHit.closest('a,button,input,textarea,select,[role="button"],[role="link"],[data-bennie-id]') || rawHit;
                    const hitText = (interactive.innerText || interactive.textContent || rawHit.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 100);
                    const hitId = interactive.getAttribute ? interactive.getAttribute('data-bennie-id') : null;
                    let selectorMatch = true;
                    let expectedRect = null;
                    if (expectedSelector) {
                        const expectedEl = document.querySelector(expectedSelector);
                        if (expectedEl) {
                            const r = expectedEl.getBoundingClientRect();
                            expectedRect = {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
                            selectorMatch = (rawHit === expectedEl || expectedEl.contains(rawHit) || (interactive === expectedEl));
                        } else {
                            selectorMatch = false;
                        }
                    }
                    let textMatch = true;
                    if (expectedText) {
                        textMatch = hitText.toLowerCase().includes(expectedText.toLowerCase());
                    }
                    const occluded = Boolean(expectedSelector && !selectorMatch && !scrollDrifted);
                    return {
                        valid: selectorMatch && textMatch && inViewport && !scrollDrifted,
                        stale_bbox: scrollDrifted || !inViewport,
                        occluded: occluded,
                        label_mismatch: Boolean(expectedText && !textMatch),
                        in_viewport: inViewport,
                        scroll_delta: {dx, dy},
                        adjusted_x: testX,
                        adjusted_y: testY,
                        hit_tag: rawHit.tagName.toLowerCase(),
                        hit_interactive_tag: interactive.tagName.toLowerCase(),
                        hit_bennie_id: hitId,
                        hit_text: hitText,
                        expected_center: expectedRect
                    };
                }""",
                {
                    "x": float(x),
                    "y": float(y),
                    "expectedSelector": expected_selector,
                    "expectedText": expected_text,
                    "capScrollX": captured_scroll_x,
                    "capScrollY": captured_scroll_y,
                },
            )
            return res
        except Exception as e:
            return {"valid": False, "error": str(e)}

    @staticmethod
    async def click_coordinates(
        page: Page,
        x: float,
        y: float,
        expected_selector: Optional[str] = None,
        expected_text: Optional[str] = None,
        captured_scroll_x: Optional[float] = None,
        captured_scroll_y: Optional[float] = None,
        verify_target: bool = True,
    ) -> Dict[str, Any]:
        """DOM-bbox coordinate click fallback with elementFromPoint overlap/staleness validation."""
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            click_x, click_y = float(x), float(y)
            inspection = None
            if verify_target:
                inspection = await BrowserPrimitives.inspect_coordinate_target(
                    page,
                    click_x,
                    click_y,
                    expected_selector=expected_selector,
                    expected_text=expected_text,
                    captured_scroll_x=captured_scroll_x,
                    captured_scroll_y=captured_scroll_y,
                )
                if inspection.get("occluded") or inspection.get("label_mismatch"):
                    return {
                        "success": False,
                        "occluded": bool(inspection.get("occluded")),
                        "label_mismatch": bool(inspection.get("label_mismatch")),
                        "stale_bbox": bool(inspection.get("stale_bbox")),
                        "coordinates": {"x": click_x, "y": click_y},
                        "inspection": inspection,
                        "error": f"Coordinate target ({click_x}, {click_y}) occluded or mismatched ({inspection.get('hit_tag')}: '{inspection.get('hit_text', '')[:40]}')",
                    }
                if inspection.get("stale_bbox") and not inspection.get("in_viewport"):
                    return {
                        "success": False,
                        "stale_bbox": True,
                        "coordinates": {"x": click_x, "y": click_y},
                        "inspection": inspection,
                        "error": f"Stale bounding box at ({click_x}, {click_y}) outside viewport after scroll",
                    }
                if isinstance(inspection.get("adjusted_x"), (int, float)) and isinstance(inspection.get("adjusted_y"), (int, float)):
                    click_x = float(inspection["adjusted_x"])
                    click_y = float(inspection["adjusted_y"])

            await page.mouse.click(click_x, click_y)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass

            # Post-action re-observation
            obs_result = await BrowserPrimitives.post_action_observe(page, "click", f"coordinates({click_x},{click_y})")

            return {
                "success": True,
                "coordinates": {"x": click_x, "y": click_y},
                "mode": "dom_bbox_coordinates",
                "inspection": inspection,
                "reobservation": obs_result,
            }
        except Exception as e:
            return {"success": False, "error": str(e), "coordinates": {"x": x, "y": y}}

    @staticmethod
    async def hover(page: Page, selector: str) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            loc = page.locator(selector).first
            await loc.wait_for(state="visible", timeout=8000)
            await loc.scroll_into_view_if_needed(timeout=4000)
            await loc.hover(timeout=8000)
            return {"success": True, "selector": selector}
        except Exception as e:
            return {"success": False, "error": str(e), "selector": selector}

    # 4. Fill & Type
    @staticmethod
    async def fill(page: Page, selector: str, value: str) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        retries = 2
        for attempt in range(retries + 1):
            try:
                loc = page.locator(selector).first
                await loc.wait_for(state="visible", timeout=8000)
                await loc.fill(value, timeout=8000)

                # Post-action re-observation for state-mutating action
                obs_result = await BrowserPrimitives.post_action_observe(page, "fill", selector)

                return {"success": True, "selector": selector, "value": value, "reobservation": obs_result}
            except PlaywrightError as e:
                err_msg = str(e).lower()
                if ("stale" in err_msg or "detached" in err_msg) and attempt < retries:
                    await asyncio.sleep(0.3)
                    continue
                return {"success": False, "error": str(e)}

    @staticmethod
    async def type_text(page: Page, selector: str, value: str, press_enter: bool = False) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            loc = page.locator(selector).first
            await loc.wait_for(state="visible", timeout=8000)
            await loc.click()
            await loc.press_sequentially(value, delay=40)
            if press_enter:
                await page.keyboard.press("Enter")
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=4000)
                except Exception:
                    pass

            # Post-action re-observation for state-mutating action
            obs_result = await BrowserPrimitives.post_action_observe(page, "type", selector)

            return {"success": True, "selector": selector, "typed": value, "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def press_key(page: Page, key: str) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays (for keys like Enter that may trigger actions)
        if key.lower() in ("enter", "escape", "tab"):
            await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            await page.keyboard.press(key)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass

            # Post-action re-observation for Enter key (form submission)
            obs_result = None
            if key.lower() == "enter":
                obs_result = await BrowserPrimitives.post_action_observe(page, "click", f"keypress({key})")

            return {"success": True, "key": key, "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 5. Dropdowns and Custom Selectors
    @staticmethod
    async def select_option(page: Page, selector: str, value: Optional[str] = None, label: Optional[str] = None) -> Dict[str, Any]:
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            loc = page.locator(selector).first
            await loc.wait_for(state="visible", timeout=8000)
            if value:
                await loc.select_option(value=value, timeout=5000)
            elif label:
                await loc.select_option(label=label, timeout=5000)

            # Post-action re-observation for state-mutating action
            obs_result = await BrowserPrimitives.post_action_observe(page, "select", selector)

            return {"success": True, "selector": selector, "value": value, "label": label, "reobservation": obs_result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def select_custom_dropdown(page: Page, trigger_selector: str, option_selector: str) -> Dict[str, Any]:
        """Handles custom/ARIA dropdowns by clicking trigger then clicking item."""
        # Pre-action: dismiss obstructing overlays
        await BrowserPrimitives._dismiss_obstructing_overlays(page)

        try:
            # 1. Click trigger to open menu
            await BrowserPrimitives.click(page, trigger_selector)
            await asyncio.sleep(0.2)
            # 2. Click option
            click_res = await BrowserPrimitives.click(page, option_selector)

            # Post-action re-observation
            obs_result = await BrowserPrimitives.post_action_observe(page, "select", option_selector)

            if isinstance(click_res, dict):
                click_res["reobservation"] = obs_result
            return click_res
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 6. Pagination & Infinite Scroll
    @staticmethod
    async def scroll(page: Page, direction: str = "down", amount: int = 500) -> Dict[str, Any]:
        delta_y = amount if direction == "down" else -amount
        await page.mouse.wheel(0, delta_y)
        await asyncio.sleep(0.3)
        return {"success": True, "direction": direction, "amount": amount}

    @staticmethod
    async def scroll_to_bottom(page: Page, max_scrolls: int = 5) -> Dict[str, Any]:
        scrolls = 0
        last_height = await page.evaluate("() => document.body.scrollHeight")
        while scrolls < max_scrolls:
            await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(0.5)
            new_height = await page.evaluate("() => document.body.scrollHeight")
            scrolls += 1
            if new_height == last_height:
                break
            last_height = new_height
        return {"success": True, "total_scrolls": scrolls, "final_height": last_height}

    @staticmethod
    async def scroll_to_load_more(
        page: Page,
        load_more_selector: str,
        max_clicks: int = 10,
        wait_after_click: float = 1.0
    ) -> Dict[str, Any]:
        """Click 'Load More' button repeatedly to load additional content."""
        clicks = 0
        for _ in range(max_clicks):
            try:
                loc = page.locator(load_more_selector).first
                if not await loc.is_visible(timeout=2000):
                    break
                await loc.click(timeout=5000)
                await asyncio.sleep(wait_after_click)
                # Wait for new content to load
                await BrowserPrimitives.wait_for_dom_mutation(page, timeout=3000)
                clicks += 1
            except Exception:
                break
        return {"success": True, "clicks_performed": clicks}

    @staticmethod
    async def infinite_scroll_until(
        page: Page,
        condition_selector: Optional[str] = None,
        condition_script: Optional[str] = None,
        max_scrolls: int = 20,
        scroll_pause: float = 0.5
    ) -> Dict[str, Any]:
        """Scroll infinitely until a condition is met or max scrolls reached."""
        scrolls = 0
        last_height = await page.evaluate("() => document.body.scrollHeight")
        found = False

        while scrolls < max_scrolls:
            await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(scroll_pause)
            new_height = await page.evaluate("() => document.body.scrollHeight")
            scrolls += 1

            # Check condition
            if condition_selector:
                try:
                    if await page.locator(condition_selector).first.is_visible(timeout=1000):
                        found = True
                        break
                except Exception:
                    pass

            if condition_script:
                try:
                    result = await page.evaluate(condition_script)
                    if result:
                        found = True
                        break
                except Exception:
                    pass

            if new_height == last_height:
                # No new content, try a few more times
                if scrolls >= 3:
                    break
            last_height = new_height

        return {
            "success": True,
            "scrolls_performed": scrolls,
            "condition_met": found,
            "final_height": last_height
        }

    @staticmethod
    async def paginate_next(
        page: Page,
        next_selector: str,
        wait_for_navigation: bool = True
    ) -> Dict[str, Any]:
        """Click pagination 'next' button and wait for page transition."""
        try:
            loc = page.locator(next_selector).first
            if not await loc.is_visible(timeout=3000):
                return {"success": False, "error": "Next page button not visible"}

            # Capture before state
            old_url = page.url

            await loc.click(timeout=8000)

            if wait_for_navigation:
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=settings.navigation_timeout_ms)
                    # Also wait for URL change if SPA
                    for _ in range(50):
                        if page.url != old_url:
                            break
                        await asyncio.sleep(0.1)
                except Exception:
                    pass

            return {
                "success": True,
                "old_url": old_url,
                "new_url": page.url,
                "title": await page.title()
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def paginate_to_page(
        page: Page,
        target_page: int,
        page_number_selector: str,
        current_page: int = 1
    ) -> Dict[str, Any]:
        """Navigate to a specific page number."""
        if target_page == current_page:
            return {"success": True, "page": current_page}

        try:
            # Find and click the target page number
            page_selector = f"{page_number_selector}:has-text('{target_page}')"
            loc = page.locator(page_selector).first
            if not await loc.is_visible(timeout=3000):
                return {"success": False, "error": f"Page {target_page} not found in pagination"}

            old_url = page.url
            await loc.click(timeout=8000)

            try:
                await page.wait_for_load_state("domcontentloaded", timeout=settings.navigation_timeout_ms)
                for _ in range(50):
                    if page.url != old_url:
                        break
                    await asyncio.sleep(0.1)
            except Exception:
                pass

            return {
                "success": True,
                "page": target_page,
                "url": page.url,
                "title": await page.title()
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 7. File download handling
    @staticmethod
    async def download_file(page: Page, click_selector: str, target_filename: Optional[str] = None) -> Dict[str, Any]:
        try:
            dest_dir = Path(settings.downloads_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            async with page.expect_download(timeout=15000) as download_info:
                await page.locator(click_selector).first.click()
            download = await download_info.value
            raw_fname = target_filename or download.suggested_filename
            safe_ok, fname, reason = SecurityGuard.sanitize_download_filename(raw_fname)
            if not safe_ok:
                await download.cancel()
                return {"success": False, "error": reason}
            save_path = (dest_dir / fname).resolve()
            if not save_path.is_relative_to(dest_dir.resolve()):
                await download.cancel()
                return {"success": False, "error": "Download path traversal blocked"}
            await download.save_as(str(save_path))
            return {
                "success": True,
                "filename": fname,
                "path": str(save_path),
                "size_bytes": save_path.stat().st_size
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 8. Text & Screenshot
    @staticmethod
    async def capture_screenshot(page: Page, filepath: str, fmt: str = "jpeg", quality: int = 75) -> str:
        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
        # Use JPEG format with quality for resource efficiency
        if fmt.lower() == "jpeg" or fmt.lower() == "jpg":
            await page.screenshot(path=filepath, full_page=False, type="jpeg", quality=quality)
        else:
            await page.screenshot(path=filepath, full_page=False)

        # Apply resource enforcer compression if enabled
        try:
            from backend.core.resource_limits import get_resource_enforcer
            enforcer = get_resource_enforcer()
            limits = enforcer.get_screenshot_limits()

            # Check if file exceeds max size and compress if needed
            import os
            file_size_mb = os.path.getsize(filepath) / (1024 * 1024)
            if file_size_mb > limits["max_size_mb"]:
                # Read original and compress
                with open(filepath, "rb") as f:
                    original_data = f.read()
                compressed_data = enforcer.compress_screenshot(
                    original_data,
                    format=limits["format"],
                    quality=limits["quality"]
                )
                with open(filepath, "wb") as f:
                    f.write(compressed_data)
                logger.debug(f"Screenshot compressed post-capture: {file_size_mb:.2f}MB -> {len(compressed_data)/(1024*1024):.2f}MB")
        except Exception as e:
            logger.debug(f"Post-capture compression skipped: {e}")

        return filepath

    @staticmethod
    async def extract_text(page: Page, selector: Optional[str] = None) -> str:
        if selector:
            try:
                text = await page.locator(selector).first.inner_text(timeout=3000)
                if text and text.strip():
                    return text
            except Exception:
                pass
        try:
            # Prefer semantic main content so nav sidebars do not drown short snippets
            main_first = await page.evaluate(
                """() => {
                    const body = document.body;
                    if (!body) return '';
                    const mainEl = document.querySelector('main, [role="main"]');
                    const h1 = document.querySelector('h1');
                    const heading = h1 ? (h1.innerText || '').trim() : '';
                    if (mainEl) {
                        const t = (mainEl.innerText || '').trim();
                        if (t.length >= 30) {
                            return heading && !t.startsWith(heading) ? `${heading}\\n${t}` : t;
                        }
                    }
                    // General landmark stripping: exclude nav/aside/header/footer when substantial primary content remains
                    const clone = body.cloneNode(true);
                    clone.querySelectorAll('nav, aside, header, footer, [role="navigation"], script, style, noscript').forEach(n => n.remove());
                    const rawCleaned = (clone.innerText || clone.textContent || '');
                    const cleaned = rawCleaned
                        .split(/\\n+/)
                        .map(line => line.replace(/[ \\t]+/g, ' ').trim())
                        .filter(Boolean)
                        .join('\\n');
                    const full = (body.innerText || '').trim();
                    if (cleaned.length >= 30) {
                        return heading && !cleaned.startsWith(heading) ? `${heading}\\n${cleaned}` : cleaned;
                    }
                    return full;
                }"""
            )
            if isinstance(main_first, str) and main_first.strip():
                return main_first.strip()
        except Exception:
            pass
        try:
            return await page.inner_text("body", timeout=5000)
        except Exception:
            return ""

    # ==================== WORKSTREAM B: Pre-action overlay dismissal & Post-action re-observation ====================

    @staticmethod
    async def _dismiss_obstructing_overlays(page: Page) -> bool:
        """
        Dismiss any obstructing overlays (modals, popups, cookie banners, etc.) before interactions.
        Runs before every click, fill, type, select, hover action.
        Returns True if any overlay was dismissed.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("dismiss_obstructing_overlays") as span:
            span.set_attribute("bennie.component", "primitives")
            dismissed_any = False

            # Extended list of overlay dismiss selectors
            overlay_selectors = [
                # Cookie/consent banners
                'button:has-text("Accept all")',
                'button:has-text("Accept cookies")',
                'button:has-text("I agree")',
                'button:has-text("Accept")',
                'button:has-text("Allow all")',
                'button:has-text("Consent")',
                'button:has-text("Agree")',
                # Generic dismiss/close
                'button:has-text("Dismiss")',
                'button:has-text("Close")',
                'button:has-text("Skip")',
                'button:has-text("No thanks")',
                'button:has-text("Not now")',
                'button:has-text("Maybe later")',
                '[aria-label="Close"]',
                '[aria-label="close"]',
                '[aria-label="Dismiss"]',
                '[aria-label="dismiss"]',
                # Modal close buttons
                '[role="dialog"] button[aria-label="Close"]',
                '[role="dialog"] [aria-label="close"]',
                '.modal .close',
                '.modal-close',
                '.popup-close',
                # Overlay backdrop clicks (click outside modal to dismiss)
                '.modal-backdrop',
                '.overlay',
                '[data-testid="modal-backdrop"]',
                # Newsletter/subscription popups
                'button:has-text("No thanks")',
                'button:has-text("Not interested")',
                '[aria-label="Close newsletter"]',
                '[aria-label="Close popup"]',
            ]

            for sel in overlay_selectors:
                try:
                    loc = page.locator(sel).first
                    if await loc.is_visible(timeout=300):
                        # Check if it's actually obstructing (not just present but visible)
                        box = await loc.bounding_box()
                        if box and box["width"] > 0 and box["height"] > 0:
                            await loc.click(timeout=1000)
                            await asyncio.sleep(0.2)  # Allow animation to complete
                            dismissed_any = True
                            span.set_attribute("bennie.overlay.dismissed_selector", sel)
                except Exception:
                    pass

            # Also try clicking on modal backdrops/overlays to dismiss
            try:
                backdrop_selectors = [
                    '.modal-backdrop.show',
                    '.modal-overlay.show',
                    '.overlay.show',
                    '[role="dialog"] + .backdrop',
                    '.fade.show.modal-backdrop',
                ]
                for sel in backdrop_selectors:
                    loc = page.locator(sel).first
                    if await loc.is_visible(timeout=200):
                        await loc.click(timeout=500, position={"x": 10, "y": 10})  # Click corner
                        await asyncio.sleep(0.2)
                        dismissed_any = True
            except Exception:
                pass

            span.set_attribute("bennie.overlay.dismissed_any", dismissed_any)
            span.set_status(StatusCode.OK)
            return dismissed_any

    @staticmethod
    async def post_action_observe(page: Page, action_type: str, target_selector: Optional[str] = None) -> Dict[str, Any]:
        """
        Post-action re-observation for state-mutating actions.
        Triggers DOM re-extraction and state verification after:
        - click (navigation, form submission, UI state change)
        - navigate (page load)
        - fill (form state change)
        - select (dropdown state change)

        Returns observation result with new DOM state info.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("post_action_observe") as span:
            span.set_attribute("bennie.component", "primitives")
            span.set_attribute("bennie.action.type", action_type)
            if target_selector:
                span.set_attribute("bennie.action.target", target_selector)

            state_mutating_actions = {"click", "navigate", "fill", "select", "type"}

            if action_type not in state_mutating_actions:
                span.set_status(StatusCode.OK)
                return {"reobserved": False, "reason": "non_state_mutating_action"}

            try:
                # Wait for DOM mutations to settle
                await BrowserPrimitives.wait_for_dom_mutation(page, timeout=2000)

                # Wait for network idle if it was a navigation or form submission
                if action_type in ("navigate", "click", "select"):
                    await BrowserPrimitives.wait_for_network_idle(page, timeout=3000)

                # Extract fresh DOM state
                from backend.perception.dom_extractor import DOMExtractor
                fresh_elements = await DOMExtractor.extract_interactive_elements(page)

                # Get page title and URL
                title = ""
                url = page.url
                try:
                    title = await page.title()
                except Exception:
                    pass

                result = {
                    "reobserved": True,
                    "action_type": action_type,
                    "target_selector": target_selector,
                    "url": url,
                    "title": title,
                    "element_count": len(fresh_elements),
                    "elements": [
                        {
                            "id": el.id,
                            "tag": el.tag,
                            "text": el.text[:100] if el.text else "",
                            "role": el.role,
                            "bbox": el.bbox
                        }
                        for el in fresh_elements[:20]  # Limit for token efficiency
                    ]
                }

                span.set_attribute("bennie.reobservation.element_count", len(fresh_elements))
                span.set_status(StatusCode.OK)
                return result

            except Exception as e:
                span.set_status(StatusCode.ERROR, description=str(e))
                return {"reobserved": False, "error": str(e)}

    @staticmethod
    async def dismiss_common_modals(page: Page) -> bool:
        dismiss_selectors = [
            'button:has-text("Accept all")',
            'button:has-text("Accept cookies")',
            'button:has-text("I agree")',
            'button:has-text("Dismiss")',
            'button:has-text("Close")',
            '[aria-label="Close"]',
            '[aria-label="close"]'
        ]
        for sel in dismiss_selectors:
            try:
                loc = page.locator(sel).first
                if await loc.is_visible(timeout=400):
                    await loc.click(timeout=1000)
                    return True
            except Exception:
                pass
        return False

    # ==================== MULTI-STEP WORKFLOW SUPPORT ====================

    @staticmethod
    async def execute_workflow(
        page: Page,
        steps: List[Dict[str, Any]],
        continue_on_error: bool = False,
        verify_each_step: bool = False,
        vision_provider=None
    ) -> Dict[str, Any]:
        """
        Execute a multi-step workflow with optional verification at each step.

        Args:
            page: Playwright page
            steps: List of step dicts with keys: action, selector, value, expected_outcome, etc.
            continue_on_error: Whether to continue if a step fails
            verify_each_step: Whether to use vision to verify each step
            vision_provider: Vision provider instance for verification
        """
        results = []
        overall_success = True

        for i, step in enumerate(steps):
            action = step.get("action", "")
            step_result = {"step": i, "action": action, "success": False}

            try:
                if action == "navigate":
                    url = step.get("url", "")
                    step_result = await BrowserPrimitives.navigate(page, url)

                elif action == "click":
                    selector = step.get("selector", "")
                    step_result = await BrowserPrimitives.click(page, selector)

                elif action == "fill":
                    selector = step.get("selector", "")
                    value = step.get("value", "")
                    step_result = await BrowserPrimitives.fill(page, selector, value)

                elif action == "type":
                    selector = step.get("selector", "")
                    value = step.get("value", "")
                    press_enter = step.get("press_enter", False)
                    step_result = await BrowserPrimitives.type_text(page, selector, value, press_enter)

                elif action == "select":
                    selector = step.get("selector", "")
                    value = step.get("value")
                    label = step.get("label")
                    step_result = await BrowserPrimitives.select_option(page, selector, value, label)

                elif action == "scroll":
                    direction = step.get("direction", "down")
                    amount = step.get("amount", 500)
                    step_result = await BrowserPrimitives.scroll(page, direction, amount)

                elif action == "wait":
                    timeout = step.get("timeout", 3000)
                    await asyncio.sleep(timeout / 1000)
                    step_result = {"success": True, "action": "wait"}

                elif action == "scroll_to_load_more":
                    selector = step.get("selector", "")
                    max_clicks = step.get("max_clicks", 10)
                    step_result = await BrowserPrimitives.scroll_to_load_more(page, selector, max_clicks)

                elif action == "infinite_scroll":
                    condition_selector = step.get("condition_selector")
                    condition_script = step.get("condition_script")
                    max_scrolls = step.get("max_scrolls", 20)
                    step_result = await BrowserPrimitives.infinite_scroll_until(
                        page, condition_selector, condition_script, max_scrolls
                    )

                elif action == "paginate_next":
                    selector = step.get("selector", "")
                    step_result = await BrowserPrimitives.paginate_next(page, selector)

                elif action == "dismiss_overlays":
                    step_result = await BrowserPrimitives._dismiss_obstructing_overlays(page)
                    step_result = {"success": step_result, "action": "dismiss_overlays"}

                else:
                    step_result = {"success": False, "error": f"Unknown action: {action}"}

            except Exception as e:
                step_result = {"success": False, "error": str(e), "action": action}

            # Visual verification if enabled
            if verify_each_step and step_result.get("success") and vision_provider:
                expected = step.get("expected_outcome", "")
                if expected:
                    before_screenshot = step_result.get("_before_screenshot")
                    if not before_screenshot:
                        # Capture before next step
                        pass
                    verification = await vision_provider.verify_action_outcome(
                        page=page,
                        action=action,
                        target=step.get("selector", ""),
                        expected_outcome=expected,
                        before_screenshot=before_screenshot or b"",
                        step_count=0
                    )
                    step_result["verification"] = {
                        "verified": verification.success,
                        "confidence": verification.confidence,
                        "observed": verification.observed_change
                    }
                    if not verification.success:
                        step_result["verification_warning"] = "Visual verification failed"

            results.append(step_result)

            if not step_result.get("success", False):
                overall_success = False
                if not continue_on_error:
                    break

        return {
            "success": overall_success,
            "steps_completed": len(results),
            "total_steps": len(steps),
            "results": results
        }

    @staticmethod
    async def execute_form_workflow(
        page: Page,
        fields: List[Dict[str, Any]],
        submit_selector: Optional[str] = None,
        verify_submission: bool = False,
        vision_provider=None
    ) -> Dict[str, Any]:
        """
        Execute a form filling workflow.

        Args:
            page: Playwright page
            fields: List of field dicts with keys: selector, value, type (fill|select|type)
            submit_selector: Selector for submit button
            verify_submission: Whether to verify form submission
            vision_provider: Vision provider for verification
        """
        results = []

        for field in fields:
            selector = field.get("selector", "")
            value = field.get("value", "")
            field_type = field.get("type", "fill")

            if field_type == "fill":
                result = await BrowserPrimitives.fill(page, selector, value)
            elif field_type == "type":
                result = await BrowserPrimitives.type_text(page, selector, value)
            elif field_type == "select":
                result = await BrowserPrimitives.select_option(
                    page, selector,
                    value=field.get("value"),
                    label=field.get("label")
                )
            else:
                result = {"success": False, "error": f"Unknown field type: {field_type}"}

            results.append({"field": selector, **result})

            if not result.get("success"):
                return {"success": False, "results": results, "failed_field": selector}

        # Submit if selector provided
        if submit_selector:
            submit_result = await BrowserPrimitives.click(page, submit_selector)
            results.append({"field": "submit", **submit_result})

            if verify_submission and vision_provider:
                verification = await vision_provider.verify_action_outcome(
                    page=page,
                    action="form_submit",
                    target=submit_selector,
                    expected_outcome="Form submitted successfully",
                    before_screenshot=b"",  # Would need to capture before
                    step_count=0
                )
                results[-1]["verification"] = {
                    "verified": verification.success,
                    "confidence": verification.confidence
                }

        return {"success": True, "results": results}

    # ==================== VISUAL VERIFICATION INTEGRATION ====================

    @staticmethod
    async def verify_with_vision(
        page: Page,
        vision_provider,
        action: str,
        target: str,
        expected_outcome: str,
        before_screenshot: bytes
    ) -> Dict[str, Any]:
        """
        Verify action outcome using vision provider.
        """
        try:
            verification = await vision_provider.verify_action_outcome(
                page=page,
                action=action,
                target=target,
                expected_outcome=expected_outcome,
                before_screenshot=before_screenshot,
                step_count=0
            )

            return {
                "verified": verification.success,
                "expected": verification.expected_change,
                "observed": verification.observed_change,
                "confidence": verification.confidence,
                "diff_regions": verification.diff_regions
            }
        except Exception as e:
            return {"verified": False, "error": str(e)}

    # ==================== ADVANCED INTERACTION PATTERNS ====================

    @staticmethod
    async def drag_and_drop(
        page: Page,
        source_selector: str,
        target_selector: str
    ) -> Dict[str, Any]:
        """Perform drag and drop operation."""
        try:
            source = page.locator(source_selector).first
            target = page.locator(target_selector).first

            await source.wait_for(state="visible", timeout=8000)
            await target.wait_for(state="visible", timeout=8000)

            source_box = await source.bounding_box()
            target_box = await target.bounding_box()

            if not source_box or not target_box:
                return {"success": False, "error": "Could not get bounding boxes"}

            await page.mouse.move(source_box["x"] + source_box["width"] / 2, source_box["y"] + source_box["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(target_box["x"] + target_box["width"] / 2, target_box["y"] + target_box["height"] / 2)
            await page.mouse.up()

            await asyncio.sleep(0.3)

            return {"success": True, "action": "drag_and_drop"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def hover_and_click(
        page: Page,
        hover_selector: str,
        click_selector: str,
        wait_after_hover: float = 0.3
    ) -> Dict[str, Any]:
        """Hover over an element to reveal a menu, then click an item."""
        try:
            # Hover to reveal
            await BrowserPrimitives.hover(page, hover_selector)
            await asyncio.sleep(wait_after_hover)

            # Click the revealed item
            result = await BrowserPrimitives.click(page, click_selector)
            return result
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def wait_for_element_state(
        page: Page,
        selector: str,
        state: str = "visible",
        timeout: int = 10000,
        poll_interval: int = 100
    ) -> Dict[str, Any]:
        """Wait for element to reach a specific state with detailed feedback."""
        try:
            loc = page.locator(selector).first
            await loc.wait_for(state=state, timeout=timeout)

            # Get final state info
            box = await loc.bounding_box()
            is_visible = await loc.is_visible()
            is_enabled = await loc.is_enabled()

            return {
                "success": True,
                "state": state,
                "visible": is_visible,
                "enabled": is_enabled,
                "bbox": box
            }
        except PlaywrightTimeoutError:
            return {"success": False, "error": f"Timeout waiting for {state} state"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def switch_to_frame(
        page: Page,
        frame_selector: str
    ) -> Dict[str, Any]:
        """Switch to an iframe and return frame locator."""
        try:
            frame_loc = page.frame_locator(frame_selector)
            # Test that frame is accessible
            await frame_loc.locator("body").first.wait_for(state="attached", timeout=5000)
            return {"success": True, "frame_locator": frame_loc}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    async def handle_file_upload(
        page: Page,
        file_input_selector: str,
        file_paths: List[str]
    ) -> Dict[str, Any]:
        """Handle file upload via input element."""
        try:
            loc = page.locator(file_input_selector).first
            await loc.set_input_files(file_paths)
            return {"success": True, "files": file_paths}
        except Exception as e:
            return {"success": False, "error": str(e)}
