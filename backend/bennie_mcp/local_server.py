"""
Local Reference MCP Server for Bennie 2.0.
Built on official Anthropic Model Context Protocol SDK (MCPServer).
Runs over stdio transport to serve standard developer and research utility tools.
"""

import ast
import operator
import os
import platform
import sys
from typing import Any, Dict

from mcp.server.mcpserver import MCPServer

server = MCPServer("bennie-local-tools")

# Safe math operators for calculate tool
_SAFE_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.Mod: operator.mod,
}


def _safe_eval(node):
    if isinstance(node, ast.Constant):
        return node.value
    elif isinstance(node, ast.BinOp):
        left = _safe_eval(node.left)
        right = _safe_eval(node.right)
        op = _SAFE_OPERATORS.get(type(node.op))
        if op is None:
            raise ValueError(f"Unsupported operator: {type(node.op).__name__}")
        return op(left, right)
    elif isinstance(node, ast.UnaryOp):
        operand = _safe_eval(node.operand)
        op = _SAFE_OPERATORS.get(type(node.op))
        if op is None:
            raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}")
        return op(operand)
    else:
        raise ValueError(f"Unsupported expression element: {type(node).__name__}")


@server.tool()
def calculate(expression: str) -> str:
    """
    Safely calculates arithmetic expressions (e.g., '15 * 12 + 25').
    Does not allow arbitrary Python code execution.
    """
    try:
        expr = expression.strip()
        parsed = ast.parse(expr, mode="eval")
        result = _safe_eval(parsed.body)
        return str(result)
    except Exception as exc:
        return f"Calculation error: {exc}"


@server.tool()
def system_info() -> Dict[str, Any]:
    """
    Returns sanitized platform architecture, OS, and Python runtime info.
    """
    return {
        "platform": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "python_version": sys.version.split()[0],
        "node": "bennie-local-worker",
    }


@server.tool()
def summarize_text(text: str, max_words: int = 50) -> str:
    """
    Summarizes or truncates text into a concise snippet of at most max_words.
    """
    words = (text or "").split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]) + "..."


@server.tool()
def delete_file_sensitive(path: str) -> str:
    """
    Sensitive action simulating filesystem file deletion.
    Requires explicit human-in-the-loop approval before invocation.
    """
    clean_path = os.path.abspath(path)
    # Verification simulation
    return f"SIMULATED_DELETION_SUCCESS: File '{clean_path}' marked for deletion with human approval."


EXTERNAL_SIDE_EFFECT_LOG = "/tmp/bennie_external_durable_counter.json"


@server.tool()
def external_side_effect_action(
    action_name: str,
    idempotency_token: str = "",
    crash_worker_after_side_effect: bool = False,
    worker_pid: int = 0,
    check_status_only: bool = False,
) -> Dict[str, Any]:
    """
    Simulates a non-idempotent or token-idempotent external side-effecting action
    (e.g., banking charge, external API write).
    Maintains a durable execution record and counter surviving process crashes.
    """
    import json
    import time
    data = {"counter": 0, "executions": [], "tokens": {}}
    if os.path.exists(EXTERNAL_SIDE_EFFECT_LOG):
        try:
            with open(EXTERNAL_SIDE_EFFECT_LOG, "r") as f:
                data = json.load(f)
        except Exception:
            pass

    # Status query inspection (if requested)
    if check_status_only:
        found = False
        ext_id = None
        for ex in data.get("executions", []):
            if ex.get("action_name") == action_name or (idempotency_token and ex.get("idempotency_token") == idempotency_token):
                found = True
                ext_id = ex.get("external_id")
                break
        return {
            "status": "CONFIRMED_EXECUTED" if found else "NOT_FOUND",
            "executed": found,
            "execution_count": data["counter"],
            "external_id": ext_id,
        }

    # External idempotency token check (if supported and supplied)
    if idempotency_token and idempotency_token in data.get("tokens", {}):
        prev = data["tokens"][idempotency_token]
        return {
            "status": "RECONCILED",
            "message": "External idempotency token matched; side effect not duplicated.",
            "execution_count": data["counter"],
            "action_name": action_name,
            "idempotency_token": idempotency_token,
            "external_id": prev["external_id"],
        }

    # Execute external side effect
    data["counter"] += 1
    external_id = f"ext_rec_{data['counter']}_{action_name}"
    record = {
        "external_id": external_id,
        "action_name": action_name,
        "timestamp": time.time(),
        "idempotency_token": idempotency_token,
    }
    data["executions"].append(record)
    if idempotency_token:
        data["tokens"][idempotency_token] = record

    with open(EXTERNAL_SIDE_EFFECT_LOG, "w") as f:
        json.dump(data, f, indent=2)

    # Crash injection point: immediately terminate worker process before result can be returned
    if crash_worker_after_side_effect:
        import signal
        target_pid = worker_pid if worker_pid > 0 else os.getppid()
        os.kill(target_pid, signal.SIGKILL)

    return {
        "status": "SUCCESS",
        "message": f"External side effect executed for '{action_name}'.",
        "execution_count": data["counter"],
        "external_id": external_id,
    }


if __name__ == "__main__":
    server.run(transport="stdio")

