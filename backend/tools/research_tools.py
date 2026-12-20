from typing import Any, Dict, List, Optional, Set, Type

from backend.execution.browser import BrowserManager
from backend.research.search_providers import SearchProviderManager, clean_research_query
from backend.tools.registry import BaseTool
from backend.tools.schemas import WebSearchInput, WebSearchOutput


class WebSearchTool(BaseTool):
    name = "web_search"
    description = (
        "Discovers distinct external sources for a query using search providers "
        "with automatic HTTP 429 backoff and fallback."
    )
    input_schema = WebSearchInput
    output_schema = WebSearchOutput
    authorized_specialists: Set[str] = {"research_specialist", "supervisor"}
    timeout_seconds: float = 60.0
    rate_limit_per_minute: int = 30

    async def execute(self, params: WebSearchInput, context: Optional[Dict[str, Any]] = None) -> WebSearchOutput:
        try:
            manager = BrowserManager.get_instance()
            page = await manager.get_page(params.session_id)

            clean_q = clean_research_query(params.query)
            if not clean_q:
                clean_q = params.query

            search_mgr = SearchProviderManager()
            result = await search_mgr.search_and_discover_sources(
                page=page,
                query=clean_q,
                desired_count=params.desired_count or 3,
            )

            discovered_urls = result.get("discovered_urls", [])
            blocked = result.get("blocked", False)
            provider_used = result.get("provider", "unknown")

            if blocked and not discovered_urls:
                return WebSearchOutput(
                    success=False,
                    error=f"Search providers blocked or returned rate limits (HTTP 429)",
                    query=clean_q,
                    provider_used=provider_used,
                    discovered_urls=[],
                    distinct_count=0,
                    blocked=True,
                    suggestion=result.get("suggestion"),
                )

            return WebSearchOutput(
                success=True,
                query=clean_q,
                provider_used=provider_used,
                discovered_urls=discovered_urls,
                distinct_count=len(discovered_urls),
                blocked=blocked,
                data={
                    "query": clean_q,
                    "provider": provider_used,
                    "discovered_urls": discovered_urls,
                },
            )
        except Exception as exc:
            return WebSearchOutput(
                success=False,
                error=f"Error executing web_search: {exc}",
                query=params.query,
                discovered_urls=[],
                distinct_count=0,
            )

