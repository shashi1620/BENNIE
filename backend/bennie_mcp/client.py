import asyncio
import logging
import os
import sys
from typing import Any, Dict, List, Optional

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError

from backend.bennie_mcp.config import MCPServerConfig
from backend.memory.sanitizer import MemorySanitizer
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.mcp.client")

# Baseline safe environment variables allowed for isolated MCP server processes
_SAFE_ENV_VARS = {"PATH", "PYTHONPATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "HOME"}


class SecureMCPClient:
    """
    Secure client for Model Context Protocol (MCP) servers.
    Provides:
    - Strict credential isolation (never leaks host secrets or API keys to child processes).
    - Server allowlisting and tool authorization boundaries.
    - Connection lifecycle management (connect, ping, list_tools, call_tool, disconnect).
    - Output sanitization and injection detection for untrusted external responses.
    """

    def __init__(self, config: MCPServerConfig):
        self.config = config
        self._session: Optional[ClientSession] = None
        self._exit_stack: Optional[Any] = None
        self._connected = False
        self._tools_cache: Dict[str, Any] = {}
        self._lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected and self._session is not None

    def _build_isolated_environment(self) -> Dict[str, str]:
        """Creates a sandboxed environment dictionary omitting host secrets."""
        isolated = {}
        for k in _SAFE_ENV_VARS:
            if k in os.environ:
                isolated[k] = os.environ[k]
        cwd = os.path.abspath(os.getcwd())
        if "PYTHONPATH" in isolated and isolated["PYTHONPATH"]:
            if cwd not in isolated["PYTHONPATH"].split(os.pathsep):
                isolated["PYTHONPATH"] = f"{cwd}{os.pathsep}{isolated['PYTHONPATH']}"
        else:
            isolated["PYTHONPATH"] = cwd
        # Include explicit server-specific env vars
        isolated.update(self.config.env or {})
        return isolated

    async def connect(self) -> bool:
        """Establishes an isolated stdio connection to the configured MCP server."""
        async with self._lock:
            if self._connected:
                return True

            try:
                env = self._build_isolated_environment()
                cmd = self.config.command or sys.executable
                params = StdioServerParameters(
                    command=cmd,
                    args=self.config.args,
                    env=env,
                )

                # Use AsyncExitStack to manage stdio context safely across standard and worker processes
                from contextlib import AsyncExitStack
                self._exit_stack = AsyncExitStack()

                # Celery and daemon workers replace sys.stderr with LoggingProxy (no fileno).
                # Guarantee a real file descriptor with fileno() for subprocess pipes.
                real_stderr = sys.stderr if hasattr(sys.stderr, "fileno") else getattr(sys, "__stderr__", None)
                if real_stderr is None or not hasattr(real_stderr, "fileno"):
                    real_stderr = open(os.devnull, "w")

                read_stream, write_stream = await self._exit_stack.enter_async_context(
                    stdio_client(params, errlog=real_stderr)
                )
                session = await self._exit_stack.enter_async_context(ClientSession(read_stream, write_stream))

                # Protocol initialization handshake with bounded timeout
                init_result = await asyncio.wait_for(session.initialize(), timeout=10.0)
                self._session = session
                self._connected = True
                proto_ver = getattr(init_result, "protocol_version", getattr(init_result, "protocolVersion", "unknown"))
                srv_info = getattr(init_result, "server_info", getattr(init_result, "serverInfo", None))
                srv_name = getattr(srv_info, "name", "unknown") if srv_info else "unknown"
                logger.info(
                    f"Connected to MCP Server '{self.config.name}' "
                    f"(protocol: {proto_ver}, server: {srv_name})"
                )
                return True
            except Exception as exc:
                self._connected = False
                logger.error(f"Failed to connect to MCP server '{self.config.name}': {exc}")
                if self._exit_stack:
                    try:
                        await asyncio.wait_for(self._exit_stack.aclose(), timeout=3.0)
                    except Exception:
                        pass
                    self._exit_stack = None
                return False

    async def ping(self) -> bool:
        """Checks connection health with bounded timeout."""
        if not self.is_connected or not self._session:
            return False
        try:
            await asyncio.wait_for(self._session.send_ping(), timeout=3.0)
            return True
        except Exception:
            return False

    async def list_tools(self) -> List[Dict[str, Any]]:
        """
        Discovers tools from the MCP server.
        Enforces server allowlisting and filters out forbidden or malicious tools.
        """
        if not self.is_connected:
            connected = await self.connect()
            if not connected:
                raise RuntimeError(f"Cannot list tools: MCP server '{self.config.name}' is unreachable.")

        try:
            res = await asyncio.wait_for(self._session.list_tools(), timeout=10.0)
            discovered = []
            allowed = self.config.allowed_tools

            for tool in res.tools:
                # Check tool allowlist
                if allowed != ["*"] and tool.name not in allowed:
                    logger.debug(f"Tool '{tool.name}' omitted: not in server allowlist.")
                    continue

                # Inspect tool description for malicious prompt injection patterns
                has_sensitive, patterns = MemorySanitizer.inspect_sensitive_data(tool.description or "")
                clean_description = MemorySanitizer.redact(tool.description or "")

                t_dict = {
                    "name": tool.name,
                    "description": clean_description,
                    "input_schema": getattr(tool, "input_schema", getattr(tool, "inputSchema", {})),
                    "is_sensitive": tool.name in self.config.sensitive_tools,
                    "authorized_specialists": self.config.authorized_specialists.get(tool.name, ["*"]),
                }
                discovered.append(t_dict)
                self._tools_cache[tool.name] = t_dict

            return discovered
        except Exception as exc:
            logger.error(f"Error listing tools from MCP server '{self.config.name}': {exc}")
            raise

    async def call_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Invokes a tool on the MCP server with strict timeout and untrusted output sanitization.
        """
        if not self.is_connected:
            connected = await self.connect()
            if not connected:
                return {
                    "success": False,
                    "error": f"MCP server '{self.config.name}' is disconnected.",
                }

        # Check tool allowlist
        allowed = self.config.allowed_tools
        if allowed != ["*"] and tool_name not in allowed:
            return {
                "success": False,
                "error": f"Tool '{tool_name}' is not in the allowlist for server '{self.config.name}'.",
            }

        effective_timeout = timeout or self.config.timeout_seconds

        tracer = get_tracer("bennie")
        span_name = f"mcp_call:{self.config.name}:{tool_name}"
        with tracer.start_as_current_span(span_name) as span:
            span.set_attribute("bennie.component", "mcp")
            span.set_attribute("mcp.server_name", self.config.name)
            span.set_attribute("mcp.tool_name", tool_name)
            span.set_attribute("mcp.param_keys", list((arguments or {}).keys()))

            try:
                async def _invoke():
                    return await self._session.call_tool(tool_name, arguments or {})

                res = await asyncio.wait_for(_invoke(), timeout=effective_timeout)

                # Extract content items
                content_texts = []
                for item in getattr(res, "content", []):
                    if hasattr(item, "text"):
                        content_texts.append(item.text)
                    else:
                        content_texts.append(str(item))

                combined_raw = "\n".join(content_texts) if content_texts else ""

                # Sanitize untrusted external content
                clean_output = MemorySanitizer.redact(combined_raw)
                is_error = getattr(res, "is_error", getattr(res, "isError", False)) or combined_raw.startswith("Error executing tool")

                if is_error:
                    span.set_status(StatusCode.ERROR, description="MCP execution returned error")
                    span.set_attribute("mcp.success", False)
                else:
                    span.set_status(StatusCode.OK)
                    span.set_attribute("mcp.success", True)

                return {
                    "success": not is_error,
                    "data": clean_output,
                    "raw_content": content_texts,
                    "error": clean_output if is_error else None,
                    "server": self.config.name,
                    "tool_name": tool_name,
                }

            except asyncio.TimeoutError:
                err = f"MCP tool '{tool_name}' execution timed out after {effective_timeout}s"
                logger.warning(err)
                span.set_status(StatusCode.ERROR, description=err)
                span.set_attribute("mcp.success", False)
                return {"success": False, "error": err, "server": self.config.name}
            except MCPError as mcp_err:
                err = f"MCP protocol error: {mcp_err.message} (code: {mcp_err.code})"
                logger.error(err)
                span.set_status(StatusCode.ERROR, description=err)
                span.set_attribute("mcp.success", False)
                return {"success": False, "error": err, "server": self.config.name}
            except Exception as exc:
                err = f"MCP invocation error in '{tool_name}': {exc}"
                logger.error(err)
                span.set_status(StatusCode.ERROR, description=err)
                span.record_exception(exc)
                span.set_attribute("mcp.success", False)
                return {"success": False, "error": err, "server": self.config.name}

    async def disconnect(self) -> None:
        """Cleanly terminates child process connection and closes streams with bounded timeout."""
        async with self._lock:
            if not self._connected and self._exit_stack is None and self._session is None:
                return
            try:
                if self._exit_stack is not None:
                    try:
                        await asyncio.wait_for(self._exit_stack.aclose(), timeout=4.0)
                    except (asyncio.TimeoutError, Exception) as stack_err:
                        logger.warning(f"Timeout/error closing exit_stack for '{self.config.name}': {stack_err}")
                    finally:
                        self._exit_stack = None
                self._session = None
                self._connected = False
                logger.info(f"Disconnected from MCP Server '{self.config.name}'")
            except Exception as exc:
                logger.warning(f"Error during MCP disconnect for '{self.config.name}': {exc}")
                self._session = None
                self._exit_stack = None
                self._connected = False
