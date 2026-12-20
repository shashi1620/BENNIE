import os
import sys
from typing import Dict, List, Literal, Optional, Set
from pydantic import BaseModel, Field


class MCPServerConfig(BaseModel):
    """
    Configuration specification for an individual MCP Server.
    Strictly controls command execution boundaries, credential isolation, and permissions.
    """
    name: str = Field(..., description="Unique alphanumeric identifier for the MCP server")
    transport: Literal["stdio", "sse"] = "stdio"
    command: Optional[str] = None
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(
        default_factory=dict,
        description="Explicit environment variables passed to child process (credentials isolated)",
    )
    url: Optional[str] = Field(None, description="URL for SSE/HTTP transports (SSRF checked)")
    enabled: bool = True
    allowed_tools: List[str] = Field(
        default_factory=lambda: ["*"],
        description="Allowlist of tool names exposed by this server",
    )
    sensitive_tools: Set[str] = Field(
        default_factory=set,
        description="Set of tool names requiring explicit human approval before execution",
    )
    authorized_specialists: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Mapping of tool name to authorized specialist agent roles",
    )
    idempotency_token_tools: Set[str] = Field(
        default_factory=set,
        description="Set of tool names on this server verified to support external idempotency tokens",
    )
    status_check_tools: Set[str] = Field(
        default_factory=set,
        description="Set of tool names on this server verified to support external status query checks",
    )
    timeout_seconds: float = 30.0


class MCPServerRegistry:
    """
    In-memory registry of authorized MCP Server configurations.
    Enforces allowlisting to prevent connections to arbitrary or untrusted servers.
    """
    _instance: Optional["MCPServerRegistry"] = None

    def __init__(self):
        self._servers: Dict[str, MCPServerConfig] = {}
        self._init_defaults()

    @classmethod
    def get_instance(cls) -> "MCPServerRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> "MCPServerRegistry":
        cls._instance = cls()
        return cls._instance

    def _init_defaults(self):
        """Registers default trusted local MCP server for Bennie."""
        token_tools_env = {
            t.strip() for t in os.environ.get("BENNIE_TOKEN_TOOLS", "").split(",") if t.strip()
        }
        status_tools_env = {
            t.strip() for t in os.environ.get("BENNIE_STATUS_CHECK_TOOLS", "").split(",") if t.strip()
        }
        default_local = MCPServerConfig(
            name="local_tools",
            transport="stdio",
            command=sys.executable,
            args=["-m", "backend.bennie_mcp.local_server"],
            env={},
            enabled=True,
            allowed_tools=["*"],
            sensitive_tools={"delete_file_sensitive", "system_execute_action"},
            authorized_specialists={
                "calculate": ["research_specialist", "browser_specialist", "general"],
                "summarize_text": ["research_specialist", "general"],
                "system_info": ["general", "research_specialist"],
                "delete_file_sensitive": ["general"],
                "external_side_effect_action": ["general", "research_specialist", "browser_specialist"],
            },
            idempotency_token_tools=token_tools_env,
            status_check_tools=status_tools_env,
            timeout_seconds=30.0,
        )
        self.register_server(default_local)

    def register_server(self, config: MCPServerConfig) -> None:
        if not config.name or not config.name.isalnum() and "_" not in config.name:
            raise ValueError(f"Invalid server name '{config.name}': must be alphanumeric/underscore.")
        self._servers[config.name] = config

    def get_server(self, name: str) -> Optional[MCPServerConfig]:
        return self._servers.get(name)

    def list_servers(self) -> List[MCPServerConfig]:
        return list(self._servers.values())

    def unregister_server(self, name: str) -> bool:
        return self._servers.pop(name, None) is not None

