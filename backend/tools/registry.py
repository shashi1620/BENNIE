import asyncio
import json
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set, Type

from pydantic import ValidationError

from opentelemetry.trace import StatusCode
from backend.safety.security import SecurityGuard
from backend.telemetry.tracer import get_tracer
from backend.tools.schemas import (
    BaseToolInput,
    BaseToolOutput,
    ToolExecutionLog,
    ToolMetadata,
    _utc_now_iso,
)


class BaseTool(ABC):
    """Abstract base class for all tools in the centralized registry."""
    name: str
    description: str
    input_schema: Type[BaseToolInput]
    output_schema: Type[BaseToolOutput]
    authorized_specialists: Set[str] = set()
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60
    supports_idempotency_token: bool = False
    supports_status_check: bool = False

    @abstractmethod
    async def execute(self, params: Any, context: Optional[Dict[str, Any]] = None) -> BaseToolOutput:
        """Executes tool logic with typed parameters."""
        raise NotImplementedError


class ToolRegistry:
    """
    Centralized tool registry managing tool schemas, authorized specialist bindings,
    rate limits, timeouts, execution latency, and structured audit logs.
    """
    _instance: Optional["ToolRegistry"] = None

    def __init__(self):
        self._tools: Dict[str, BaseTool] = {}
        self._execution_logs: List[ToolExecutionLog] = []
        self._call_timestamps: Dict[str, List[float]] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def get_instance(cls) -> "ToolRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> "ToolRegistry":
        cls._instance = cls()
        return cls._instance

    def register(self, tool: BaseTool) -> None:
        """Registers a tool in the centralized registry."""
        if not tool.name or not isinstance(tool.name, str):
            raise ValueError("Tool must have a valid non-empty string name")
        self._tools[tool.name] = tool

    def get_tool(self, name: str) -> Optional[BaseTool]:
        return self._tools.get(name)

    def list_tools(self) -> List[ToolMetadata]:
        return [
            ToolMetadata(
                name=t.name,
                description=t.description,
                input_schema=t.input_schema.__name__,
                output_schema=t.output_schema.__name__,
                authorized_specialists=sorted(list(t.authorized_specialists)),
                timeout_seconds=t.timeout_seconds,
                rate_limit_per_minute=t.rate_limit_per_minute,
                supports_idempotency_token=getattr(t, "supports_idempotency_token", False),
                supports_status_check=getattr(t, "supports_status_check", False),
            )
            for t in self._tools.values()
        ]

    def get_execution_logs(self, limit: int = 100) -> List[ToolExecutionLog]:
        return list(self._execution_logs[-limit:])

    def _check_rate_limit(self, tool_name: str, limit_per_min: int) -> bool:
        now = time.time()
        calls = self._call_timestamps.setdefault(tool_name, [])
        # Prune calls older than 60 seconds
        calls[:] = [t for t in calls if now - t < 60.0]
        if len(calls) >= limit_per_min:
            return False
        calls.append(now)
        return True

    async def execute(
        self,
        tool_name: str,
        specialist: str,
        parameters: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> BaseToolOutput:
        """
        Executes a registered tool through strict security, authorization, schema validation,
        timeout boundaries, and execution logging.
        """
        exec_id = f"tool_exec_{uuid.uuid4().hex[:8]}"
        started_at = _utc_now_iso()
        t0 = time.perf_counter()

        tool = self._tools.get(tool_name)
        if tool is None:
            err = f"Tool '{tool_name}' is not registered in the tool registry"
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
            return BaseToolOutput(success=False, error=err)

        # 1. Authorization Check
        if specialist not in tool.authorized_specialists:
            err = (
                f"Unauthorized tool invocation: specialist '{specialist}' is not permitted "
                f"to execute tool '{tool_name}'. Authorized specialists: {sorted(list(tool.authorized_specialists))}"
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
            return BaseToolOutput(success=False, error=err)

        # 2. Central Aegis Security & Negative Constraint Enforcement
        context = context or {}
        neg_constraints = context.get("negative_constraints") or (parameters or {}).get("negative_constraints") or []
        is_safe, violation_reason = SecurityGuard.check_action_against_constraints(
            action_type=tool_name,
            action_params=parameters or {},
            negative_constraints=neg_constraints,
        )
        if not is_safe:
            err = f"Aegis central boundary blocked tool '{tool_name}': {violation_reason}"
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
            return BaseToolOutput(success=False, error=err)

        # 3. Rate Limit Check
        async with self._lock:
            if not self._check_rate_limit(tool_name, tool.rate_limit_per_minute):
                err = f"Rate limit exceeded for tool '{tool_name}' ({tool.rate_limit_per_minute} calls/min)"
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
                return BaseToolOutput(success=False, error=err)

        # 4. Input Schema Validation
        try:
            typed_params = tool.input_schema(**(parameters or {}))
        except ValidationError as val_err:
            err = f"Invalid input parameters for tool '{tool_name}': {val_err.errors()}"
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
            return BaseToolOutput(success=False, error=err)
        except Exception as exc:
            err = f"Schema validation error for tool '{tool_name}': {exc}"
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
            return BaseToolOutput(success=False, error=err)

        # 4. Timed Execution
        tracer = get_tracer("bennie")
        span_name = f"striker_tool_execute:{tool_name}"
        with tracer.start_as_current_span(span_name) as span:
            span.set_attribute("bennie.component", "striker")
            span.set_attribute("tool.name", tool_name)
            span.set_attribute("specialist.name", specialist)
            span.set_attribute("tool.param_keys", list((parameters or {}).keys()))
            try:
                res: BaseToolOutput = await asyncio.wait_for(
                    tool.execute(typed_params, context=context),
                    timeout=tool.timeout_seconds,
                )
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self._log_execution(
                    exec_id, tool_name, specialist, parameters, res.success, dt_ms, res.error, started_at
                )
                if res.success:
                    span.set_status(StatusCode.OK)
                else:
                    span.set_status(StatusCode.ERROR, description=res.error or "Tool failure")
                    span.set_attribute("error.message", res.error or "Tool failure")
                return res
            except asyncio.TimeoutError:
                err = f"Tool '{tool_name}' timed out after {tool.timeout_seconds} seconds"
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
                span.set_status(StatusCode.ERROR, description=err)
                span.set_attribute("error.message", err)
                return BaseToolOutput(success=False, error=err)
            except Exception as exc:
                err = f"Execution error in tool '{tool_name}': {exc}"
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self._log_execution(exec_id, tool_name, specialist, parameters, False, dt_ms, err, started_at)
                span.set_status(StatusCode.ERROR, description=err)
                span.record_exception(exc)
                return BaseToolOutput(success=False, error=err)

    def _log_execution(
        self,
        exec_id: str,
        tool_name: str,
        specialist: str,
        parameters: Dict[str, Any],
        success: bool,
        latency_ms: float,
        error: Optional[str],
        started_at: str,
        task_id: Optional[str] = None,
        celery_task_id: Optional[str] = None,
        worker_id: Optional[str] = None,
        mcp_server: Optional[str] = None,
    ) -> None:
        completed_at = _utc_now_iso()
        log_entry = ToolExecutionLog(
            execution_id=exec_id,
            tool_name=tool_name,
            invoking_specialist=specialist,
            parameters=parameters,
            success=success,
            latency_ms=round(latency_ms, 2),
            error=error,
            started_at=started_at,
            completed_at=completed_at,
        )
        self._execution_logs.append(log_entry)

        # Asynchronously persist durable record in PostgreSQL and SQLite
        try:
            from backend.database.repository import TaskRepository
            params_json = json.dumps(parameters or {})
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(
                    TaskRepository.record_tool_execution(
                        execution_id=exec_id,
                        task_id=task_id,
                        tool_name=tool_name,
                        specialist=specialist,
                        parameters_json=params_json,
                        success=success,
                        latency_ms=round(latency_ms, 2),
                        error=error,
                        started_at=started_at,
                        completed_at=completed_at,
                        celery_task_id=celery_task_id,
                        worker_id=worker_id,
                        mcp_server=mcp_server,
                    )
                )
            except RuntimeError:
                pass
        except Exception:
            pass


def select_capabilities_for_contract(contract: Dict[str, Any]) -> List[str]:
    """Select minimal cost-aware capabilities for an intent contract."""
    if not isinstance(contract, dict):
        return ["local_reasoning"]
    if contract.get("needs_clarification"):
        return ["clarification"]
    if contract.get("follow_up_type"):
        return ["persistent_memory", "comparison_calculation", "local_reasoning"]
    if contract.get("is_cross_domain"):
        caps: List[str] = []
        for so in (contract.get("sub_objectives") or []):
            for c in select_capabilities_for_contract(so.get("contract") or {}):
                if c not in caps:
                    caps.append(c)
        caps.append("result_synthesis")
        return caps

    obj = str(contract.get("objective_type") or "action").lower()
    if obj == "conceptual_explanation":
        return ["local_reasoning", "result_synthesis"]
    if obj == "weather":
        return ["structured_data_open_meteo", "comparison_calculation"]
    if obj in ("shopping", "travel_search", "hotel_search"):
        return ["structured_data_serpapi", "search_discovery", "browser_dom_extraction", "aegis_human_review", "result_synthesis"]
    if obj in ("research", "comparison", "summarization", "extraction"):
        return ["search_discovery", "browser_dom_extraction", "result_synthesis"]
    return ["browser_navigation", "browser_dom_extraction", "visual_grounding", "result_synthesis"]


