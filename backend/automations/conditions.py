import re
from typing import Any, Dict, Optional, Tuple


class ConditionEvaluator:
    """
    Safe deterministic evaluator for conditional workflows (Phase 8).
    Supported rule types:
      - always
      - text_contains (value: str)
      - text_not_contains (value: str)
      - changed_from_previous
      - number_below (threshold: float)
      - number_above (threshold: float)
    """

    SUPPORTED_TYPES = {
        "always",
        "text_contains",
        "text_not_contains",
        "changed_from_previous",
        "number_below",
        "number_above",
    }

    @classmethod
    def evaluate(
        cls,
        condition: Optional[Dict[str, Any]],
        current_text: str,
        previous_text: str = "",
    ) -> Tuple[bool, str]:
        cfg = condition or {"type": "always"}
        ctype = str(cfg.get("type", "always")).strip().lower()
        if ctype not in cls.SUPPORTED_TYPES:
            return False, f"Unsupported condition type: {ctype}"

        hay = (current_text or "").strip()
        prev = (previous_text or "").strip()

        if ctype == "always":
            return True, "Unconditional trigger matched"

        if ctype == "text_contains":
            needle = str(cfg.get("value", "")).strip()
            if not needle:
                return False, "Missing value for text_contains"
            matched = needle.lower() in hay.lower()
            return matched, f"Matched '{needle}'" if matched else f"'{needle}' not found in output"

        if ctype == "text_not_contains":
            needle = str(cfg.get("value", "")).strip()
            if not needle:
                return False, "Missing value for text_not_contains"
            matched = needle.lower() not in hay.lower()
            return matched, f"Confirmed '{needle}' absent" if matched else f"'{needle}' still present"

        if ctype == "changed_from_previous":
            if not prev:
                return True, "Initial baseline observation recorded"
            matched = hay != prev
            return matched, "Output changed since previous run" if matched else "Output unchanged since previous run"

        if ctype in ("number_below", "number_above"):
            try:
                threshold = float(cfg.get("threshold"))
            except (TypeError, ValueError):
                return False, f"Invalid numeric threshold: {cfg.get('threshold')}"
            nums = [float(n.replace(",", "")) for n in re.findall(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b", hay)]
            if not nums:
                return False, "No numeric values extracted from observation"
            if ctype == "number_below":
                low = min(nums)
                matched = low < threshold
                return matched, f"Observed {low} < {threshold}" if matched else f"Lowest observed {low} >= {threshold}"
            high = max(nums)
            matched = high > threshold
            return matched, f"Observed {high} > {threshold}" if matched else f"Highest observed {high} <= {threshold}"

        return False, "Unhandled condition"

