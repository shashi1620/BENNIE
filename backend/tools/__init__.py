from backend.tools.browser_tools import (
    BrowserClickTool,
    BrowserExtractTool,
    BrowserNavigateTool,
    BrowserScreenshotTool,
    BrowserTypeTool,
)
from backend.tools.compute_tools import CalculateTool
from backend.tools.file_tools import FileOperationTool
from backend.tools.registry import BaseTool, ToolRegistry
from backend.tools.research_tools import WebSearchTool
from backend.tools.report_synthesizer_tool import ReportSynthesizerTool
from backend.tools.schemas import (
    BaseToolInput,
    BaseToolOutput,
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
    ToolExecutionLog,
    ToolMetadata,
    WebSearchInput,
    WebSearchOutput,
)


def register_default_tools(registry: ToolRegistry) -> None:
    """Registers standard Bennie tools in the registry."""
    registry.register(BrowserNavigateTool())
    registry.register(BrowserClickTool())
    registry.register(BrowserTypeTool())
    registry.register(BrowserExtractTool())
    registry.register(BrowserScreenshotTool())
    registry.register(WebSearchTool())
    registry.register(ReportSynthesizerTool())
    registry.register(CalculateTool())
    registry.register(FileOperationTool())


# Initialize default tools in singleton
register_default_tools(ToolRegistry.get_instance())

__all__ = [
    "BaseTool",
    "ToolRegistry",
    "register_default_tools",
    "BrowserNavigateTool",
    "BrowserClickTool",
    "BrowserTypeTool",
    "BrowserExtractTool",
    "BrowserScreenshotTool",
    "WebSearchTool",
    "ReportSynthesizerTool",
    "BaseToolInput",
    "BaseToolOutput",
    "BrowserNavigateInput",
    "BrowserNavigateOutput",
    "BrowserClickInput",
    "BrowserClickOutput",
    "BrowserTypeInput",
    "BrowserTypeOutput",
    "BrowserExtractInput",
    "BrowserExtractOutput",
    "BrowserScreenshotInput",
    "BrowserScreenshotOutput",
    "WebSearchInput",
    "WebSearchOutput",
    "ToolMetadata",
    "ToolExecutionLog",
]

