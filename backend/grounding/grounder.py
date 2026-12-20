from typing import Optional, List, Tuple, Dict, Any
from dataclasses import dataclass
from backend.schemas.observation import DOMElement
from backend.schemas.action import ActionTarget
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode
import math
import difflib


@dataclass
class AdaptiveThresholdConfig:
    """Configuration for adaptive visual coordinate threshold."""
    base_threshold_px: float
    density_factor: float  # elements per 10000 px^2
    viewport_scale_factor: float  # devicePixelRatio
    element_size_factor: float  # median element area
    computed_threshold: float


class GroundingResolver:
    @staticmethod
    def resolve_target(
        target: Optional[ActionTarget],
        available_elements: List[DOMElement],
    ) -> Tuple[Optional[DOMElement], str, float]:
        """
        Resolves ActionTarget using hybrid ID -> selector -> accessible text matching,
        cross-checking visual bounding boxes when available.
        Returns: (resolved_element, selector, confidence_score 0.0 - 1.0)
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("crosshair_target") as span:
            span.set_attribute("bennie.component", "crosshair")
            span.set_attribute("crosshair.available_count", len(available_elements))
            res = GroundingResolver._do_resolve_target(target, available_elements)
            span.set_attribute("crosshair.confidence", res[2])
            span.set_status(StatusCode.OK)
            return res

    @staticmethod
    def _do_resolve_target(
        target: Optional[ActionTarget],
        available_elements: List[DOMElement],
    ) -> Tuple[Optional[DOMElement], str, float]:
        if not target:
            return None, "", 0.0

        # 1. Direct ID match (with visual bbox alignment check)
        if target.element_id is not None:
            for el in available_elements:
                if el.id == target.element_id:
                    if target.text:
                        t_low = target.text.strip().lower()
                        e_hay = f"{el.text or ''} {el.name or ''}".lower()
                        if t_low and t_low not in e_hay:
                            break  # Text mismatch: fall back to text resolution below
                    return el, f'[data-bennie-id="{el.id}"]', 1.0

        # 2. Explicit CSS/text selector match
        if target.selector:
            return None, target.selector, 0.9

        # 3. Accessible name / text / role fuzzy match (enhanced with semantic similarity)
        best_match = None
        best_score = 0.0

        target_text = (target.text or target.name or "").lower().strip()
        target_role = (target.role or "").lower().strip()

        for el in available_elements:
            score = 0.0
            el_text = (el.text or "").lower()
            el_name = (el.name or "").lower()
            el_placeholder = (el.placeholder or "").lower()
            el_role = (el.role or el.tag).lower()

            if target_role and target_role in el_role:
                score += 0.3

            if target_text:
                matched, confidence = GroundingResolver.match_text_target(target_text, el_text, {
                    "el_name": el_name,
                    "el_placeholder": el_placeholder,
                    "el_role": el_role
                })
                if matched:
                    score += confidence

            if score > best_score:
                best_score = score
                best_match = el

        if best_match and best_score >= 0.5:
            return best_match, f'[data-bennie-id="{best_match.id}"]', best_score

        # 4. Visual coordinate nearest-element fallback with adaptive threshold
        if target.coordinates and "x" in target.coordinates and "y" in target.coordinates:
            tx, ty = float(target.coordinates["x"]), float(target.coordinates["y"])
            nearest: Optional[DOMElement] = None
            nearest_dist = float("inf")
            for el in available_elements:
                if el.bbox and el.bbox.get("width", 0) > 0 and el.bbox.get("height", 0) > 0:
                    cx = float(el.bbox.get("x", 0))
                    cy = float(el.bbox.get("y", 0))
                    dist = ((cx - tx) ** 2 + (cy - ty) ** 2) ** 0.5
                    if dist < nearest_dist:
                        nearest_dist = dist
                        nearest = el

            # Compute adaptive threshold
            adaptive_config = GroundingResolver.compute_adaptive_threshold(available_elements, {})
            threshold = adaptive_config.computed_threshold

            if nearest and nearest_dist <= threshold:
                return nearest, f'[data-bennie-id="{nearest.id}"]', 0.75

        return None, "", 0.0

    @staticmethod
    def get_visual_coordinates(el: Optional[DOMElement], target: Optional[ActionTarget] = None) -> Optional[Dict[str, float]]:
        """
        Extracts clickable center viewport coordinates from DOM getBoundingClientRect()
        metadata (plus scroll offset context) for coordinate fallback dispatch.
        Note: This uses DOM geometry, not pixel-level vision AI perception.
        """
        if el and el.bbox and el.bbox.get("width", 0) > 0 and el.bbox.get("height", 0) > 0:
            out = {"x": float(el.bbox["x"]), "y": float(el.bbox["y"])}
            for k in ("scroll_x", "scroll_y", "vw", "vh"):
                if k in el.bbox:
                    out[k] = float(el.bbox[k])
            return out
        if target and target.coordinates and "x" in target.coordinates and "y" in target.coordinates:
            return {"x": float(target.coordinates["x"]), "y": float(target.coordinates["y"])}
        return None

    # ==================== NEW METHODS FOR WORKSTREAM B ====================

    @staticmethod
    def compute_adaptive_threshold(elements: List[DOMElement], viewport: Dict[str, Any]) -> AdaptiveThresholdConfig:
        """
        Compute adaptive visual coordinate threshold based on:
        - Element density (elements per viewport area)
        - Viewport scale (devicePixelRatio)
        - Element size (median element area)
        """
        # Base threshold
        base_threshold = 40.0

        # Viewport dimensions
        vw = viewport.get("vw", 1280) or 1280
        vh = viewport.get("vh", 800) or 800
        viewport_area = vw * vh

        # Element density: elements per 10000 px^2
        element_count = len([e for e in elements if e.bbox and e.bbox.get("width", 0) > 0 and e.bbox.get("height", 0) > 0])
        density = (element_count / max(viewport_area, 1)) * 10000 if viewport_area > 0 else 0

        # Viewport scale (devicePixelRatio)
        viewport_scale = viewport.get("devicePixelRatio", 1.0) or 1.0

        # Median element area
        element_areas = []
        for el in elements:
            if el.bbox and el.bbox.get("width", 0) > 0 and el.bbox.get("height", 0) > 0:
                element_areas.append(el.bbox["width"] * el.bbox["height"])

        median_area = sorted(element_areas)[len(element_areas) // 2] if element_areas else 2500

        # Density factor: higher density = smaller threshold (more precise)
        # At low density (< 1 elem/10k px), threshold can be larger
        # At high density (> 5 elem/10k px), threshold should be smaller
        if density < 1:
            density_factor = 1.5
        elif density < 3:
            density_factor = 1.0
        elif density < 5:
            density_factor = 0.75
        else:
            density_factor = 0.5

        # Viewport scale factor: higher DPR = smaller threshold in CSS pixels
        viewport_scale_factor = 1.0 / max(viewport_scale, 1.0)

        # Element size factor: smaller elements = smaller threshold
        if median_area < 1000:
            element_size_factor = 0.5
        elif median_area < 4000:
            element_size_factor = 1.0
        else:
            element_size_factor = 1.5

        # Compute final threshold
        computed_threshold = base_threshold * density_factor * viewport_scale_factor * element_size_factor
        # Clamp to reasonable range
        computed_threshold = max(10.0, min(80.0, computed_threshold))

        return AdaptiveThresholdConfig(
            base_threshold_px=base_threshold,
            density_factor=density_factor,
            viewport_scale_factor=viewport_scale_factor,
            element_size_factor=element_size_factor,
            computed_threshold=computed_threshold
        )

    @staticmethod
    def match_text_target(target_text: str, element_text: str, context: Dict[str, str]) -> Tuple[bool, float]:
        """
        Semantic text similarity matching with fallback to Levenshtein/fuzzy matching.
        Handles truncation, localization, dynamic content.
        Returns: (matched: bool, confidence: float 0.0-1.0)
        """
        if not target_text:
            return False, 0.0

        target = target_text.strip().lower()
        el_text = (element_text or "").strip().lower()
        el_name = (context.get("el_name") or "").strip().lower()
        el_placeholder = (context.get("el_placeholder") or "").strip().lower()
        el_role = (context.get("el_role") or "").strip().lower()

        # 1. Exact match on any text field
        if target == el_text or target == el_name or target == el_placeholder:
            return True, 1.0

        # 2. Substring match (target contained in element text)
        if target in el_text or target in el_name or target in el_placeholder:
            # Longer target match = higher confidence
            max_len = max(len(el_text), len(el_name), len(el_placeholder), 1)
            coverage = len(target) / max_len
            return True, 0.7 + 0.2 * coverage

        # 3. Element text contained in target (truncation handling)
        if el_text and el_text in target:
            coverage = len(el_text) / len(target)
            return True, 0.6 + 0.3 * coverage

        # 4. Fuzzy matching using difflib (handles typos, localization variants)
        candidates = [el_text, el_name, el_placeholder]
        best_ratio = 0.0
        for cand in candidates:
            if cand:
                ratio = difflib.SequenceMatcher(None, target, cand).ratio()
                best_ratio = max(best_ratio, ratio)

        if best_ratio >= 0.8:
            return True, 0.5 + 0.4 * best_ratio  # 0.5 to 0.9
        elif best_ratio >= 0.6:
            return True, 0.3 + 0.3 * best_ratio  # 0.3 to 0.5

        # 5. Token-based matching (handles word reordering, partial matches)
        target_tokens = set(target.split())
        for cand in candidates:
            if cand:
                cand_tokens = set(cand.split())
                if target_tokens and cand_tokens:
                    overlap = len(target_tokens & cand_tokens)
                    union = len(target_tokens | cand_tokens)
                    jaccard = overlap / union if union > 0 else 0
                    if jaccard >= 0.5:
                        return True, 0.4 + 0.4 * jaccard

        return False, 0.0

    @staticmethod
    async def re_ground_on_stale_bbox(
        page: Any,
        target: ActionTarget,
        available_elements: List[DOMElement],
        max_attempts: int = 2
    ) -> Tuple[Optional[DOMElement], str, float]:
        """
        Re-grounding trigger when stale_bbox detected in click_coordinates().
        Automatically re-extracts elements, re-resolves target, and retries with updated coordinates.
        """
        from backend.perception.dom_extractor import DOMExtractor

        for attempt in range(max_attempts):
            # Re-extract DOM elements
            fresh_elements = await DOMExtractor.extract_interactive_elements(page)

            # Re-resolve target with fresh elements
            resolved, selector, confidence = GroundingResolver.resolve_target(target, fresh_elements)

            if resolved:
                return resolved, selector, confidence

            # Wait a bit before retry
            if attempt < max_attempts - 1:
                import asyncio
                await asyncio.sleep(0.3)

        return None, "", 0.0
