import os
import uuid
from typing import Any, Dict, Optional, Set, Type
from pathlib import Path

from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.safety.security import SecurityGuard
from backend.tools.registry import BaseTool
from backend.tools.schemas import (
    BrowserClickInput,
    BrowserClickOutput,
    BrowserExtractInput,
    BrowserExtractOutput,
    BrowserNavigateInput,
    BrowserNavigateOutput,
    BrowserScreenshotInput,
    BrowserScreenshotOutput,
    BrowserTypeInput,
    BrowserTypeOutput,
)


class BrowserNavigateTool(BaseTool):
    name = "browser_navigate"
    description = "Navigates browser to a verified, security-checked target URL and dismisses modals."
    input_schema = BrowserNavigateInput
    output_schema = BrowserNavigateOutput
    authorized_specialists: Set[str] = {"browser_specialist", "supervisor", "research_specialist"}
    timeout_seconds: float = 45.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: BrowserNavigateInput, context: Optional[Dict[str, Any]] = None) -> BrowserNavigateOutput:
        is_safe, norm_url, reason = SecurityGuard.validate_navigation_url(params.url)
        if not is_safe:
            return BrowserNavigateOutput(
                success=False,
                blocked=True,
                error=f"Navigation rejected by SecurityGuard: {reason}",
                current_url="",
                page_title="",
            )

        try:
            manager = BrowserManager.get_instance()
            page = await manager.get_page(params.session_id, create_if_missing=True)
            nav_res = await BrowserPrimitives.navigate(
                page,
                norm_url,
            )
            if not nav_res.get("success", False):
                return BrowserNavigateOutput(
                    success=False,
                    error=nav_res.get("error", "Navigation failed"),
                    current_url=page.url or norm_url,
                    page_title=await page.title() if page else "",
                    status_code=nav_res.get("status"),
                )

            # Dismiss modals gracefully
            await BrowserPrimitives.dismiss_common_modals(page)

            title = await page.title()
            return BrowserNavigateOutput(
                success=True,
                current_url=page.url,
                page_title=title,
                status_code=nav_res.get("status", 200),
                data={"url": page.url, "title": title},
            )
        except Exception as exc:
            return BrowserNavigateOutput(
                success=False,
                error=f"Error executing browser_navigate: {exc}",
                current_url=norm_url,
            )


class BrowserClickTool(BaseTool):
    name = "browser_click"
    description = "Clicks on an element specified by CSS selector or visual coordinates."
    input_schema = BrowserClickInput
    output_schema = BrowserClickOutput
    authorized_specialists: Set[str] = {"browser_specialist"}
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: BrowserClickInput, context: Optional[Dict[str, Any]] = None) -> BrowserClickOutput:
        try:
            manager = BrowserManager.get_instance()
            try:
                page = await manager.get_page(params.session_id, create_if_missing=False)
            except RuntimeError as sess_err:
                return BrowserClickOutput(
                    success=False,
                    error=f"Browser session unavailable: {sess_err}",
                )
            old_url = page.url

            if params.coordinates:
                x = float(params.coordinates.get("x", 0))
                y = float(params.coordinates.get("y", 0))
                click_res = await BrowserPrimitives.click_coordinates(page, x, y)
                if not click_res.get("success", False):
                    return BrowserClickOutput(
                        success=False,
                        error=click_res.get("error", f"Coordinate click failed at ({x}, {y})"),
                        new_url=page.url,
                    )
                new_url = page.url
                return BrowserClickOutput(
                    success=True,
                    clicked_selector=f"coord({x},{y})",
                    new_url=new_url,
                    url_changed=(new_url != old_url),
                )

            selector = params.selector
            if not selector and params.element_id is not None:
                selector = f"[data-bennie-id='{params.element_id}']"

            if not selector:
                return BrowserClickOutput(
                    success=False,
                    error="Neither selector, element_id, nor coordinates provided for click",
                )

            click_res = await BrowserPrimitives.click(page, selector)
            if not click_res.get("success", False):
                return BrowserClickOutput(
                    success=False,
                    error=click_res.get("error", f"Click failed on selector '{selector}'"),
                    clicked_selector=selector,
                    new_url=page.url,
                )

            new_url = page.url
            return BrowserClickOutput(
                success=True,
                clicked_selector=selector,
                new_url=new_url,
                url_changed=(new_url != old_url),
                data={"selector": selector, "new_url": new_url},
            )
        except Exception as exc:
            return BrowserClickOutput(
                success=False,
                error=f"Error executing browser_click: {exc}",
            )


