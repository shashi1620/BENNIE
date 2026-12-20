"""
Browser Management - Bennie 2.0

Manages Playwright browser instances with pooling, configuration,
and lifecycle management.
"""
from dataclasses import dataclass
from typing import Optional, Dict, Any, List
from contextlib import asynccontextmanager
import logging
import asyncio

logger = logging.getLogger(__name__)


@dataclass
class BrowserConfig:
    """Browser configuration."""
    headless: bool = True
    browser_type: str = "chromium"  # chromium, firefox, webkit
    viewport: Dict[str, int] = None
    user_agent: Optional[str] = None
    locale: str = "en-US"
    timezone: str = "UTC"
    permissions: List[str] = None
    extra_args: List[str] = None
    slow_mo: int = 0
    devtools: bool = False

    def __post_init__(self):
        if self.viewport is None:
            self.viewport = {"width": 1280, "height": 720}
        if self.permissions is None:
            self.permissions = ["geolocation", "notifications"]
        if self.extra_args is None:
            self.extra_args = [
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
            ]


class BrowserManager:
    """
    Manages browser lifecycle and page pools.

    Provides:
    - Browser launch/close
    - Page pool for concurrent operations
    - Context isolation for tasks
    - Resource cleanup
    """

    _instance: Optional["BrowserManager"] = None

    def __init__(self, config: Optional[BrowserConfig] = None):
        self.config = config or BrowserConfig()
        self._playwright = None
        self._browser = None
        self._contexts: List[Any] = []
        self._pages: List[Any] = []
        self._sessions: Dict[str, Dict[str, Any]] = {}  # session_id -> {"context": ..., "page": ...}
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self._last_dialog: Optional[Dict[str, Any]] = None
        self._user_takeover: Dict[str, bool] = {}  # session_id -> enabled

    @classmethod
    def get_instance(cls, config: Optional[BrowserConfig] = None) -> "BrowserManager":
        """Get or create the global BrowserManager instance."""
        if cls._instance is None:
            cls._instance = cls(config)
        return cls._instance

    @classmethod
    def set_instance(cls, instance: "BrowserManager"):
        """Set the global BrowserManager instance."""
        cls._instance = instance

    async def initialize(self):
        """Initialize Playwright and launch browser (idempotent, lock-protected, auto-recovers dead browser)."""
        async with self._init_lock:
            if self._initialized and self._browser is not None:
                try:
                    if self._browser.is_connected():
                        return
                except Exception:
                    pass
                logger.warning("Browser disconnected; re-initializing Playwright Chromium.")
                self._initialized = False
                self._browser = None
                if self._playwright is not None:
                    try:
                        await self._playwright.stop()
                    except Exception:
                        pass
                    self._playwright = None

            try:
                from playwright.async_api import async_playwright
                self._playwright = await async_playwright().start()

                browser_type = getattr(self._playwright, self.config.browser_type)
                self._browser = await browser_type.launch(
                    headless=self.config.headless,
                    slow_mo=self.config.slow_mo,
                    args=self.config.extra_args
                )

                self._initialized = True
                logger.info(f"Browser initialized: {self.config.browser_type}")

            except ImportError:
                logger.warning("Playwright not installed, browser automation unavailable")
                raise RuntimeError("Playwright not installed. Run: pip install playwright && playwright install")
            except Exception as e:
                self._initialized = False
                self._browser = None
                logger.error(f"Browser initialization failed: {e}")
                raise

    async def create_context(self, **options) -> Any:
        """Create a new browser context with bounded recovery if browser disconnected."""
        if not self.is_initialized:
            await self.initialize()

        default_options = {
            "viewport": self.config.viewport,
            "user_agent": self.config.user_agent,
            "locale": self.config.locale,
            "timezone_id": self.config.timezone,
            "permissions": self.config.permissions,
        }
        default_options.update(options)

        try:
            context = await self._browser.new_context(**default_options)
        except Exception as e:
            logger.warning(f"new_context failed ({e}); restarting browser once.")
            self._initialized = False
            await self.initialize()
            context = await self._browser.new_context(**default_options)
        self._contexts.append(context)
        return context

    async def create_page(self, context=None) -> Any:
        """Create a new page."""
        if not self._initialized:
            await self.initialize()

        if context is None:
            context = await self.create_context()

        page = await context.new_page()
        self._pages.append(page)

        # Set up dialog listener to capture dialogs
        page.on("dialog", self._handle_dialog)

        return page

    def _handle_dialog(self, dialog):
        """Handle dialog events and store the last dialog."""
        self._last_dialog = {
            "type": dialog.type,
            "message": dialog.message,
            "default_value": dialog.default_value,
        }
        # Accept confirm dialogs, dismiss others
        if dialog.type == "confirm":
            asyncio.create_task(dialog.accept())
        else:
            asyncio.create_task(dialog.dismiss())

    def get_last_dialog(self) -> Optional[Dict[str, Any]]:
        """Get the last dialog that was triggered."""
        return self._last_dialog

    @asynccontextmanager
    async def page(self, context_options: Dict = None):
        """Context manager for page lifecycle."""
        context = await self.create_context(**(context_options or {}))
        page = await context.new_page()
        try:
            yield page
        finally:
            await page.close()
            await context.close()

    async def close(self):
        """Close all resources."""
        for page in self._pages:
            try:
                await page.close()
            except:
                pass
        self._pages.clear()

        for context in self._contexts:
            try:
                await context.close()
            except:
                pass
        self._contexts.clear()

        if self._browser:
            try:
                await self._browser.close()
            except:
                pass
            self._browser = None

        if self._playwright:
            try:
                await self._playwright.stop()
            except:
                pass
            self._playwright = None

        self._initialized = False
        logger.info("Browser closed")

    @property
    def is_initialized(self) -> bool:
        if not self._initialized or self._browser is None:
            return False
        try:
            return bool(self._browser.is_connected())
        except Exception:
            return False

    async def ensure_browser(self) -> bool:
        """Pre-warm Playwright Chromium if not already initialized (Work Mode only)."""
        if not self.is_initialized:
            await self.initialize()
        return self.is_initialized

    async def reset_workspace_tabs(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Reset browser for a new task without wiping cookies/logins:
        closes extra tabs, returns primary tab to about:blank, and resets takeover state.
        """
        closed_tabs = 0
        if session_id and session_id in self._user_takeover:
            self._user_takeover[session_id] = False
        self._user_takeover["_global_default"] = False

        if not self._initialized:
            return {"reset": True, "closed_tabs": 0}

        if len(self._pages) > 1:
            primary = self._pages[0]
            for extra in list(self._pages[1:]):
                try:
                    await extra.close()
                    closed_tabs += 1
                except Exception:
                    pass
            self._pages = [primary]

        if self._pages:
            try:
                await self._pages[0].goto("about:blank")
            except Exception:
                pass

        return {"reset": True, "closed_tabs": closed_tabs}

    @property
    def browser(self):
        return self._browser

    @property
    def active_pages(self) -> int:
        return len(self._pages)

    @property
    def active_contexts(self) -> int:
        return len(self._contexts)

    async def get_status(self) -> Dict[str, Any]:
        """Get browser status for health checks."""
        # Global user takeover: true if any session has it or global default is set
        user_takeover_active = any(self._user_takeover.values()) or self._user_takeover.get("_global_default", False)
        return {
            "initialized": self._initialized,
            "browser_type": self.config.browser_type if self.config else "unknown",
            "headless": self.config.headless if self.config else True,
            "active_pages": len(self._pages),
            "active_contexts": len(self._contexts),
            "playwright_running": self._playwright is not None,
            "browser_connected": self._browser is not None and self._browser.is_connected() if self._browser else False,
            "user_takeover": user_takeover_active,
        }

    async def get_page(self, session_id: str = None, context_options: Dict = None):
        """Get or create a page for a session (replaces closed/stale pages)."""
        if not self.is_initialized:
            await self.initialize()

        # If session_id provided and session exists, return existing page if still open
        if session_id and session_id in self._sessions:
            cached_page = self._sessions[session_id].get("page")
            try:
                if cached_page is not None and not cached_page.is_closed():
                    return cached_page
            except Exception:
                pass
            self._sessions.pop(session_id, None)

        # Create new context and page for session
        context = await self.create_context(**(context_options or {}))
        page = await context.new_page()
        self._pages.append(page)
        self._contexts.append(context)

        # Set up dialog listener
        page.on("dialog", self._handle_dialog)

        # Track session if session_id provided
        if session_id:
            self._sessions[session_id] = {"context": context, "page": page}

        return page

    async def close_session(self, session_id: str):
        """Close a specific session by session_id."""
        if session_id in self._sessions:
            session = self._sessions[session_id]
            page = session.get("page")
            context = session.get("context")

            if page:
                try:
                    await page.close()
                except Exception:
                    pass
                # Remove from _pages list
                if page in self._pages:
                    self._pages.remove(page)

            if context:
                try:
                    await context.close()
                except Exception:
                    pass
                # Remove from _contexts list
                if context in self._contexts:
                    self._contexts.remove(context)

            del self._sessions[session_id]
            logger.debug(f"Closed session: {session_id}")

    # ==================== TAB MANAGEMENT ====================

    async def create_tab(self, url: str = "about:blank") -> Dict[str, Any]:
        """Create a new tab (page) and return tab info."""
        if not self._initialized:
            await self.initialize()

        context = await self.create_context()
        page = await context.new_page()
        self._pages.append(page)
        self._contexts.append(context)

        # Set up dialog listener
        page.on("dialog", self._handle_dialog)

        # Navigate to URL if provided
        if url and url != "about:blank":
            await page.goto(url, wait_until="domcontentloaded")

        tab_index = len(self._pages) - 1
        return {
            "success": True,
            "tab_index": tab_index,
            "total_tabs": len(self._pages),
            "url": page.url,
        }

    async def get_tabs(self) -> List[Dict[str, Any]]:
        """Get list of all tabs."""
        tabs = []
        for i, page in enumerate(self._pages):
            try:
                title = await page.title()
            except Exception:
                title = ""
            tabs.append({
                "index": i,
                "url": page.url,
                "title": title,
                "is_active": i == len(self._pages) - 1,  # Last created is active
            })
        return tabs

    async def switch_tab(self, index: int) -> Dict[str, Any]:
        """Switch to a tab by index."""
        if index < 0 or index >= len(self._pages):
            return {"success": False, "error": f"Invalid tab index: {index}"}

        # Bring the tab to front by bringing its context to front
        # In Playwright, we can't easily reorder tabs, but we can track active tab
        # For now, just return success and the tab info
        page = self._pages[index]
        try:
            title = await page.title()
        except Exception:
            title = ""
        return {
            "success": True,
            "tab_index": index,
            "url": page.url,
            "title": title,
        }

    async def close_tab(self, index: int) -> Dict[str, Any]:
        """Close a tab by index."""
        if index < 0 or index >= len(self._pages):
            return {"success": False, "error": f"Invalid tab index: {index}"}

        page = self._pages[index]
        context = self._contexts[index] if index < len(self._contexts) else None

        try:
            await page.close()
        except Exception:
            pass

        if context:
            try:
                await context.close()
            except Exception:
                pass

        # Remove from lists
        self._pages.pop(index)
        if context and context in self._contexts:
            self._contexts.remove(context)

        return {
            "success": True,
            "closed_index": index,
            "remaining_tabs": len(self._pages),
        }

    # ==================== USER TAKEOVER ====================

    def is_user_takeover(self, session_id: str = None) -> bool:
        """Check if user takeover mode is active for a session (or globally if no session_id)."""
        if session_id:
            return self._user_takeover.get(session_id, False)
        # Global check: any session has takeover enabled, or global default
        return any(self._user_takeover.values()) or self._user_takeover.get("_global_default", False)

    def set_user_takeover(self, enabled: bool, session_id: str = None):
        """Enable or disable user takeover mode for a session (or globally if no session_id)."""
        if session_id:
            self._user_takeover[session_id] = enabled
            logger.debug(f"User takeover for session {session_id} set to: {enabled}")
        else:
            # Global toggle: set all existing sessions AND global default
            for sid in self._user_takeover:
                self._user_takeover[sid] = enabled
            self._user_takeover["_global_default"] = enabled
            logger.debug(f"Global user takeover set to: {enabled}")


# Global browser manager
_global_browser_manager: Optional[BrowserManager] = None


def get_browser_manager(config: Optional[BrowserConfig] = None) -> BrowserManager:
    """Get or create the global BrowserManager instance."""
    global _global_browser_manager
    if _global_browser_manager is None:
        _global_browser_manager = BrowserManager(config)
    return _global_browser_manager


def set_browser_manager(manager: BrowserManager):
    """Set the global BrowserManager instance."""
    global _global_browser_manager
    _global_browser_manager = manager


async def close_browser_manager():
    """Close the global browser manager."""
    global _global_browser_manager
    if _global_browser_manager:
        await _global_browser_manager.close()
        _global_browser_manager = None