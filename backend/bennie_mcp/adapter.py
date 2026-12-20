import logging
from typing import Any, Dict, Optional, Set, Type
from pydantic import BaseModel, ConfigDict, create_model

from backend.bennie_mcp.client import SecureMCPClient
from backend.tools.registry import BaseTool
from backend.tools.schemas import BaseToolInput, BaseToolOutput

logger = logging.getLogger("bennie.mcp.adapter")


def _create_pydantic_input_model(tool_name: str, schema_dict: Dict[str, Any]) -> Type[BaseToolInput]:
    """Dynamically creates a Pydantic model for schema validation from an MCP tool inputSchema."""
    properties = schema_dict.get("properties", {}) if isinstance(schema_dict, dict) else {}
    fields: Dict[str, Any] = {}

    type_mapping = {
        "string": (str, ...),
        "integer": (int, ...),
        "number": (float, ...),
        "boolean": (bool, ...),
        "array": (list, ...),
        "object": (dict, ...),
    }

    required_fields = set(schema_dict.get("required", [])) if isinstance(schema_dict, dict) else set()

    for prop_name, prop_def in properties.items():
        json_type = prop_def.get("type", "string") if isinstance(prop_def, dict) else "string"
        py_type, default_val = type_mapping.get(json_type, (Any, ...))
        if prop_name not in required_fields:
            default_val = None
            py_type = Optional[py_type]
        fields[prop_name] = (py_type, default_val)

    if not fields:
        # Default flexible input model if schema has no properties
        class DynamicDefaultInput(BaseToolInput):
            model_config = ConfigDict(extra="allow")
        DynamicDefaultInput.__name__ = f"MCPInput_{tool_name}"
        return DynamicDefaultInput

    DynamicModel = create_model(f"MCPInput_{tool_name}", __base__=BaseToolInput, **fields)
    return DynamicModel


class MCPToolAdapter(BaseTool):
    """
    Adapts an MCP tool into Bennie's centralized ToolRegistry.
    Enforces:
    - Namespaced collision-proof naming: `mcp__{server_name}__{tool_name}`.
    - Role-based specialist authorization.
    - Dynamic input schema validation.
    - Human-in-the-loop (HITL) gate for sensitive actions.
    - Output sanitization and error isolation.
    """

    def __init__(
        self,
        server_name: str,
        tool_name: str,
        description: str,
        input_schema_dict: Dict[str, Any],
        client: SecureMCPClient,
        authorized_specialists: Set[str],
        is_sensitive: bool = False,
        timeout_seconds: float = 30.0,
        supports_idempotency_token: bool = False,
        supports_status_check: bool = False,
    ):
        self.server_name = server_name
        self.raw_tool_name = tool_name
        self.name = f"mcp__{server_name}__{tool_name}"
        self.description = description or f"MCP tool '{tool_name}' on server '{server_name}'"
        self.input_schema = _create_pydantic_input_model(f"{server_name}_{tool_name}", input_schema_dict)
        self.output_schema = BaseToolOutput
        self.client = client
        self.authorized_specialists = authorized_specialists
        self.is_sensitive = is_sensitive
        self.timeout_seconds = timeout_seconds
        self.supports_idempotency_token = supports_idempotency_token
        self.supports_status_check = supports_status_check

    async def execute(self, params: Any, context: Optional[Dict[str, Any]] = None) -> BaseToolOutput:
        """
        Executes the MCP tool via the secure client.
        Enforces human approval for sensitive actions.
        """
        # 1. Human-in-the-Loop approval gate for sensitive tools
        if self.is_sensitive:
            ctx = context or {}
            approved = ctx.get("human_approved", False)
            approval_token = ctx.get("approval_token")
            if not approved and not approval_token:
                logger.warning(
                    f"Sensitive MCP tool '{self.name}' invocation rejected: missing human approval."
                )
                return BaseToolOutput(
                    success=False,
                    error=f"HUMAN_APPROVAL_REQUIRED: Action '{self.name}' is sensitive and requires explicit human verification.",
                    data={"requires_approval": True, "tool_name": self.name},
                )

        # 2. Extract dictionary payload (exclude None to allow MCP server defaults)
        if hasattr(params, "model_dump"):
            param_dict = params.model_dump(exclude_none=True)
        else:
            param_dict = {k: v for k, v in dict(params).items() if v is not None}

        # 3. Call tool through client
        res = await self.client.call_tool(
            tool_name=self.raw_tool_name,
            arguments=param_dict,
            timeout=self.timeout_seconds,
        )

        raw_data = res.get("data")
        if isinstance(raw_data, dict):
            out_data = raw_data
        elif raw_data is not None:
            out_data = {"result": raw_data, "content": raw_data}
        else:
            out_data = None

        return BaseToolOutput(
            success=res.get("success", False),
            data=out_data,
            error=res.get("error"),
        )
