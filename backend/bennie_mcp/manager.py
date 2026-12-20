import asyncio
import logging
from typing import Dict, List, Optional

from backend.bennie_mcp.adapter import MCPToolAdapter
from backend.bennie_mcp.client import SecureMCPClient
from backend.bennie_mcp.config import MCPServerConfig, MCPServerRegistry
from backend.tools.registry import ToolRegistry

logger = logging.getLogger("bennie.mcp.manager")


class MCPManager:
    """
    High-level manager orchestrating MCP server connections, dynamic ToolRegistry registration,
    and lifecycle teardown.
    """
    _instance: Optional["MCPManager"] = None

    def __init__(self, registry: Optional[MCPServerRegistry] = None):
        self.server_registry = registry or MCPServerRegistry.get_instance()
        self.clients: Dict[str, SecureMCPClient] = {}
        self.registered_adapter_names: Dict[str, List[str]] = {}

    @classmethod
    def get_instance(cls) -> "MCPManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> "MCPManager":
        cls._instance = cls()
        return cls._instance

    def get_client(self, server_name: str) -> Optional[SecureMCPClient]:
        return self.clients.get(server_name)

    async def connect_and_register_server(self, server_name: str) -> List[str]:
        """
        Connects to an authorized MCP server, discovers its tools, and dynamically registers
        them into Bennie's centralized ToolRegistry.
        Returns the list of registered tool names.
        """
        config = self.server_registry.get_server(server_name)
        if not config:
            raise ValueError(f"MCP server '{server_name}' is not in the authorized server registry.")
        if not config.enabled:
            logger.info(f"MCP server '{server_name}' is disabled; skipping.")
            return []

        # Create client if not already present
        if server_name not in self.clients:
            self.clients[server_name] = SecureMCPClient(config)

        client = self.clients[server_name]
        connected = await client.connect()
        if not connected:
            logger.warning(f"Failed to connect to MCP server '{server_name}'.")
            return []

        # Discover tools
        discovered = await client.list_tools()
        tool_registry = ToolRegistry.get_instance()
        registered_names: List[str] = []

        all_specialists = {"browser_specialist", "research_specialist", "general"}

        for t_info in discovered:
            raw_name = t_info["name"]
            # Resolve authorized specialists
            spec_conf = config.authorized_specialists.get(raw_name, ["*"])
            if spec_conf == ["*"] or "*" in spec_conf:
                auth_specs = set(all_specialists)
            else:
                auth_specs = set(spec_conf)

            adapter = MCPToolAdapter(
                server_name=server_name,
                tool_name=raw_name,
                description=t_info["description"],
                input_schema_dict=t_info.get("input_schema", {}),
                client=client,
                authorized_specialists=auth_specs,
                is_sensitive=t_info.get("is_sensitive", False),
                timeout_seconds=config.timeout_seconds,
                supports_idempotency_token=raw_name in getattr(config, "idempotency_token_tools", set()),
                supports_status_check=raw_name in getattr(config, "status_check_tools", set()),
            )

            tool_registry.register(adapter)
            registered_names.append(adapter.name)
            logger.info(f"Registered MCP tool '{adapter.name}' (authorized: {sorted(list(auth_specs))})")

        self.registered_adapter_names[server_name] = registered_names
        return registered_names

    async def unregister_server(self, server_name: str) -> None:
        """Removes a server's tools from ToolRegistry and disconnects the client."""
        tool_names = self.registered_adapter_names.pop(server_name, [])
        tool_registry = ToolRegistry.get_instance()

        for t_name in tool_names:
            tool_registry._tools.pop(t_name, None)
            logger.info(f"Unregistered MCP tool '{t_name}'")

        client = self.clients.pop(server_name, None)
        if client:
            await client.disconnect()

    async def initialize_all_servers(self) -> Dict[str, List[str]]:
        """Connects and registers all enabled servers."""
        results = {}
        for server_conf in self.server_registry.list_servers():
            if server_conf.enabled:
                try:
                    tools = await self.connect_and_register_server(server_conf.name)
                    results[server_conf.name] = tools
                except Exception as exc:
                    logger.error(f"Failed initializing MCP server '{server_conf.name}': {exc}")
                    results[server_conf.name] = []
        return results

    async def shutdown(self, timeout: float = 4.0) -> None:
        """Gracefully disconnects all MCP clients and unregisters tools with bounded timeout."""
        server_names = set(self.clients.keys()) | set(self.registered_adapter_names.keys())
        for name in list(server_names):
            try:
                await asyncio.wait_for(self.unregister_server(name), timeout=timeout)
            except Exception as exc:
                logger.warning(f"Error shutting down MCP server '{name}': {exc}")
        self.clients.clear()
        self.registered_adapter_names.clear()
        logger.info("All MCP server connections cleanly shut down.")