class BrowserTypeTool(BaseTool):
    name = "browser_type"
    description = "Types text into a target input element, optionally pressing Enter."
    input_schema = BrowserTypeInput
    output_schema = BrowserTypeOutput
    authorized_specialists: Set[str] = {"browser_specialist"}
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: BrowserTypeInput, context: Optional[Dict[str, Any]] = None) -> BrowserTypeOutput:
        try:
            manager = BrowserManager.get_instance()
            try:
                page = await manager.get_page(params.session_id, create_if_missing=False)
            except RuntimeError as sess_err:
                return BrowserTypeOutput(
                    success=False,
                    error=f"Browser session unavailable: {sess_err}",
                )

            selector = params.selector
            if not selector and params.element_id is not None:
                selector = f"[data-bennie-id='{params.element_id}']"

            if not selector:
                return BrowserTypeOutput(
                    success=False,
                    error="No selector or element_id provided for typing",
                )

            if params.press_enter or not params.clear_first:
                res = await BrowserPrimitives.type_text(page, selector, params.text, press_enter=params.press_enter)
            else:
                res = await BrowserPrimitives.fill(page, selector, params.text)

            if not res.get("success", False):
                return BrowserTypeOutput(
                    success=False,
                    error=res.get("error", f"Typing failed on '{selector}'"),
                    target_selector=selector,
                )

            return BrowserTypeOutput(
                success=True,
                typed_length=len(params.text),
                target_selector=selector,
                data={"selector": selector, "length": len(params.text)},
            )
        except Exception as exc:
            return BrowserTypeOutput(
                success=False,
                error=f"Error executing browser_type: {exc}",
            )


class BrowserExtractTool(BaseTool):
    name = "browser_extract"
    description = "Extracts visible readable text from the current page or a scoped selector."
    input_schema = BrowserExtractInput
    output_schema = BrowserExtractOutput
    authorized_specialists: Set[str] = {"browser_specialist", "research_specialist", "supervisor"}
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: BrowserExtractInput, context: Optional[Dict[str, Any]] = None) -> BrowserExtractOutput:
        try:
            manager = BrowserManager.get_instance()
            try:
                page = await manager.get_page(params.session_id, create_if_missing=False)
            except RuntimeError as sess_err:
                return BrowserExtractOutput(
                    success=False,
                    error=f"Browser session unavailable: {sess_err}",
                )

            curr_url = page.url or ""
            if curr_url in ("about:blank", ""):
                return BrowserExtractOutput(
                    success=False,
                    error="Extraction failed: page is uninitialized about:blank with no loaded content.",
                    current_url=curr_url,
                )

            raw_text = await BrowserPrimitives.extract_text(page, selector=params.selector)
            text = (raw_text or "").strip()
            if params.selector and not text:
                return BrowserExtractOutput(
                    success=False,
                    error=f"No content found matching selector '{params.selector}' on {curr_url}",
                    current_url=curr_url,
                )

            if not text:
                return BrowserExtractOutput(
                    success=False,
                    error=f"No readable text content extracted from page at {curr_url}",
                    current_url=curr_url,
                )

            if len(text) > params.max_length:
                text = text[:params.max_length]

            title = await page.title()
            return BrowserExtractOutput(
                success=True,
                extracted_text=text,
                character_count=len(text),
                current_url=curr_url,
                page_title=title,
                data={"text": text, "url": curr_url, "title": title},
            )
        except Exception as exc:
            return BrowserExtractOutput(
                success=False,
                error=f"Error executing browser_extract: {exc}",
            )


class BrowserScreenshotTool(BaseTool):
    name = "browser_screenshot"
    description = "Captures a full viewport screenshot of the current page."
    input_schema = BrowserScreenshotInput
    output_schema = BrowserScreenshotOutput
    authorized_specialists: Set[str] = {"browser_specialist", "supervisor", "reviewer"}
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: BrowserScreenshotInput, context: Optional[Dict[str, Any]] = None) -> BrowserScreenshotOutput:
        try:
            manager = BrowserManager.get_instance()
            try:
                page = await manager.get_page(params.session_id, create_if_missing=False)
            except RuntimeError as sess_err:
                return BrowserScreenshotOutput(
                    success=False,
                    error=f"Browser session unavailable: {sess_err}",
                )

            shots_dir = Path("data/screenshots")
            shots_dir.mkdir(parents=True, exist_ok=True)

            fname = params.filename or f"shot_{uuid.uuid4().hex[:8]}.png"
            full_path = (shots_dir / fname).resolve()

            shot_res = await BrowserPrimitives.capture_screenshot(page, str(full_path))
            if not shot_res.get("success", False):
                return BrowserScreenshotOutput(
                    success=False,
                    error=shot_res.get("error", "Screenshot capture failed"),
                )

            return BrowserScreenshotOutput(
                success=True,
                screenshot_path=str(full_path),
                relative_path=f"data/screenshots/{fname}",
                data={"path": str(full_path)},
            )
        except Exception as exc:
            return BrowserScreenshotOutput(
                success=False,
                error=f"Error executing browser_screenshot: {exc}",
            )

