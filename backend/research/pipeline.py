import hashlib
from pathlib import Path
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

from backend.core.config import settings
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.research.repository import ResearchRepository
from backend.research.search_providers import (
    SearchProviderManager,
    clean_research_query,
    extract_requested_source_count,
    is_search_engine_url,
)
from backend.safety.security import SecurityGuard
from backend.schemas.research import (
    ClaimStatus,
    ContradictionRecord,
    EvidenceSupportType,
    ResearchClaim,
    ResearchReport,
    ResearchSource,
    ResearchSourceStatus,
    SourceExcerpt,
)
from backend.deliverables.generator import get_deliverable_generator
from backend.deliverables.schemas import DeliverableSpec, OutputFormat, RenderedDeliverable

STOPWORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "its", "of", "on", "or", "that", "the", "this", "to", "was",
    "were", "will", "with", "what", "which", "who", "how", "compare", "research",
    "summarize", "find", "about", "their", "they", "also", "more", "than",
}

NEGATION_MARKERS = ("not ", "no ", "never ", "without ", "lacks ", "lack ", "unsupported", "unavailable", "false", "doesn't ", "don't ", "won't ", "cannot ")
AFFIRM_MARKERS = ("supports ", "support ", "includes ", "include ", "offers ", "offer ", "available", "has ", "true", "enabled")
REFUTATION_OR_RUMOR_MARKERS = (
    "rumor", "rumors", "rumoured", "falsely", "false claim", "myth", "disproved",
    "debunked", "contrary to", "misleading", "hoax", "no longer", "used to", "previously claimed",
)
CONTRAST_MARKERS = ("whereas ", "unlike ", "competitor ", "instead of ", "compared to ", "rather than ")
EXCLUSIVE_TERM_GROUPS: List[Set[str]] = [
    {"oled", "lcd", "ips", "qled", "tn", "amoled"},
    {"usb-c", "lightning", "micro-usb"},
    {"monthly", "annual", "yearly"},
    {"included", "optional", "separate"},
    {"free", "paid"},
    {"macos", "windows", "linux"},
    {"modular", "soldered", "non-removable", "sealed"},
]
PREDICATE_ANCHOR_VERBS = (
    " is ", " are ", " was ", " were ", " ships ", " includes ", " include ",
    " features ", " feature ", " supports ", " support ", " weighs ", " weigh ",
    " costs ", " cost ", " runs ", " run ", " reaches ", " reach ", " rated ",
    " offers ", " offer ", " uses ", " use ", " delivers ", " achieves ", " has ",
)
INFERENCE_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "wireless": ("wifi", "wi", "bluetooth"),
    "wifi": ("wireless",),
    "screen": ("display", "panel"),
    "display": ("screen", "panel"),
    "panel": ("display", "screen"),
    "mass": ("weigh", "kg", "gram"),
    "weigh": ("weight", "mass", "kg"),
    "weight": ("weigh", "mass", "kg"),
    "runtime": ("battery", "playback", "hour"),
    "battery": ("runtime", "mah"),
    "storage": ("ssd", "pcie", "gb", "tb"),
    "memory": ("ram", "gb"),
    "chassis": ("aluminum", "alloy", "frame", "body"),
    "portable": ("weigh", "thin", "compact", "lightweight"),
}
COMPARATIVE_LOWER_RE = re.compile(r"(?i)\b(?:under|below|less than|fewer than|at most|<=?)\s+(\$?\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|gb|mb|tb|kg|grams?|g|ms|%|usd|dollars?)?)")
COMPARATIVE_UPPER_RE = re.compile(r"(?i)\b(?:over|above|more than|greater than|exceeds?|at least|>=?)\s+(\$?\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|gb|mb|tb|kg|grams?|g|ms|%|usd|dollars?)?)")
OUTDATED_BANNER_RE = re.compile(r"(?i)\b(?:archived|outdated|deprecated|legacy version|historical archive)\b")
OUTDATED_DATE_RE = re.compile(r"(?i)(?:published|updated|archived|as of|copyright|©)\s*[:\-]?\s*(201[0-9]|202[0-3])\b")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_domain(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
        if parsed.scheme == "file":
            return Path(parsed.path).name or "local_file"
        host = (parsed.netloc or "").lower()
        if ":" in host:
            host = host.split(":", 1)[0]
        return host or None
    except Exception:
        return None


def _tokens(text: str) -> List[str]:
    raw = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 2 and t not in STOPWORDS]
    norm: List[str] = []
    for t in raw:
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            norm.append(t[:-1])
        else:
            norm.append(t)
    return norm


def _extract_numbers_and_units(text: str) -> List[str]:
    """Extracts normalized numeric values (with optional currency or unit) for contradiction checks."""
    matches = re.findall(
        r"(\$?\d+(?:\.\d+)?(?:\s*(?:mb/s|gb/s|tb/s|kbps|mbps|gbps|hours?|hrs?|h|gb|mb|tb|kg|grams?|g|ms|%|usd|dollars?|days?|years?|mah|nits?|w|hz))?)",
        text,
        re.IGNORECASE,
    )
    return [re.sub(r"\s+", " ", m.strip().lower()) for m in matches]


def _unit_category(num_expr: str) -> str:
    low = num_expr.lower()
    if "$" in low or "usd" in low or "dollar" in low:
        return "currency"
    if any(u in low for u in ("mb/s", "gb/s", "tb/s", "kbps", "mbps", "gbps")):
        return "throughput"
    if any(u in low for u in ("nit",)):
        return "luminance"
    if any(u in low for u in ("hour", "hr", "day", "year")):
        return "time"
    if any(u in low for u in ("kg", "gram")):
        return "mass"
    if any(u in low for u in ("gb", "mb", "tb")):
        return "storage"
    if "mah" in low:
        return "battery_mah"
    if "hz" in low:
        return "frequency"
    if "%" in low:
        return "percent"
    return "generic"


def _derive_topic_key(sentence: str) -> str:
    """Builds a compact topic/attribute signature from sentence subject keywords."""
    # Prefer explicit "X: Y" or "X is/costs/has/supports ..." pattern
    colon_match = re.match(r"^\s*([A-Za-z0-9 _\-]{2,40})\s*:\s*(.+)$", sentence)
    if colon_match:
        key_toks = _tokens(colon_match.group(1))
        if key_toks:
            return "_".join(key_toks[:3])

    sent_tokens = _tokens(sentence)
    # Strip numeric tokens from topic key so "12 hours" vs "8 hours" land on the same topic key
    non_num = [t for t in sent_tokens if not re.fullmatch(r"\d+(?:\.\d+)?", t)]
    # Remove common unit words so attribute name dominates
    filtered = [t for t in non_num if t not in {"hours", "hour", "hrs", "usd", "dollars", "percent", "days", "years", "gb", "mb"}]
    return "_".join(filtered[:3]) if filtered else "general"


