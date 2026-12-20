"""
Model Context Protocol (MCP) Integration for Bennie 2.0.
Provides secure, isolated client management, dynamic ToolRegistry registration,
and specialist permission enforcement for local and remote MCP servers.
"""

from backend.bennie_mcp.config import MCPServerConfig, MCPServerRegistry
from backend.bennie_mcp.client import SecureMCPClient
from backend.bennie_mcp.manager import MCPManager

__all__ = ["MCPServerConfig", "MCPServerRegistry", "SecureMCPClient", "MCPManager"]

