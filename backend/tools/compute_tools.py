"""
Compute tools for local calculations and math operations.
"""
import re
import json
from typing import Any, Dict, Optional, Set

from backend.models.router import get_routed_model_provider
from backend.tools.registry import BaseTool
from backend.tools.schemas import BaseToolInput, BaseToolOutput


class CalculateInput(BaseToolInput):
    expression: str
    context: Optional[str] = None


class CalculateOutput(BaseToolOutput):
    result: Optional[str] = None
    explanation: Optional[str] = None


class CalculateTool(BaseTool):
    name = "calculate"
    description = "Performs mathematical calculations and computes answers using local LLM reasoning."
    input_schema = CalculateInput
    output_schema = CalculateOutput
    authorized_specialists: Set[str] = {"cortex", "striker", "browser_specialist", "research_specialist"}
    timeout_seconds: float = 30.0
    rate_limit_per_minute: int = 60

    async def execute(self, params: CalculateInput, context: Optional[Dict[str, Any]] = None) -> CalculateOutput:
        expression = params.expression
        context_str = params.context or ""

        # Try to evaluate simple arithmetic expressions directly
        try:
            # Clean the expression - extract math from natural language
            math_expr = self._extract_math_expression(expression)
            if math_expr:
                # Safe evaluation for basic arithmetic
                result = eval(math_expr, {"__builtins__": {}}, {})
                result_str = str(result)
                return CalculateOutput(
                    success=True,
                    result=result_str,
                    explanation=f"Calculated: {math_expr} = {result}",
                    data={"result": result_str, "expression": math_expr, "explanation": f"Calculated: {math_expr} = {result}"}
                )
        except Exception:
            pass

        # For complex expressions, use LLM
        try:
            provider = get_routed_model_provider()
            prompt = f"Calculate the result of: {expression}"
            if context_str:
                prompt += f"\nContext: {context_str}"
            prompt += "\nReturn only the numeric result and brief explanation."

            response = await provider.chat(
                messages=[
                    {"role": "system", "content": "You are a calculator. Compute the answer and return only the result with brief explanation."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.0,
                max_tokens=200
            )

            result_text = response.get("content", "").strip()
            return CalculateOutput(
                success=True,
                result=result_text,
                explanation=result_text,
                data={"result": result_text, "expression": expression, "explanation": result_text}
            )
        except Exception as exc:
            return CalculateOutput(
                success=False,
                error=f"Calculation failed: {exc}",
                data={}
            )

    def _extract_math_expression(self, text: str) -> Optional[str]:
        """Extract a mathematical expression from natural language text."""
        # Remove common words and keep only math symbols and numbers
        text = text.lower()

        # Handle percentage expressions FIRST: "X percent of Y" -> "X * Y / 100"
        # Match patterns like "15 percent of 1500", "20% of 500", etc.
        percent_of_pattern = r'(\d+(?:\.\d+)?)\s*(?:percent|%)\s+of\s+(\d+(?:\.\d+)?)'
        def percent_replacer(match):
            num1 = match.group(1)
            num2 = match.group(2)
            return f"({num1} * {num2} / 100)"

        text = re.sub(percent_of_pattern, percent_replacer, text)

        # Replace words with operators
        replacements = {
            "plus": "+",
            "minus": "-",
            "times": "*",
            "multiplied by": "*",
            "multiply": "*",
            "divided by": "/",
            "divide": "/",
            "percent": "%",
            "percentage": "%",
            "of": "*",
            "what is": "",
            "calculate": "",
            "compute": "",
            "equals": "=",
            "equal to": "=",
        }

        for word, op in replacements.items():
            text = text.replace(word, op)

        # Extract numbers and operators
        # Match patterns like "15 * 1500 / 100" or "0.15 * 1500"
        math_pattern = r'[\d\.\+\-\*\/\%\(\)\s]+'
        matches = re.findall(math_pattern, text)

        for match in matches:
            expr = match.strip()
            # Check if it contains at least one operator and numbers
            if any(op in expr for op in ['+', '-', '*', '/', '%']) and any(c.isdigit() for c in expr):
                # Clean up
                expr = re.sub(r'\s+', '', expr)
                # Fix trailing operators
                expr = expr.rstrip('+-*/%')
                if expr:
                    return expr

        return None