class ResearchPipeline:
    """
    Phase 6 Multi-Source Research & Evidence Verification Pipeline:
    Understand request -> Plan searches -> Retrieve sources -> Inspect sources ->
    Extract claims -> Associate evidence -> Detect contradictions -> Verify claims -> Generate report.
    """

    def __init__(
        self,
        emit_fn: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
        search_provider_manager: Optional[Any] = None,
    ):
        self.emit_fn = emit_fn
        self.search_provider_manager = search_provider_manager

    async def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.emit_fn:
            try:
                await self.emit_fn(event_type, payload)
            except Exception:
                pass

    @staticmethod
    def understand_and_plan(question: str, explicit_urls: Optional[List[str]] = None) -> Tuple[List[str], List[str]]:
        """Plans search queries and discovers explicit target URLs without fabricating citations."""
        urls: List[str] = []
        for u in (explicit_urls or []):
            if u and u not in urls:
                urls.append(u)

        # Extract any URLs mentioned directly in the natural-language instruction
        inline_urls = re.findall(r"(?:https?|file)://[^\s,;\"'<>]+", question)
        for u in inline_urls:
            cleaned = u.rstrip(".)]")
            if cleaned not in urls:
                urls.append(cleaned)

        # Clean question text without inline URLs for search planning
        clean_question = clean_research_query(question) or re.sub(r"(?:https?|file)://[^\s,;\"'<>]+", "", question).strip()
        core_terms = _tokens(clean_question)
        q_lower = question.lower()

        search_queries: List[str] = []

        # 1. Add full cleaned question as fallback
        if clean_question:
            search_queries.append(clean_question)

        # 2. Extract specific framework/tool names and create targeted queries
        known_frameworks = [
            "playwright", "puppeteer", "selenium", "cypress", "webdriverio", "wdio",
            "testcafe", "nightwatch", "taiko", "codeceptjs", "protractor",
            "robot framework", "capybara", "watir", "cucumber", "behave",
            "appium", "detox", "espresso", "xctest", "earl grey", "kif"
        ]
        found_frameworks = [fw for fw in known_frameworks if fw in q_lower]

        # If question mentions "browser automation frameworks" generically, infer common frameworks
        if not found_frameworks and ("browser automation" in q_lower or "browser automation framework" in q_lower):
            found_frameworks = ["playwright", "puppeteer", "selenium", "cypress", "webdriverio"]

        # 3. Generate framework-specific queries with platform modifiers
        platform_terms = []
        if "apple silicon" in q_lower or "m1" in q_lower or "m2" in q_lower or "m3" in q_lower or "arm64" in q_lower:
            platform_terms = ["apple silicon", "m1", "m2", "arm64"]
        elif "windows" in q_lower:
            platform_terms = ["windows"]
        elif "linux" in q_lower:
            platform_terms = ["linux"]

        # Memory/performance terms
        perf_terms = []
        if "8 gb" in q_lower or "8gb" in q_lower or "memory" in q_lower or "ram" in q_lower:
            perf_terms = ["low memory", "8gb", "memory efficient"]

        # 4. Create targeted queries for each found framework
        for fw in found_frameworks[:3]:  # Limit to top 3 frameworks
            # First query: framework + automation (more reliable)
            search_queries.append(f"{fw} browser automation")

            # Second query: framework + platform (if applicable) - only for first framework to avoid pollution
            if platform_terms and fw == found_frameworks[0]:
                search_queries.append(f"{fw} {platform_terms[0]}")

            # Third query: framework + performance (if applicable) - only for first framework
            if perf_terms and fw == found_frameworks[0]:
                search_queries.append(f"{fw} {perf_terms[0]}")

            # Add official site query
            search_queries.append(f"{fw} official documentation")

        # 5. If no specific frameworks found, use generic but focused queries
        if not found_frameworks:
            # Use first 5 core terms but add "framework" and "automation" for specificity
            focused_terms = core_terms[:5]
            if "browser" not in focused_terms and "automation" not in focused_terms:
                focused_terms = ["browser", "automation", "framework"] + focused_terms
            focused_query = " ".join(focused_terms[:6])
            if platform_terms:
                focused_query += f" {platform_terms[0]}"
            search_queries.append(focused_query)

        # 6. Add a comparison/review query if multiple frameworks or "compare" in question
        if len(found_frameworks) > 1 or "compare" in q_lower or "alternative" in q_lower:
            if found_frameworks:
                search_queries.append(f"{' '.join(found_frameworks[:3])} comparison review")
            else:
                search_queries.append("browser automation framework comparison 2024")

        # 7. Add core terms fallback (first 5 tokens) if different
        if len(core_terms) >= 3 and " ".join(core_terms[:5]) != clean_question:
            search_queries.append(" ".join(core_terms[:5]))

        # Deduplicate while preserving order
        seen = set()
        unique_queries = []
        for q in search_queries:
            if q not in seen:
                seen.add(q)
                unique_queries.append(q)

        return unique_queries, urls

    async def retrieve_source(self, task_id: str, url: str) -> ResearchSource:
        """Retrieves and inspects a single source URL using Playwright without fabricating content."""
        source_id = f"src_{uuid.uuid4().hex[:10]}"
        retrieved_at = _utc_now_iso()
        domain = _extract_domain(url) or ("local_file" if url.startswith("file://") else None)

        browser_manager = BrowserManager.get_instance()
        try:
            page = await browser_manager.get_page(session_id=task_id)

            # Enforce SSRF & navigation policy
            is_safe, norm_url, err = SecurityGuard.validate_navigation_url(url)
            if not is_safe:
                source = ResearchSource(
                    id=source_id,
                    task_id=task_id,
                    url=url,
                    title=url,
                    domain=domain,
                    status=ResearchSourceStatus.FAILED,
                    error_message=f"Blocked navigation URL: {err}",
                    retrieved_at=retrieved_at,
                )
                await ResearchRepository.save_source(source)
                return source

            nav_res = await BrowserPrimitives.navigate(page, norm_url)
            if not nav_res.get("success"):
                source = ResearchSource(
                    id=source_id,
                    task_id=task_id,
                    url=norm_url or url,
                    title=nav_res.get("title") or url,
                    domain=_extract_domain(norm_url or url) or domain,
                    status=ResearchSourceStatus.FAILED,
                    error_message=nav_res.get("error") or "Navigation failed",
                    retrieved_at=retrieved_at,
                )
                await ResearchRepository.save_source(source)
                return source

            status_code = nav_res.get("status_code")
            if status_code is not None and status_code >= 400:
                source = ResearchSource(
                    id=source_id,
                    task_id=task_id,
                    url=page.url or url,
                    title=await page.title() or url,
                    domain=_extract_domain(page.url or url) or domain,
                    status=ResearchSourceStatus.FAILED,
                    error_message=f"HTTP status {status_code}",
                    retrieved_at=retrieved_at,
                )
                await ResearchRepository.save_source(source)
                return source

            title = (await page.title()) or url
            raw_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
            raw_text = re.sub(r"\n{3,}", "\n\n", (raw_text or "").strip())

            # Capture source screenshot
            shot_name = f"{task_id}_{source_id}.png"
            shot_path = str(Path(settings.screenshots_dir) / shot_name)
            try:
                await BrowserPrimitives.capture_screenshot(page, shot_path)
            except Exception:
                pass

            if not raw_text:
                source = ResearchSource(
                    id=source_id,
                    task_id=task_id,
                    url=page.url or url,
                    title=title,
                    domain=_extract_domain(page.url or url) or domain,
                    status=ResearchSourceStatus.FAILED,
                    error_message="Retrieved page had empty readable text",
                    retrieved_at=retrieved_at,
                )
                await ResearchRepository.save_source(source)
                return source

            is_suspicious, matched = SecurityGuard.inspect_untrusted_text(raw_text)
            content_hash = hashlib.sha256(raw_text.encode("utf-8", errors="ignore")).hexdigest()
            is_outdated, outdated_reason = self.detect_outdated_source(title, raw_text[:2000])

            source = ResearchSource(
                id=source_id,
                task_id=task_id,
                url=page.url or url,
                title=title.strip() or url,
                domain=_extract_domain(page.url or url) or domain,
                status=ResearchSourceStatus.RETRIEVED,
                error_message=f"Prompt injection pattern flagged: {matched}" if is_suspicious else None,
                raw_excerpt=raw_text[:8000],
                content_hash=content_hash,
                retrieved_at=retrieved_at,
                prompt_injection_flagged=is_suspicious,
                is_outdated=is_outdated,
                outdated_reason=outdated_reason,
            )
            await ResearchRepository.save_source(source)
            return source

        except Exception as exc:
            source = ResearchSource(
                id=source_id,
                task_id=task_id,
                url=url,
                title=url,
                domain=domain,
                status=ResearchSourceStatus.FAILED,
                error_message=str(exc),
                retrieved_at=retrieved_at,
            )
            await ResearchRepository.save_source(source)
            return source

    @staticmethod
    def inspect_source_sentences(source: ResearchSource) -> List[str]:
        """Splits retrieved source text into clean verifiable factual sentences, filtering prompt injections."""
        if source.status != ResearchSourceStatus.RETRIEVED or not source.raw_excerpt:
            return []
        raw_lines = re.split(r"(?<=[.!?])\s+|\n+", source.raw_excerpt)
        sentences: List[str] = []
        for line in raw_lines:
            cleaned = re.sub(r"\s+", " ", line).strip()
            if len(cleaned) < 12 or len(cleaned) > 360:
                continue
            is_inj, _ = SecurityGuard.inspect_untrusted_text(cleaned)
            if is_inj:
                continue
            if cleaned not in sentences:
                sentences.append(cleaned)
        return sentences[:30]

    @staticmethod
    def _sentence_match_score(claim_text: str, sentence: str) -> float:
        c_toks = set(_tokens(claim_text))
        s_toks = set(_tokens(sentence))
        if not c_toks or not s_toks:
            return 0.0
        overlap = len(c_toks & s_toks) / len(c_toks)
        return overlap

    @staticmethod
    def _extract_predicate_tokens(sentence: str, subject_tokens: Optional[Set[str]] = None) -> Set[str]:
        """
        Extracts the claim's assertion/predicate-object core tokens (excluding shared subject/setting prefix)
        so mere topic/setting overlap cannot mimic supporting evidence.
        """
        low = " " + sentence.lower() + " "
        best_pos = -1
        best_len = 0
        for verb in PREDICATE_ANCHOR_VERBS:
            idx = low.find(verb)
            if idx != -1 and (best_pos == -1 or idx < best_pos):
                best_pos = idx
                best_len = len(verb)

        if best_pos != -1:
            tail_text = low[best_pos + best_len:]
            pred_toks = set(_tokens(tail_text))
        else:
            all_toks = _tokens(sentence)
            half = max(1, len(all_toks) // 2)
            pred_toks = set(all_toks[half:])

        if subject_tokens:
            reduced = pred_toks - subject_tokens
            if reduced:
                return reduced
        return pred_toks

    @staticmethod
    def _extract_subject_tokens(sentence: str) -> List[str]:
        """Extracts leading entity/subject tokens before the predicate verb."""
        low = " " + sentence.lower() + " "
        best_pos = -1
        for verb in PREDICATE_ANCHOR_VERBS:
            idx = low.find(verb)
            if idx != -1 and (best_pos == -1 or idx < best_pos):
                best_pos = idx
        if best_pos > 1:
            return _tokens(low[:best_pos])[:3]
        return _tokens(sentence)[:2]

    @classmethod
    def _subjects_compatible(cls, claim_text: str, sentence: str) -> bool:
        subj_c = set(cls._extract_subject_tokens(claim_text))
        subj_s = set(cls._extract_subject_tokens(sentence))
        if not subj_c or not subj_s:
            return True
        return bool(subj_c & subj_s)

    @classmethod
    def _predicate_overlap(cls, claim_text: str, sentence: str, subject_tokens: Optional[Set[str]] = None) -> Tuple[float, float, bool]:
        """
        Returns (direct_predicate_overlap, expanded_inference_predicate_overlap, tail_core_grounded) in [0, 1].
        """
        pred_toks = cls._extract_predicate_tokens(claim_text, subject_tokens)
        if not pred_toks:
            return 0.0, 0.0, False
        sent_toks = set(_tokens(sentence))
        direct_hits = pred_toks & sent_toks
        direct_ratio = len(direct_hits) / len(pred_toks)

        expanded_hits = set(direct_hits)
        for pt in pred_toks - direct_hits:
            syns = set(INFERENCE_SYNONYMS.get(pt, ()))
            if syns & sent_toks:
                expanded_hits.add(pt)
        expanded_ratio = len(expanded_hits) / len(pred_toks)

        # Ensure the trailing assertion tail (last 2 tokens of the sentence) isn't completely ungrounded
        tail_toks = _tokens(claim_text)[-2:]
        tail_grounded = False
        for tt in tail_toks:
            if tt in sent_toks or (set(INFERENCE_SYNONYMS.get(tt, ())) & sent_toks):
                tail_grounded = True
                break
        return direct_ratio, expanded_ratio, tail_grounded

    @staticmethod
    def _check_numeric_entailment(claim_text: str, sentence: str) -> Optional[bool]:
        """
        Evaluates simple comparative numerical bounds such as 'weighs under 2 kg' vs 'weighs 1.55 kg'.
        Returns True if satisfied, False if explicitly contradicted by source number on same unit category, None otherwise.
        """
        lower_m = COMPARATIVE_LOWER_RE.search(claim_text)
        upper_m = COMPARATIVE_UPPER_RE.search(claim_text)
        if not lower_m and not upper_m:
            return None

        sent_nums = _extract_numbers_and_units(sentence)
        if not sent_nums:
            return None

        def _parse_val_cat(expr: str) -> Tuple[Optional[float], str]:
            m = re.search(r"(\d+(?:\.\d+)?)", expr)
            val = float(m.group(1)) if m else None
            return val, _unit_category(expr)

        if lower_m:
            bound_val, bound_cat = _parse_val_cat(lower_m.group(1))
            for sn in sent_nums:
                s_val, s_cat = _parse_val_cat(sn)
                if bound_val is not None and s_val is not None and (s_cat == bound_cat or bound_cat == "generic" or s_cat == "generic"):
                    return s_val < bound_val
        if upper_m:
            bound_val, bound_cat = _parse_val_cat(upper_m.group(1))
            for sn in sent_nums:
                s_val, s_cat = _parse_val_cat(sn)
                if bound_val is not None and s_val is not None and (s_cat == bound_cat or bound_cat == "generic" or s_cat == "generic"):
                    return s_val > bound_val
        return None

    @staticmethod
    def _detect_polarity(text: str) -> Optional[bool]:
        low = " " + text.lower() + " "
        if any(m in low for m in NEGATION_MARKERS):
            return False
        if any(m in low for m in AFFIRM_MARKERS):
            return True
        return None

    @staticmethod
    def detect_outdated_source(title: str, text: str) -> Tuple[bool, Optional[str]]:
        combined = f"{title}\n{text}"
        banner = OUTDATED_BANNER_RE.search(combined)
        if banner:
            return True, f"Source flagged as '{banner.group(0)}'"
        dated = OUTDATED_DATE_RE.search(combined)
        if dated:
            return True, f"Historical publication cue ({dated.group(0)})"
        return False, None

    @staticmethod
    def _has_misleading_or_contrast_framing(text: str) -> bool:
        low = " " + text.lower() + " "
        return any(m in low for m in REFUTATION_OR_RUMOR_MARKERS) or any(m in low for m in CONTRAST_MARKERS)

    @staticmethod
    def _has_exclusive_term_conflict(text_a: str, text_b: str) -> Optional[str]:
        low_a = set(re.findall(r"[a-z0-9-]+", text_a.lower()))
        low_b = set(re.findall(r"[a-z0-9-]+", text_b.lower()))
        for group in EXCLUSIVE_TERM_GROUPS:
            found_a = low_a & group
            found_b = low_b & group
            if found_a and found_b and found_a != found_b:
                return f"Exclusive term conflict ({', '.join(sorted(found_a))} vs {', '.join(sorted(found_b))})"
        return None

    @classmethod
    def _are_contradictory(cls, text_a: str, text_b: str) -> Optional[str]:
        """Checks whether two excerpts on a matching predicate state conflicting numbers, exclusive terms, or polarities."""
        toks_a = set(_tokens(text_a)) - {t for t in _tokens(text_a) if re.fullmatch(r"\d+(?:\.\d+)?", t)}
        toks_b = set(_tokens(text_b)) - {t for t in _tokens(text_b) if re.fullmatch(r"\d+(?:\.\d+)?", t)}
        if not toks_a or not toks_b:
            return None
        shared = toks_a & toks_b
        jaccard = len(shared) / len(toks_a | toks_b)
        if jaccard < 0.35 or len(shared) < 3:
            return None

        nums_a = _extract_numbers_and_units(text_a)
        nums_b = _extract_numbers_and_units(text_b)
        if nums_a and nums_b and set(nums_a) != set(nums_b):
            by_cat_a: Dict[str, set] = {}
            by_cat_b: Dict[str, set] = {}
            for n in nums_a:
                by_cat_a.setdefault(_unit_category(n), set()).add(n.lower())
            for n in nums_b:
                by_cat_b.setdefault(_unit_category(n), set()).add(n.lower())
            shared_cats = set(by_cat_a) & set(by_cat_b)
            # Only flag numeric discrepancy when a shared category has genuinely conflicting values
            # (not when one excerpt simply mentions an additional spec such as 16GB + 512GB vs 16GB).
            conflicting_cats = [
                cat for cat in shared_cats
                if not (by_cat_a[cat] <= by_cat_b[cat] or by_cat_b[cat] <= by_cat_a[cat])
            ]
            if conflicting_cats:
                # If either side states a comparative threshold ("under 2 kg", "exceeds 10 hours"), check logical entailment first
                entail_ab = cls._check_numeric_entailment(text_a, text_b)
                entail_ba = cls._check_numeric_entailment(text_b, text_a)
                if entail_ab is True or entail_ba is True:
                    return None
                if entail_ab is False or entail_ba is False:
                    return f"Comparative numeric contradiction ({', '.join(nums_a)} vs {', '.join(nums_b)})"
                if not (COMPARATIVE_LOWER_RE.search(text_a) or COMPARATIVE_UPPER_RE.search(text_a) or COMPARATIVE_LOWER_RE.search(text_b) or COMPARATIVE_UPPER_RE.search(text_b)):
                    return f"Numeric discrepancy ({', '.join(nums_a)} vs {', '.join(nums_b)})"

        term_conflict = cls._has_exclusive_term_conflict(text_a, text_b)
        if term_conflict:
            return term_conflict

        pol_a = cls._detect_polarity(text_a)
        pol_b = cls._detect_polarity(text_b)
        if pol_a is not None and pol_b is not None and pol_a != pol_b:
            return "Polarity contradiction (affirmation vs negation on matching subject)"

        return None

    def extract_associate_and_verify(
        self,
        task_id: str,
        question: str,
        sources: List[ResearchSource],
        candidate_claims: Optional[List[str]] = None,
    ) -> Tuple[List[ResearchClaim], List[ContradictionRecord]]:
        """
        Extracts claims from retrieved sources (plus optional candidate claims to audit),
        associates direct verbatim excerpts strictly from retrieved sources, detects
        contradictions across sources, and verifies each claim honestly.
        """
        retrieved = [s for s in sources if s.status == ResearchSourceStatus.RETRIEVED and s.raw_excerpt]
        source_sentences: Dict[str, List[str]] = {
            s.id: self.inspect_source_sentences(s) for s in retrieved
        }
        source_map: Dict[str, ResearchSource] = {s.id: s for s in retrieved}

        # Build initial raw claim propositions
        raw_propositions: List[str] = []
        if candidate_claims:
            for c in candidate_claims:
                c_clean = c.strip()
                if c_clean and c_clean not in raw_propositions:
                    raw_propositions.append(c_clean)

        q_tokens = set(_tokens(question))
        # Build subject/topic tokens (frequent across sentences or from research question)
        sent_df: Dict[str, int] = {}
        total_sents = 0
        for s_list in source_sentences.values():
            for st in s_list:
                total_sents += 1
                for tok in set(_tokens(st)):
                    sent_df[tok] = sent_df.get(tok, 0) + 1
        common_subject_tokens: Set[str] = set(q_tokens)
        if total_sents >= 3:
            for tok, df_cnt in sent_df.items():
                if df_cnt / total_sents >= 0.45:
                    common_subject_tokens.add(tok)

        for src in retrieved:
            sents = source_sentences.get(src.id, [])
            # Rank sentences by relevance to question + factual density (numbers/colons/verbs)
            ranked: List[Tuple[float, str]] = []
            for sent in sents:
                s_toks = set(_tokens(sent))
                q_overlap = (len(q_tokens & s_toks) / len(q_tokens)) if q_tokens else 0.0
                has_fact = 0.25 if (":" in sent or _extract_numbers_and_units(sent)) else 0.0
                ranked.append((q_overlap + has_fact, sent))
            ranked.sort(key=lambda x: x[0], reverse=True)
            for _, sent in ranked[:5]:
                if sent not in raw_propositions:
                    raw_propositions.append(sent)

        # Deduplicate near-identical auto-extracted propositions while preserving every explicit candidate claim
        candidate_set = {c.strip() for c in (candidate_claims or []) if c and c.strip()}
        deduped_props: List[str] = []
        for prop in raw_propositions:
            is_dup = False
            for existing in deduped_props:
                if prop.lower() == existing.lower():
                    is_dup = True
                    break
                if prop in candidate_set:
                    continue
                # Collapse nearly identical wording for auto-extracted sentences ONLY if numbers/polarity match too
                if (
                    self._sentence_match_score(prop, existing) >= 0.85
                    and _extract_numbers_and_units(prop) == _extract_numbers_and_units(existing)
                    and self._detect_polarity(prop) == self._detect_polarity(existing)
                ):
                    is_dup = True
                    break
            if not is_dup:
                deduped_props.append(prop)

        claims: List[ResearchClaim] = []
        contradictions: List[ContradictionRecord] = []
        seen_contradiction_pairs: Set[Tuple[str, str, str]] = set()
        now_iso = _utc_now_iso()

        prop_limit = max(18, len(candidate_claims) + 12) if candidate_claims else 18
        for prop in deduped_props[:prop_limit]:
            topic_key = _derive_topic_key(prop)
            supporting_ids: List[str] = []
            contradicting_ids: List[str] = []
            excerpts: List[SourceExcerpt] = []
            support_type = EvidenceSupportType.UNSUPPORTED

            prop_nums = set(_extract_numbers_and_units(prop))
            prop_pol = self._detect_polarity(prop)
            prop_misleading = self._has_misleading_or_contrast_framing(prop)

            for src in retrieved:
                best_sent = None
                best_score = 0.0
                contradiction_hit = None

                for sent in source_sentences.get(src.id, []):
                    if not self._subjects_compatible(prop, sent):
                        continue
                    sent_misleading = self._has_misleading_or_contrast_framing(sent)
                    conflict_desc = self._are_contradictory(prop, sent)
                    if conflict_desc and not sent_misleading:
                        contradiction_hit = (sent, conflict_desc)
                        continue
                    # Refutation / rumor / contrast sentences must NOT support positive claims
                    if sent_misleading and not prop_misleading:
                        # If a sentence explicitly refutes/debunks the proposition, record contradiction
                        if any(m in (" " + sent.lower() + " ") for m in REFUTATION_OR_RUMOR_MARKERS):
                            shared_cnt = len(set(_tokens(prop)) & set(_tokens(sent)))
                            if shared_cnt >= 3 and self._sentence_match_score(prop, sent) >= 0.60:
                                contradiction_hit = (sent, "Refutation / debunking statement contradicts claim")
                        continue
                    score = self._sentence_match_score(prop, sent)
                    if score > best_score:
                        best_score = score
                        best_sent = sent

                if contradiction_hit is not None:
                    c_sent, c_desc = contradiction_hit
                    if src.id not in contradicting_ids:
                        contradicting_ids.append(src.id)
                    excerpts.append(
                        SourceExcerpt(
                            source_id=src.id,
                            url=src.url,
                            title=src.title,
                            retrieved_at=src.retrieved_at,
                            excerpt=c_sent,
                            support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                        )
                    )
                elif best_sent is not None and best_score >= 0.55:
                    sent_nums = set(_extract_numbers_and_units(best_sent))
                    sent_pol = self._detect_polarity(best_sent)
                    direct_pred_ov, expanded_pred_ov, tail_grounded = self._predicate_overlap(prop, best_sent, common_subject_tokens)
                    exclusive_conflict = self._has_exclusive_term_conflict(prop, best_sent)
                    entail_res = self._check_numeric_entailment(prop, best_sent)

                    # Numeric bound contradiction (e.g. "under 10 hours" vs "18 hours")
                    if entail_res is False and not exclusive_conflict:
                        if src.id not in contradicting_ids:
                            contradicting_ids.append(src.id)
                        excerpts.append(
                            SourceExcerpt(
                                source_id=src.id,
                                url=src.url,
                                title=src.title,
                                retrieved_at=src.retrieved_at,
                                excerpt=best_sent,
                                support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                            )
                        )
                    elif entail_res is True and expanded_pred_ov >= 0.25 and not exclusive_conflict:
                        # Valid quantitative logical inference (e.g. "under 2 kg" entailed by "1.55 kg")
                        if src.id not in supporting_ids:
                            supporting_ids.append(src.id)
                        excerpts.append(
                            SourceExcerpt(
                                source_id=src.id,
                                url=src.url,
                                title=src.title,
                                retrieved_at=src.retrieved_at,
                                excerpt=best_sent,
                                support_type=EvidenceSupportType.INFERENCE,
                            )
                        )
                        if support_type == EvidenceSupportType.UNSUPPORTED:
                            support_type = EvidenceSupportType.INFERENCE
                    else:
                        numbers_compatible = (not prop_nums) or (bool(sent_nums) and prop_nums == sent_nums)
                        polarity_compatible = (prop_pol is None or sent_pol is None or prop_pol == sent_pol)
                        predicate_grounded = direct_pred_ov >= 0.72 and tail_grounded

                        if numbers_compatible and polarity_compatible and not exclusive_conflict and predicate_grounded:
                            if src.id not in supporting_ids:
                                supporting_ids.append(src.id)
                            excerpts.append(
                                SourceExcerpt(
                                    source_id=src.id,
                                    url=src.url,
                                    title=src.title,
                                    retrieved_at=src.retrieved_at,
                                    excerpt=best_sent,
                                    support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                                )
                            )
                            support_type = EvidenceSupportType.DIRECT_EVIDENCE
                        elif (
                            numbers_compatible
                            and polarity_compatible
                            and not exclusive_conflict
                            and expanded_pred_ov >= 0.45
                            and tail_grounded
                            and best_score >= 0.55
                        ):
                            # Paraphrased / synonym-entailed predicate with matching subject -> INFERENCE (PARTIALLY_SUPPORTED)
                            if src.id not in supporting_ids:
                                supporting_ids.append(src.id)
                            excerpts.append(
                                SourceExcerpt(
                                    source_id=src.id,
                                    url=src.url,
                                    title=src.title,
                                    retrieved_at=src.retrieved_at,
                                    excerpt=best_sent,
                                    support_type=EvidenceSupportType.INFERENCE,
                                )
                            )
                            if support_type == EvidenceSupportType.UNSUPPORTED:
                                support_type = EvidenceSupportType.INFERENCE
                elif best_sent is not None and not prop_nums:
                    # Only permit inferential match when predicate/attribute core actually has expanded/entailed overlap
                    # (never pure topic/setting similarity like shared "anechoic chamber" with unmentioned "battery")
                    sent_pol = self._detect_polarity(best_sent)
                    polarity_compatible = (prop_pol is None or sent_pol is None or prop_pol == sent_pol)
                    _, expanded_pred_ov, tail_grounded = self._predicate_overlap(prop, best_sent, common_subject_tokens)
                    entail_res = self._check_numeric_entailment(prop, best_sent)
                    if (
                        polarity_compatible
                        and not self._has_exclusive_term_conflict(prop, best_sent)
                        and (entail_res is True or (expanded_pred_ov >= 0.50 and tail_grounded and best_score >= 0.48))
                    ):
                        if src.id not in supporting_ids:
                            supporting_ids.append(src.id)
                        excerpts.append(
                            SourceExcerpt(
                                source_id=src.id,
                                url=src.url,
                                title=src.title,
                                retrieved_at=src.retrieved_at,
                                excerpt=best_sent,
                                support_type=EvidenceSupportType.INFERENCE,
                            )
                        )
                        if support_type == EvidenceSupportType.UNSUPPORTED:
                            support_type = EvidenceSupportType.INFERENCE

            # Verification status rules (accounting for outdated sources & misleading framing)
            outdated_supporting = [
                sid for sid in supporting_ids
                if source_map[sid].is_outdated or self.detect_outdated_source(source_map[sid].title, source_map[sid].raw_excerpt or "")[0]
            ]
            fresh_supporting = [sid for sid in supporting_ids if sid not in outdated_supporting]

            if contradicting_ids and supporting_ids:
                status = ClaimStatus.CONTRADICTED
                note = f"Conflicting evidence found across {len(supporting_ids)} supporting and {len(contradicting_ids)} contradicting source(s)."
            elif contradicting_ids and not supporting_ids:
                status = ClaimStatus.CONTRADICTED
                note = f"Contradicted or refuted by {len(contradicting_ids)} retrieved source(s)."
            elif len(fresh_supporting) >= 2 and support_type == EvidenceSupportType.DIRECT_EVIDENCE:
                status = ClaimStatus.VERIFIED
                note = f"Corroborated by {len(fresh_supporting)} current retrieved sources with direct verbatim evidence."
            elif len(supporting_ids) >= 1:
                status = ClaimStatus.PARTIALLY_SUPPORTED
                if outdated_supporting and len(fresh_supporting) < 2:
                    note = f"Supported by {len(supporting_ids)} source(s), but relies on outdated source(s) ({len(outdated_supporting)}); lacks >=2 current sources."
                elif support_type == EvidenceSupportType.INFERENCE:
                    note = f"Inferred from {len(supporting_ids)} source(s); lacks exact direct factual corroboration."
                else:
                    note = f"Direct evidence from {len(fresh_supporting)} current source(s) out of {len(retrieved)} retrieved; lacks independent multi-source corroboration."
            else:
                status = ClaimStatus.UNVERIFIED
                support_type = EvidenceSupportType.UNSUPPORTED
                note = "No direct or inferential supporting excerpt found in retrieved sources."

            claims.append(
                ResearchClaim(
                    id=f"clm_{uuid.uuid4().hex[:10]}",
                    task_id=task_id,
                    claim_text=prop,
                    topic_key=topic_key,
                    support_type=support_type,
                    verification_status=status,
                    supporting_source_ids=supporting_ids,
                    contradicting_source_ids=contradicting_ids,
                    excerpts=excerpts,
                    verification_note=note,
                    created_at=now_iso,
                )
            )

        # Build explicit ContradictionRecord pairs across distinct retrieved sources
        for i in range(len(retrieved)):
            for j in range(i + 1, len(retrieved)):
                src_a, src_b = retrieved[i], retrieved[j]
                for sent_a in source_sentences.get(src_a.id, []):
                    for sent_b in source_sentences.get(src_b.id, []):
                        desc = self._are_contradictory(sent_a, sent_b)
                        if desc:
                            pair_key = tuple(sorted([sent_a, sent_b])) + (desc,)
                            if pair_key not in seen_contradiction_pairs:
                                seen_contradiction_pairs.add(pair_key)
                                contradictions.append(
                                    ContradictionRecord(
                                        topic_key=_derive_topic_key(sent_a),
                                        description=desc,
                                        claim_a_text=sent_a,
                                        claim_b_text=sent_b,
                                        source_a_id=src_a.id,
                                        source_a_url=src_a.url,
                                        source_a_title=src_a.title,
                                        source_b_id=src_b.id,
                                        source_b_url=src_b.url,
                                        source_b_title=src_b.title,
                                    )
                                )

        return claims, contradictions

    @staticmethod
    def validate_citations(sources: List[ResearchSource], claims: List[ResearchClaim]) -> List[str]:
        """Validates that every excerpt URL in every claim belongs strictly to retrieved sources."""
        valid_urls = {s.url for s in sources if s.status == ResearchSourceStatus.RETRIEVED}
        errors: List[str] = []
        for claim in claims:
            for ex in claim.excerpts:
                if ex.url not in valid_urls:
                    errors.append(f"Claim '{claim.id}' references unretrieved URL: {ex.url}")
        return errors

    @staticmethod
    def build_report_markdown(
        question: str,
        search_queries: List[str],
        sources: List[ResearchSource],
        claims: List[ResearchClaim],
        contradictions: List[ContradictionRecord],
        limitations: List[str],
    ) -> str:
        retrieved = [s for s in sources if s.status == ResearchSourceStatus.RETRIEVED]
        failed = [s for s in sources if s.status != ResearchSourceStatus.RETRIEVED]
        source_by_id = {s.id: s for s in sources}

        lines: List[str] = [
            f"# Research Report: {question}",
            "",
            f"**Planned Searches:** {', '.join(f'`{q}`' for q in search_queries) if search_queries else 'Direct URL inspection'}",
            f"**Sources Retrieved:** {len(retrieved)} / {len(sources)}",
            "",
            "## Claims & Verification",
        ]

        if not claims:
            lines.append("- No verifiable claims could be extracted from retrieved sources.")
        else:
            for c in claims:
                cite_links = []
                for sid in c.supporting_source_ids:
                    src = source_by_id.get(sid)
                    if src:
                        cite_links.append(f"[{src.title}]({src.url})")
                contra_links = []
                for sid in c.contradicting_source_ids:
                    src = source_by_id.get(sid)
                    if src:
                        contra_links.append(f"[{src.title}]({src.url})")
                cite_str = ", ".join(cite_links) if cite_links else "No supporting citation"
                extra = f" | Contradicted by: {', '.join(contra_links)}" if contra_links else ""
                lines.append(
                    f"- **[{c.verification_status.value} | {c.support_type.value}]** {c.claim_text} — Sources: {cite_str}{extra}"
                )

        if contradictions:
            lines.extend(["", "## Detected Contradictions"])
            for idx, contra in enumerate(contradictions, 1):
                lines.append(
                    f"{idx}. **{contra.description}** ({contra.topic_key})\n"
                    f"   - [{contra.source_a_title}]({contra.source_a_url}): \"{contra.claim_a_text}\"\n"
                    f"   - [{contra.source_b_title}]({contra.source_b_url}): \"{contra.claim_b_text}\""
                )

        lines.extend(["", "## Retrieved Sources"])
        if not retrieved:
            lines.append("- None")
        else:
            for idx, src in enumerate(retrieved, 1):
                flag_note = " ⚠️ Injection pattern detected and filtered" if src.prompt_injection_flagged else ""
                lines.append(f"{idx}. [{src.title}]({src.url}) — Retrieved `{src.retrieved_at}`{flag_note}")

        if failed:
            lines.extend(["", "## Unretrieved / Failed Sources"])
            for src in failed:
                lines.append(f"- `{src.url}` ({src.status.value}): {src.error_message or 'Unknown error'}")

        if limitations:
            lines.extend(["", "## Limitations"])
            for lim in limitations:
                lines.append(f"- {lim}")

        return "\n".join(lines)

    async def run(
        self,
        task_id: str,
        question: str,
        urls: Optional[List[str]] = None,
        max_sources: Optional[int] = None,
        candidate_claims: Optional[List[str]] = None,
    ) -> ResearchReport:
        """Executes the full end-to-end 9-stage research synthesis & verification pipeline."""
        max_src = max_sources or settings.research_max_sources

        # 1-2. Understand request & Plan searches
        search_queries, planned_urls = self.understand_and_plan(question, urls)

        # Check for explicit content URLs (not search engine results)
        content_urls = [u for u in planned_urls if not is_search_engine_url(u)]
        target_urls = content_urls[:max_src]

        search_blocked = False
        search_error = None
        has_explicit_count = bool(
            re.search(
                r"\b(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:different|distinct|separate|independent)?\s*(?:websites?|sources?|sites?)\b",
                (question or "").lower(),
            )
        )
        requested_count = extract_requested_source_count(question)
        if target_urls and not has_explicit_count:
            requested_count = len(target_urls)

        # Priority: Add known good URLs for major browser automation frameworks FIRST
        # Then supplement with search results to reach requested count
        # IMPORTANT: Start with explicit user-provided URLs (target_urls), don't replace them!
        q_lower = question.lower()
        priority_urls = []

        # Known good URLs for major frameworks
        framework_fallbacks = {
            "playwright": [
                "https://playwright.dev/",
                "https://playwright.dev/docs/intro",
                "https://github.com/microsoft/playwright",
            ],
            "puppeteer": [
                "https://pptr.dev/",
                "https://github.com/puppeteer/puppeteer",
                "https://developer.chrome.com/docs/puppeteer/",
            ],
            "selenium": [
                "https://www.selenium.dev/",
                "https://www.selenium.dev/documentation/",
                "https://github.com/SeleniumHQ/selenium",
            ],
            "cypress": [
                "https://www.cypress.io/",
                "https://docs.cypress.io/",
                "https://github.com/cypress-io/cypress",
            ],
            "webdriverio": [
                "https://webdriver.io/",
                "https://webdriver.io/docs/gettingstarted",
                "https://github.com/webdriverio/webdriverio",
            ],
        }

        # Known good URLs for general research topics (fallback when search is blocked)
        topic_fallbacks = {
            "programming languages": [
                "https://en.wikipedia.org/wiki/Programming_language",
                "https://www.tiobe.com/tiobe-index/",
                "https://github.com/trending",
                "https://stackoverflow.blog/2024/02/21/the-most-popular-programming-languages-2024/",
            ],
            "python": [
                "https://www.python.org/",
                "https://docs.python.org/3/",
                "https://pypi.org/",
                "https://en.wikipedia.org/wiki/Python_(programming_language)",
            ],
            "javascript": [
                "https://developer.mozilla.org/en-US/docs/Web/JavaScript",
                "https://nodejs.org/",
                "https://en.wikipedia.org/wiki/JavaScript",
            ],
            "typescript": [
                "https://www.typescriptlang.org/",
                "https://github.com/microsoft/TypeScript",
            ],
            "rust": [
                "https://www.rust-lang.org/",
                "https://doc.rust-lang.org/",
                "https://github.com/rust-lang/rust",
            ],
            "go": [
                "https://go.dev/",
                "https://pkg.go.dev/",
                "https://github.com/golang/go",
            ],
            "ai": [
                "https://en.wikipedia.org/wiki/Artificial_intelligence",
                "https://openai.com/",
                "https://huggingface.co/",
            ],
            "machine learning": [
                "https://en.wikipedia.org/wiki/Machine_learning",
                "https://scikit-learn.org/",
                "https://pytorch.org/",
            ],
            "web development": [
                "https://developer.mozilla.org/en-US/docs/Learn",
                "https://web.dev/",
                "https://en.wikipedia.org/wiki/Web_development",
            ],
            "databases": [
                "https://en.wikipedia.org/wiki/Database",
                "https://www.postgresql.org/",
                "https://www.mongodb.com/",
            ],
            "cloud computing": [
                "https://en.wikipedia.org/wiki/Cloud_computing",
                "https://aws.amazon.com/",
                "https://cloud.google.com/",
            ],
            "containers": [
                "https://www.docker.com/",
                "https://kubernetes.io/",
                "https://en.wikipedia.org/wiki/Container_(software)",
            ],
        }

        # Determine which frameworks are relevant to the question
        relevant_frameworks = []
        for fw in framework_fallbacks.keys():
            if fw in q_lower or ("browser automation" in q_lower and fw in ["playwright", "puppeteer", "selenium", "cypress", "webdriverio"]):
                relevant_frameworks.append(fw)

        # Determine which topics are relevant
        relevant_topics = []
        for topic, urls in topic_fallbacks.items():
            if topic in q_lower:
                relevant_topics.append(topic)

        # Distribute requested_count across relevant frameworks to ensure diversity
        # At minimum, try to get 1 source per framework
        num_frameworks = len(relevant_frameworks)
        if num_frameworks > 0:
            min_per_framework = max(1, requested_count // num_frameworks)
            extra_slots = requested_count % num_frameworks

            # Add priority URLs distributed across frameworks
            for i, fw in enumerate(relevant_frameworks):
                urls = framework_fallbacks[fw]
                # Allocate min_per_framework + 1 for first 'extra_slots' frameworks
                allocation = min_per_framework + (1 if i < extra_slots else 0)
                # But don't exceed available URLs for this framework
                allocation = min(allocation, len(urls))

                for u in urls[:allocation]:
                    if u not in target_urls and len(target_urls) < requested_count:
                        target_urls.append(u)

        # Add topic fallback URLs if search would be needed but might be blocked
        num_topics = len(relevant_topics)
        if num_topics > 0 and len(target_urls) < requested_count:
            min_per_topic = max(1, (requested_count - len(target_urls)) // num_topics)
            extra_slots = (requested_count - len(target_urls)) % num_topics

            for i, topic in enumerate(relevant_topics):
                urls = topic_fallbacks[topic]
                allocation = min_per_topic + (1 if i < extra_slots else 0)
                allocation = min(allocation, len(urls))

                for u in urls[:allocation]:
                    if u not in target_urls and len(target_urls) < requested_count:
                        target_urls.append(u)

        # If no explicit content URLs were provided, discover via SearchProviderManager
        # to fill remaining slots
        search_res = {"success": False, "discovered_urls": [], "blocked": False, "error": None}
        clean_q = search_queries[0] if search_queries else clean_research_query(question)
        if len(target_urls) < requested_count:
            browser_manager = BrowserManager.get_instance()
            page = await browser_manager.get_page(session_id=task_id)
            search_mgr = self.search_provider_manager or SearchProviderManager()

            search_res = await search_mgr.search_and_discover_sources(
                page=page,
                query=clean_q,
                desired_count=requested_count - len(target_urls),
                emit_fn=self._emit,
            )

            if search_res.get("success"):
                search_queries = [clean_q]
            elif search_res.get("blocked"):
                search_blocked = True
                search_error = search_res.get("error")
            else:
                search_error = search_res.get("error")

        # Then add search results to fill remaining slots
        search_urls = search_res.get("discovered_urls", []) if search_res.get("success") else []
        for u in search_urls:
            if len(target_urls) >= requested_count:
                break
            if u not in target_urls:
                target_urls.append(u)

        # If still not enough, truncate to requested_count
        target_urls = target_urls[:requested_count]

        await self._emit(
            "research.planned",
            {"question": question, "search_queries": search_queries, "target_urls": target_urls},
        )

        # 3-4. Retrieve & Inspect real sources
        sources: List[ResearchSource] = []
        for u in target_urls:
            src = await self.retrieve_source(task_id, u)
            sources.append(src)
            await self._emit(
                "research.source_retrieved",
                {
                    "source_id": src.id,
                    "url": src.url,
                    "title": src.title,
                    "status": src.status.value,
                    "retrieved_at": src.retrieved_at,
                    "error_message": src.error_message,
                },
            )

        # 5-8. Extract claims, Associate evidence, Detect contradictions, Verify claims
        claims, contradictions = self.extract_associate_and_verify(
            task_id=task_id,
            question=question,
            sources=sources,
            candidate_claims=candidate_claims,
        )

        citation_errors = self.validate_citations(sources, claims)
        if citation_errors:
            raise ValueError(f"Citation integrity failure: {citation_errors}")

        for claim in claims:
            await ResearchRepository.save_claim(claim)

        await self._emit(
            "research.claims_verified",
            {
                "claim_count": len(claims),
                "contradiction_count": len(contradictions),
                "verified_count": sum(1 for c in claims if c.verification_status == ClaimStatus.VERIFIED),
                "partially_supported_count": sum(1 for c in claims if c.verification_status == ClaimStatus.PARTIALLY_SUPPORTED),
                "contradicted_count": sum(1 for c in claims if c.verification_status == ClaimStatus.CONTRADICTED),
                "unverified_count": sum(1 for c in claims if c.verification_status == ClaimStatus.UNVERIFIED),
            },
        )

        # Build honest limitations list
        retrieved_count = sum(1 for s in sources if s.status == ResearchSourceStatus.RETRIEVED)
        failed_sources = [s for s in sources if s.status != ResearchSourceStatus.RETRIEVED]
        limitations: List[str] = []
        if search_blocked and search_error:
            limitations.append(search_error)
        elif retrieved_count == 0:
            limitations.append("No sources could be retrieved; all claims remain unverified.")
        elif retrieved_count == 1:
            limitations.append("Only 1 source was retrieved; independent cross-source corroboration is unavailable.")
        if failed_sources:
            limitations.append(f"{len(failed_sources)} planned source(s) failed retrieval and were excluded from evidence.")
        if contradictions:
            limitations.append(f"{len(contradictions)} factual contradiction(s) detected across sources and preserved without silent resolution.")
        if any(s.prompt_injection_flagged for s in sources):
            limitations.append("One or more retrieved sources contained prompt-injection patterns that were quarantined.")
        if any(s.is_outdated for s in sources):
            limitations.append("One or more retrieved sources contained outdated/archived publication cues and could not support unconditional verification.")

        summary_markdown = self.build_report_markdown(
            question=question,
            search_queries=search_queries,
            sources=sources,
            claims=claims,
            contradictions=contradictions,
            limitations=limitations,
        )

        distinct_domains = set(
            s.domain for s in sources
            if s.status == ResearchSourceStatus.RETRIEVED and not is_search_engine_url(s.url) and s.domain
        )

        metrics: Dict[str, Any] = {
            "sources_attempted": len(sources),
            "sources_retrieved": retrieved_count,
            "sources_failed": len(failed_sources),
            "distinct_websites_inspected": len(distinct_domains),
            "requested_websites_count": requested_count,
            "distinct_domains": list(distinct_domains),
            "blocked": search_blocked,
            "error": search_error,
            "claims_total": len(claims),
            "claims_verified": sum(1 for c in claims if c.verification_status == ClaimStatus.VERIFIED),
            "claims_partially_supported": sum(1 for c in claims if c.verification_status == ClaimStatus.PARTIALLY_SUPPORTED),
            "claims_contradicted": sum(1 for c in claims if c.verification_status == ClaimStatus.CONTRADICTED),
            "claims_unverified": sum(1 for c in claims if c.verification_status == ClaimStatus.UNVERIFIED),
            "contradictions_detected": len(contradictions),
            "citation_integrity_errors": 0,
        }

        report = ResearchReport(
            id=f"rep_{uuid.uuid4().hex[:10]}",
            task_id=task_id,
            research_question=question,
            search_queries=search_queries,
            sources=sources,
            claims=claims,
            contradictions=contradictions,
            limitations=limitations,
            summary_markdown=summary_markdown,
            metrics=metrics,
            generated_at=_utc_now_iso(),
        )
        await ResearchRepository.save_report(report)
        await self._emit(
            "research.report_generated",
            {"report_id": report.id, "metrics": metrics},
        )
        return report

    async def generate_deliverable(
        self,
        report: ResearchReport,
        format: OutputFormat,
        spec: Optional[DeliverableSpec] = None,
    ) -> RenderedDeliverable:
        """Generate a deliverable from a research report in the specified format."""
        if spec is None:
            spec = DeliverableSpec(format=format)
        else:
            spec.format = format

        generator = get_deliverable_generator()
        deliverable = await generator.generate(report, spec)

        await self._emit(
            "research.deliverable_generated",
            {
                "report_id": report.id,
                "deliverable_id": deliverable.checksum,
                "format": format.value,
                "file_size_bytes": deliverable.file_size_bytes,
            },
        )

        return deliverable
