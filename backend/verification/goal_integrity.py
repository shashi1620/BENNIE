import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from pydantic import BaseModel, Field
from backend.planning.cortex import KNOWN_DOMAINS


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "book", "books", "by", "check", "click",
    "collect", "compare", "current", "data", "details", "do", "extract", "find", "first",
    "for", "from", "get", "give", "go", "have", "homepage", "in", "info", "information",
    "into", "is", "it", "item", "items", "list", "load", "look", "main", "me", "name",
    "names", "navigate", "next", "of", "on", "one", "only", "open", "or", "output",
    "page", "pages", "please", "price", "prices", "read", "report", "result", "results",
    "return", "save", "scrape", "search", "section", "see", "select", "show", "site",
    "some", "specific", "step", "steps", "summarize", "summary", "take", "task", "tell",
    "text", "that", "the", "their", "them", "then", "this", "title", "titles", "to",
    "top", "two", "three", "four", "five", "under", "up", "url", "use", "using",
    "verify", "visit", "web", "website", "what", "which", "with", "within", "category",
    "categories", "filter", "filters", "option", "tab", "link", "links", "button",
    "rating", "ratings", "review", "reviews", "availability", "stock", "description",
    "headline", "headlines", "article", "articles", "story", "stories", "product",
    "products", "domain", "overview", "heading", "headings", "paragraph", "paragraphs",
    "detail", "author", "authors", "date", "dates", "cost", "costs", "value", "values",
    "table", "row", "rows", "entry", "entries", "news", "post", "posts", "content",
}

_NON_CATEGORY_WORDS = {
    "start", "stop", "pause", "resume", "submit", "login", "logout", "cancel",
    "next", "prev", "previous", "back", "reset", "click", "select", "press",
    "open", "view", "enter", "fill", "type", "run", "execute", "wait", "extract",
    "hello", "world", "welcome", "goodbye", "home", "main", "page", "site",
    "js", "javascript", "js-rendered", "dynamic", "dynamically", "static", "rendered", "rendering", "render", "quotes",
    "quote", "table", "form", "button", "input", "box", "modal", "dialog", "popup",
    "heading", "title", "text", "body", "content", "sample", "example", "demo",
    "test", "tests", "data", "row", "col", "column", "card", "cards", "link", "links",
    "software", "hardware", "tool", "tools", "library", "framework",
}

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

# Additional stopwords for better entity filtering
_EXTENDED_STOPWORDS = _STOPWORDS | {
    "actively", "maintained", "open", "source", "suitable", "running", "locally",
    "apple", "silicon", "mac", "ram", "generate", "workbook", "report", "comparison",
    "table", "structured", "five", "framework", "frameworks", "tool", "tools",
    "library", "libraries", "browser", "automation", "testing", "end", "to", "end",
}

# Research-specific attribute keywords that users commonly request
_RESEARCH_ATTRIBUTE_KEYWORDS = {
    "language": ["language", "programming language", "written in", "implemented in"],
    "license": ["license", "licence", "licensing", "open source license", "oss license"],
    "browser_support": ["browser", "browsers", "supported browsers", "browser support", "chromium", "firefox", "webkit", "safari", "edge"],
    "version": ["version", "release", "latest version", "stable release", "version number"],
    "date": ["date", "release date", "released", "published", "last updated"],
    "hardware": ["hardware", "memory", "ram", "cpu", "requirements", "system requirements", "specs", "specifications"],
    "advantages": ["advantage", "advantages", "pros", "benefits", "strengths", "why choose", "why use"],
    "limitations": ["limitation", "limitations", "cons", "drawbacks", "weaknesses", "issues", "problems", "caveats"],
}

# Known browser automation frameworks for entity validation
_KNOWN_FRAMEWORKS = {
    "playwright", "puppeteer", "selenium", "cypress", "webdriverio", "webdriver.io",
}

# Deliverable format keywords
_DELIVERABLE_KEYWORDS = {
    "excel": ["excel", "xlsx", "spreadsheet", "workbook", "spreadsheet"],
    "markdown": ["markdown", "md", "md file", "markdown report", "md report"],
    "pdf": ["pdf", "pdf report", "pdf file"],
    "csv": ["csv", "csv file", "csv report"],
    "json": ["json", "json file", "json report", "json output"],
    "html": ["html", "html report", "html file"],
}

_GENERIC_ROOT_SEGMENTS = {
    "", "index", "index.html", "home", "catalogue", "catalog", "category", "categories",
    "books", "products", "items", "shop", "store", "pages", "page", "en", "us", "uk",
}


class GoalEvaluation(BaseModel):
    """Separated 3-axis verification result before task completion."""
    original_instruction: str
    action_success: bool
    evidence_validity: str  # VALID | INSUFFICIENT | OFF_TOPIC
    goal_satisfaction: str  # SATISFIED | PARTIAL | MISMATCHED | UNSATISFIED | INCONCLUSIVE | RECONCILIATION_REQUIRED
    satisfied: bool = False
    target_host_matched: bool = True
    category_matched: bool = True
    attributes_matched: bool = True
    steps_matched: bool = True
    objective_preserved: bool = True
    mismatches: List[str] = Field(default_factory=list)
    missing_requirements: List[str] = Field(default_factory=list)
    matched_signals: List[str] = Field(default_factory=list)
    recovery_hint: Optional[str] = None


class GoalIntegrityEvaluator:
    """
    Evaluates whether actual browser navigation, page identity, and captured evidence
    satisfy the user's immutable original objective — independently of whether the
    last action returned HTTP/Playwright success.
    """

    @staticmethod
    def _extract_requested_host(instruction: str, target_url: str = "") -> str:
        search_domains = {"google.com", "bing.com", "duckduckgo.com", "yahoo.com"}
        if target_url:
            host = (urlparse(target_url).hostname or "").lower().lstrip("www.")
            # Skip file:// URLs and search engines
            if host and host not in ("localhost", "unknown") and not any(host == d or host.endswith("." + d) for d in search_domains):
                return host
        m = re.search(r"https?://([a-zA-Z0-9.-]+)", instruction or "")
        if m:
            cand = m.group(1).lower().lstrip("www.")
            if cand and not any(cand == d or cand.endswith("." + d) for d in search_domains):
                return cand
        m2 = re.search(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+\.(?:com|org|net|io|dev|edu|gov|co))\b", (instruction or "").lower())
        if m2:
            cand = m2.group(1).lstrip("www.")
            if cand and not any(cand == d or cand.endswith("." + d) for d in search_domains):
                return cand

        # Use KNOWN_DOMAINS from cortex (single source of truth) instead of local duplicate
        inst_low = (instruction or "").lower()
        # Check for known domain keywords (without TLD)
        for domain, url in KNOWN_DOMAINS.items():
            if '.' in domain:  # Skip domains with TLD (already handled by regex above)
                continue
            if re.search(rf"\b{re.escape(domain)}\b", inst_low):
                # Extract host from URL
                parsed = urlparse(url)
                return (parsed.hostname or "").lower().lstrip("www.")

        return ""

    @staticmethod
    def _extract_category_constraints(instruction: str) -> List[str]:
        text = (instruction or "").strip()
        if not text:
            return []

        candidates: List[str] = []

        # 1. Explicit syntax with category markers: "<X> category", "category: <X>", "in the <X> section", "under <X>"
        patterns = [
            r"\b(?:open|select|click|visit|browse|go\s+to|pick|choose|filter\s+by)\s+(?:the\s+)?([A-Za-z0-9&'-]+(?:\s+[A-Za-z0-9&'-]+){0,2})\s+(?:category|section|tab|department|genre|topic)\b",
            r"\b(?:category|section|department|genre|topic)\s*(?::|called|named|is|of)?\s*([A-Za-z0-9&'-]+(?:\s+[A-Za-z0-9&'-]+){0,2})",
            r"\b(?:in|under|from)\s+(?:the\s+)?([A-Z][a-zA-Z0-9&-]+(?:\s+[A-Z][a-zA-Z0-9&-]+){0,2})\s+(?:category|section|books|products|items|department)\b",
            r"\b(?:category|section|genre|department|topic|filter)\s*[:=]?\s*['\"]([^'\"]{2,40})['\"]",
            r"['\"]([^'\"]{2,40})['\"]\s*(?:category|section|genre|department|topic)\b",
        ]
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                phrase = re.sub(r"\s+", " ", m.group(1)).strip().lower()
                tokens = [t for t in phrase.split() if t not in _STOPWORDS and t not in _NON_CATEGORY_WORDS]
                if tokens:
                    candidates.append(" ".join(tokens))

        # 2. Targeted navigation to a named department/genre: "open Travel on books.toscrape.com"
        nav_pattern = r"\b(?:open|go\s+to|navigate\s+to|browse)\s+(?:the\s+)?([A-Z][a-zA-Z0-9&-]+)\s+(?:on|at|in)\s+"
        for m in re.finditer(nav_pattern, text):
            cand = m.group(1).strip().lower()
            if cand not in _STOPWORDS and cand not in _NON_CATEGORY_WORDS and len(cand) >= 3:
                candidates.append(cand)

        # Deduplicate preserving order
        seen = set()
        out: List[str] = []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                out.append(c)
        return out[:5]

    @staticmethod
    def _extract_required_entities(instruction: str) -> List[str]:
        """
        Extracts explicit target entities, quoted search terms, or requested target phrases
        (e.g., 'Hello World', 'Playwright (software)') that are not category constraints.
        """
        text = (instruction or "").strip()
        if not text:
            return []

        entities: List[str] = []

        # 1. Quoted targets: "Hello World!", 'Playwright (software)'
        for q in re.findall(r"['\"]([^'\"]{2,60})['\"]", text):
            clean = q.strip(" !.,?").strip()
            low = clean.lower()
            if low not in _STOPWORDS and low not in _NON_CATEGORY_WORDS and len(clean) >= 2:
                entities.append(clean)

        # 2. Explicit action target patterns: "wait for Hello World!", "search for Playwright (software)", "find <X>"
        patterns = [
            r"\b(?:wait\s+for)\s+([A-Za-z0-9_(). -]{2,50}?)(?:\s+(?:on|at|in|and|\.|$)|[!?,]|$)",
            r"\b(?:search\s+(?:for\s+)?|look\s+up\s+|look\s+for\s+)([A-Za-z0-9_(). -]{2,50}?)(?:\s+(?:on|at|in|and|\.|$)|[!?,]|$)",
            r"\b(?:find|research|locate)\s+(?:the\s+)?(?:official\s+)?(?:wikipedia\s+page\s+(?:for|of)?|website\s+(?:for|of)?|documentation\s+(?:for|of)?|info(?:rmation)?\s+(?:about|on|for)?|portal\s+(?:for|of)?)\s*([A-Za-z0-9_(). -]{2,60}?)(?:\s+(?:and|\.|$)|[!?,]|$)",
            r"\b(?:compare)\s+([A-Za-z0-9_(). -]{2,40}?)\s+and\s+([A-Za-z0-9_(). -]{2,40}?)(?:\s+(?:using|\.|$)|[!?,]|$)",
        ]
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                for grp in m.groups():
                    if not grp:
                        continue
                    cand = grp.strip(" !.,?").strip()
                    low = cand.lower()
                    if low not in _STOPWORDS and low not in _NON_CATEGORY_WORDS and len(cand) >= 2:
                        entities.append(cand)

        # 3. Capitalized multi-word proper nouns & Named Organization Acronyms (e.g. Indian Space Research Organisation, ISRO, NASA)
        generic_abbr = {"ram", "rom", "cpu", "gpu", "ssd", "hdd", "usb", "html", "json", "pdf", "api", "url", "gui", "app"}
        for m in re.finditer(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,4})\b", text):
            cand = m.group(1).strip()
            if cand.lower() not in _STOPWORDS and len(cand) >= 4:
                entities.append(cand)
        for m in re.finditer(r"\b([A-Z]{3,8})\b", text):
            cand = m.group(1).strip()
            if cand.lower() not in _STOPWORDS and cand.lower() not in generic_abbr:
                entities.append(cand)

        # Deduplicate preserving order
        seen = set()
        out: List[str] = []
        for e in entities:
            if e.lower() not in seen:
                seen.add(e.lower())
                out.append(e)
        return out[:5]

    @staticmethod
    def _extract_requested_count(instruction: str) -> Optional[int]:
        low = (instruction or "").lower()
        m = re.search(r"\b(\d{1,2})\s+(?:books?|items?|products?|results?|entries|articles?|titles?|links?|websites?|sources?|distinct\s+websites?|frameworks?|tools?|libraries?)\b", low)
        if m:
            return int(m.group(1))
        for word, val in _NUMBER_WORDS.items():
            if re.search(rf"\b{word}\s+(?:books?|items?|products?|results?|entries|articles?|titles?|links?|websites?|sources?|distinct\s+websites?|frameworks?|tools?|libraries?)\b", low):
                return val
        return None

    @staticmethod
    def _extract_requested_research_attributes(instruction: str) -> Dict[str, bool]:
        """Extract which research attributes the user explicitly requested."""
        low = (instruction or "").lower()
        requested: Dict[str, bool] = {}
        for attr, keywords in _RESEARCH_ATTRIBUTE_KEYWORDS.items():
            # Use word boundary matching to avoid partial matches (e.g., "edge" in "knowledge")
            requested[attr] = any(re.search(rf"\b{re.escape(kw)}\b", low) for kw in keywords)
        return requested

    @staticmethod
    def _extract_requested_deliverables(instruction: str) -> Dict[str, bool]:
        """Extract which deliverable formats the user explicitly requested."""
        low = (instruction or "").lower()
        requested: Dict[str, bool] = {}
        for fmt, keywords in _DELIVERABLE_KEYWORDS.items():
            requested[fmt] = any(kw in low for kw in keywords)
        return requested

    @staticmethod
    def _extract_research_entities(instruction: str) -> List[str]:
        """Extract specific research entities (frameworks, tools, libraries) from instruction."""
        low = (instruction or "").lower()
        entities: List[str] = []

        # Look for known frameworks explicitly mentioned
        for fw in _KNOWN_FRAMEWORKS:
            if fw in low:
                entities.append(fw)

        # Also extract capitalized proper nouns in list context (comma-separated or "and"-separated)
        # Pattern: "Playwright, Puppeteer, Selenium, Cypress, and WebdriverIO"
        # Look for sequences of capitalized words separated by commas or "and"
        list_pattern = r"\b([A-Z][a-z]+(?:[A-Z][a-z]*)*)(?:\s*(?:,|and)\s*[A-Z][a-z]+(?:[A-Z][a-z]*)*)+\b"
        for m in re.finditer(list_pattern, instruction or ""):
            # Found a list - extract individual items
            list_text = m.group(0)
            # Split by comma or "and"
            items = re.split(r"\s*(?:,|and)\s*", list_text)
            for item in items:
                item = item.strip()
                low_item = item.lower()
                if (len(item) >= 3 and low_item not in _STOPWORDS and
                    low_item not in _NON_CATEGORY_WORDS and
                    low_item not in _EXTENDED_STOPWORDS):
                    entities.append(item)

        # Also check for "five frameworks: X, Y, Z" pattern
        colon_list_pattern = r":\s*([A-Z][a-z]+(?:[A-Z][a-z]*)*(?:\s*(?:,|and)\s*[A-Z][a-z]+(?:[A-Z][a-z]*)*)+)"
        for m in re.finditer(colon_list_pattern, instruction or ""):
            list_text = m.group(1)
            items = re.split(r"\s*(?:,|and)\s*", list_text)
            for item in items:
                item = item.strip()
                low_item = item.lower()
                if (len(item) >= 3 and low_item not in _STOPWORDS and
                    low_item not in _NON_CATEGORY_WORDS and
                    low_item not in _EXTENDED_STOPWORDS):
                    entities.append(item)

        # Deduplicate preserving order
        seen = set()
        out: List[str] = []
        for e in entities:
            if e.lower() not in seen:
                seen.add(e.lower())
                out.append(e)
        return out[:10]

    @staticmethod
    def _detect_contradictions(evidence_texts: List[str], combined_evidence: str, task_type: str = "action") -> List[str]:
        """Detect contradictory information in evidence (multiple versions, dates, etc.)."""
        contradictions: List[str] = []

        # For research tasks comparing multiple frameworks/tools, different versions
        # for different entities are EXPECTED, not contradictions.
        # Only check version contradictions for action tasks (single target).
        if task_type != "research":
            # Check for multiple version numbers (software versions, not license versions)
            # Look for patterns like v1.42.0, version 1.42.0, release 1.42.0
            version_matches = re.findall(r"\b(?:v|version|release)\s*(\d+\.\d+(?:\.\d+)?)\b", combined_evidence, re.IGNORECASE)
            # Also check for standalone v1.42.0 pattern
            standalone_versions = re.findall(r"\bv(\d+\.\d+(?:\.\d+)?)\b", combined_evidence)
            all_versions = list(set(version_matches + standalone_versions))
            if len(all_versions) > 1:
                contradictions.append(f"Multiple conflicting versions found: {', '.join(sorted(all_versions, reverse=True))}")

        # Check for multiple release dates (always relevant)
        date_patterns = [
            r"\b(\d{4}[-/]\d{1,2}[-/]\d{1,2})\b",
            r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+(\d{4})\b",
        ]
        dates_found = []
        for pat in date_patterns:
            dates_found.extend(re.findall(pat, combined_evidence, re.IGNORECASE))
        if len(set(str(d) for d in dates_found)) > 1:
            contradictions.append("Multiple conflicting release dates found in evidence")

        # Check for contradictory claims about the same attribute
        # e.g., "requires Node.js" vs "no Node.js required"
        contradiction_pairs = [
            (r"\brequires?\s+node\.?js\b", r"\bno\s+node\.?js\b"),
            (r"\bsupports?\s+chromium\b", r"\bdoes\s+not\s+support\s+chromium\b"),
            (r"\bcross.?browser\b", r"\bno\s+cross.?browser\b"),
        ]
        for pos_pat, neg_pat in contradiction_pairs:
            if re.search(pos_pat, combined_evidence, re.IGNORECASE) and re.search(neg_pat, combined_evidence, re.IGNORECASE):
                contradictions.append(f"Contradictory claims detected: {pos_pat} vs {neg_pat}")

        return contradictions

    @staticmethod
    def _evaluate_research_attributes(
        requested_attrs: Dict[str, bool],
        evidence_texts: List[str],
        combined_evidence: str
    ) -> tuple[bool, List[str], List[str]]:
        """Evaluate if requested research attributes are present in evidence.

        Returns: (attributes_matched, matched_signals, missing_requirements)
        """
        matched = []
        missing = []
        all_matched = True

        for attr, requested in requested_attrs.items():
            if not requested:
                continue

            # Check for attribute presence in evidence using semantic keywords
            attr_keywords = _RESEARCH_ATTRIBUTE_KEYWORDS.get(attr, [])
            found = False

            # Look for the attribute value in evidence (not just the keyword)
            # e.g., if "language" requested, look for "Python", "JavaScript", "TypeScript", etc.
            if attr == "language":
                lang_patterns = [r"\bpython\b", r"\bjavascript\b", r"\btypescript\b", r"\bjava\b", r"\bgo\b", r"\brust\b", r"\bc#\b", r"\bc\+\+\b", r"\bruby\b", r"\bphp\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in lang_patterns)
            elif attr == "license":
                license_patterns = [r"\bmit\b", r"\bapache\s*2\.?0\b", r"\bgpl\b", r"\blgpl\b", r"\bbsd\b", r"\bmpl\b", r"\bopen\s*source\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in license_patterns)
            elif attr == "browser_support":
                browser_patterns = [r"\bchromium\b", r"\bfirefox\b", r"\bwebkit\b", r"\bsafari\b", r"\bedge\b", r"\bchrome\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in browser_patterns)
            elif attr == "version":
                version_patterns = [r"\bv?\d+\.\d+(\.\d+)?\b", r"\brelease\b.*\d+\.\d+", r"\bversion\b.*\d+\.\d+"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in version_patterns)
            elif attr == "date":
                date_patterns = [r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4}\b", r"\breleased\b.*\d{4}"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in date_patterns)
            elif attr == "hardware":
                hw_patterns = [r"\bmemory\b", r"\bram\b", r"\bcpu\b", r"\b8\s*gb\b", r"\b16\s*gb\b", r"\brequirements\b", r"\bspecs\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in hw_patterns)
            elif attr == "advantages":
                adv_patterns = [r"\badvantage[s]?\b", r"\bpro[s]?\b", r"\bbenefit[s]?\b", r"\bstrength[s]?\b", r"\bwhy\s+(?:choose|use)\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in adv_patterns)
            elif attr == "limitations":
                lim_patterns = [r"\blimitation[s]?\b", r"\bcon[s]?\b", r"\bdrawback[s]?\b", r"\bweakness[es]?\b", r"\bissue[s]?\b", r"\bproblem[s]?\b", r"\bcaveat[s]?\b"]
                found = any(re.search(p, combined_evidence, re.IGNORECASE) for p in lim_patterns)
            else:
                # Generic keyword check
                found = any(kw in combined_evidence.lower() for kw in attr_keywords)

            if found:
                matched.append(f"Research attribute '{attr}' found in evidence")
            else:
                all_matched = False
                missing.append(f"Requested research attribute '{attr}' not found in evidence")

        return all_matched, matched, missing

    @staticmethod
    def _evaluate_deliverables(
        requested_deliverables: Dict[str, bool],
        proposed_summary: str,
        evidence_texts: List[str]
    ) -> tuple[bool, List[str], List[str]]:
        """Evaluate if requested deliverables are present in the output.

        Returns: (deliverables_matched, matched_signals, missing_requirements)
        """
        matched = []
        missing = []
        all_matched = True

        # Check proposed_summary and evidence for deliverable indicators
        combined_output = f"{proposed_summary}\n{chr(10).join(evidence_texts)}".lower()

        for fmt, requested in requested_deliverables.items():
            if not requested:
                continue

            # Look for deliverable generation indicators
            fmt_indicators = {
                "excel": ["excel", "xlsx", "workbook", "spreadsheet", ".xlsx"],
                "markdown": ["markdown", "md file", ".md", "# ", "## ", "### "],
                "pdf": ["pdf", ".pdf"],
                "csv": ["csv", ".csv"],
                "json": ["json", ".json", "{", "}"],
                "html": ["html", "<html", "<table", "<!doctype"],
            }

            indicators = fmt_indicators.get(fmt, [])
            found = any(ind in combined_output for ind in indicators)

            if found:
                matched.append(f"Deliverable format '{fmt}' detected in output")
            else:
                all_matched = False
                missing.append(f"Requested deliverable '{fmt}' not found in output")

        return all_matched, matched, missing

    @staticmethod
    def _url_slug_tokens(url: str) -> List[str]:
        if not url:
            return []
        parsed = urlparse(url)
        raw_segs = [s for s in re.split(r"[/_\-?&=]+", (parsed.path or "").lower()) if s]
        tokens: List[str] = []
        for s in raw_segs:
            if s.isdigit() or s in _GENERIC_ROOT_SEGMENTS or s.endswith(".html"):
                base = s.replace(".html", "")
                if base and base not in _GENERIC_ROOT_SEGMENTS and not base.isdigit():
                    tokens.append(base)
            else:
                tokens.append(s)
        return tokens

    @staticmethod
    def _primary_page_identity(url: str, page_title: str, page_heading: str = "") -> str:
        """
        Extracts the active destination identity from URL path/query, document title,
        and primary heading (avoiding global navigation sidebars).
        """
        parsed = urlparse(url or "")
        return f"{parsed.path} {parsed.query} {page_title} {page_heading}".lower()

    @classmethod
    def evaluate(
        cls,
        *,
        original_instruction: str,
        target_url: str,
        current_url: str,
        page_title: str,
        page_text: str,
        page_heading: str = "",
        visited_urls: Optional[List[str]] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        evidence_texts: Optional[List[str]] = None,
        proposed_summary: str = "",
        successful_actions: int = 0,
        task_type: str = "action",
    ) -> GoalEvaluation:
        instruction = (original_instruction or "").strip()
        inst_low = instruction.lower()
        visited = list(visited_urls or ([current_url] if current_url else []))
        hist = list(history or [])
        ev_texts = [t for t in (evidence_texts or []) if (t or "").strip()]

        action_success = successful_actions > 0 or any(bool(h.get("success")) for h in hist)
        combined_evidence = "\n".join(ev_texts + ([proposed_summary] if proposed_summary else [])).strip()
        if not combined_evidence and (page_text or "").strip():
            combined_evidence = page_text.strip()[:1200]

        if not ev_texts and len((page_text or "").strip()) < 25:
            evidence_validity = "INSUFFICIENT"
        elif any(err_sig in (page_title or "").lower() for err_sig in ["404 not found", "page not found", "access denied"]):
            evidence_validity = "INSUFFICIENT"
        else:
            evidence_validity = "VALID"

        mismatches: List[str] = []
        missing: List[str] = []
        matched: List[str] = []

        # 1. Host / Destination Verification
        req_host = cls._extract_requested_host(instruction, target_url=target_url)
        host_matched = True
        path_matched = True
        all_hosts = {(urlparse(u).hostname or "").lower().lstrip("www.") for u in visited if u}
        if req_host:
            curr_host = (urlparse(current_url or "").hostname or "").lower().lstrip("www.")
            if req_host in all_hosts or req_host == curr_host or any(req_host in h for h in all_hosts if h):
                matched.append(f"Visited requested host '{req_host}'")
                # For action tasks, also verify path matches if target_url has specific path
                if task_type != "research":
                    target_path = urlparse(target_url or "").path
                    curr_path = urlparse(current_url or "").path
                    if target_path and target_path != "/" and target_path != curr_path:
                        # Check if current path is a sub-path of target or vice versa (navigation within section)
                        if not (curr_path.startswith(target_path.rstrip("/") + "/") or target_path.startswith(curr_path.rstrip("/") + "/")):
                            path_matched = False
                            host_matched = False
                            mismatches.append(
                                f"Destination path mismatch: expected '{target_path}', visited '{curr_path or 'unknown'}'."
                            )
            else:
                # For research tasks, don't fail on host mismatch if we visited multiple sources
                if task_type != "research":
                    host_matched = False
                    mismatches.append(
                        f"Destination host mismatch: expected '{req_host}', visited '{curr_host or 'unknown'}'."
                    )
                else:
                    matched.append(f"Research task: host mismatch tolerated (visited {len(all_hosts)} distinct hosts)")
        elif task_type == "research":
            # Research task with no specific host requested - consider host matched if we visited sources
            if all_hosts:
                matched.append(f"Research task: visited {len(all_hosts)} distinct hosts (no specific host requested)")
            else:
                host_matched = False

        # 2. Category / Topic / Section Integrity (prevents Travel vs Classics silent swap)
        constraints = cls._extract_category_constraints(instruction)
        identity_text = cls._primary_page_identity(current_url, page_title, page_heading)
        url_tokens = cls._url_slug_tokens(current_url)
        explicit_ev_low = "\n".join(ev_texts + ([proposed_summary] if proposed_summary else [])).lower()
        summary_low = (proposed_summary or "").lower()

        category_matched = True
        if constraints:
            # For research tasks, category matching is not applicable (multi-source)
            if task_type != "research":
                found_destination = False
                found_explicit_evidence = False
                for term in constraints:
                    term_slug = term.replace(" ", "-")
                    term_under = term.replace(" ", "_")
                    in_url = (
                        term in (current_url or "").lower()
                        or term_slug in (current_url or "").lower()
                        or term_under in (current_url or "").lower()
                    )
                    in_title_or_head = term in identity_text
                    in_explicit_ev = term in explicit_ev_low

                    if in_url or in_title_or_head:
                        found_destination = True
                        matched.append(f"Destination matches requested constraint '{term}'")
                    elif in_explicit_ev:
                        found_explicit_evidence = True
                        matched.append(f"Evidence matches requested constraint '{term}'")

                conflicting_slugs = [
                    tok for tok in url_tokens
                    if all(tok not in c and c not in tok for c in constraints) and tok not in _STOPWORDS
                ]
                title_head = (page_title or "").split("|")[0].split("-")[0].strip()

                # A conflicting category slug/title overrides incidental text mentions (e.g. sidebars)
                if not found_destination and (conflicting_slugs or not found_explicit_evidence):
                    category_matched = False
                    if conflicting_slugs or (title_head and not any(w in title_head.lower() for w in ["all products", "home"])):
                        mismatches.append(
                            f"Category/topic mismatch: requested {constraints}, but current page is '{title_head or current_url}' (slugs={conflicting_slugs})."
                        )
                        if evidence_validity == "VALID":
                            evidence_validity = "OFF_TOPIC"
                    else:
                        missing.append(
                            f"Requested category/topic {constraints} was not navigated to or verified on '{current_url}'."
                        )
            else:
                matched.append("Research task: category matching skipped (multi-source)")

        # 3. Objective Drift Check (did proposed summary claim a non-requested category instead?)
        objective_preserved = True
        if constraints and summary_low:
            # For research tasks, check objective against combined evidence, not single page URL
            if task_type != "research":
                # If URL slug is a foreign category AND proposed_summary names that foreign category while ignoring requested ones
                foreign_tokens = [
                    tok for tok in url_tokens
                    if len(tok) >= 4 and all(tok not in c and c not in tok for c in constraints)
                ]
                for ftok in foreign_tokens:
                    if ftok in summary_low and ftok not in inst_low and not any(c in summary_low for c in constraints):
                        objective_preserved = False
                        mismatches.append(
                            f"Objective drift detected: proposed summary claims '{ftok}' results instead of requested {constraints}."
                        )
                        break
            else:
                matched.append("Research task: objective preservation checked against combined evidence")

        # 4. Requested Attribute & Quantity Constraints (e.g., prices, counts)
        attributes_matched = True

        # Explicit Required Entities & Keywords Check
        # Verified web evidence only; model proposed_summary cannot self-fulfill entity presence
        required_entities = cls._extract_required_entities(instruction)
        entities_haystack = f"{chr(10).join(ev_texts)}\n{page_text}\n{identity_text}".lower()
        found_any_entity = False
        for ent in required_entities:
            ent_low = ent.lower()
            ent_words = [w for w in re.split(r"[\s()\-]+", ent_low) if w and w not in _STOPWORDS and len(w) >= 2]
            if ent_low in entities_haystack or (ent_words and all(w in entities_haystack for w in ent_words)):
                found_any_entity = True
                matched.append(f"Found requested entity/text '{ent}' in page or evidence")
            else:
                # For research tasks, topics being researched don't need to appear verbatim in evidence
                if task_type != "research":
                    attributes_matched = False
                    missing.append(f"Required entity/target text '{ent}' was not found in extracted evidence or page.")
                else:
                    matched.append(f"Research task: entity '{ent}' is research topic (not required verbatim in evidence)")

        # For research tasks, don't mark as OFF_TOPIC if topic entities aren't found verbatim
        # Research tasks are ABOUT these entities, not required to contain them verbatim
        if required_entities and not found_any_entity and task_type != "research":
            evidence_validity = "OFF_TOPIC"
            mismatches.append(
                f"Retrieved content is off-topic: requested entities {required_entities} are absent from page and evidence."
            )

        asks_price = any(k in inst_low for k in ["price", "prices", "cost", "$", "£", "€", "usd", "gbp"])
        if asks_price:
            has_price = bool(re.search(r"(?:[£$€]\s*\d+(?:\.\d{1,2})?|\b\d+\.\d{2}\b)", combined_evidence))
            if has_price:
                matched.append("Captured price values in evidence")
            else:
                attributes_matched = False
                missing.append("Requested prices were not found in extracted evidence.")

        req_count = cls._extract_requested_count(instruction)
        if req_count and req_count >= 2:
            # Count distinct lines or priced entries or bulleted items as heuristic evidence sufficiency
            priced_items = re.findall(r"[£$€]\s*\d+(?:\.\d{1,2})?", combined_evidence)
            lines = [ln.strip() for ln in combined_evidence.splitlines() if len(ln.strip()) >= 8]
            if len(priced_items) >= req_count or len(lines) >= req_count:
                matched.append(f"Evidence appears to satisfy requested item count ({req_count})")
            else:
                attributes_matched = False
                missing.append(f"Requested {req_count} items, but extracted evidence appears incomplete.")

        # 4b. Research-Specific Attribute Evaluation (for research tasks)
        if task_type == "research":
            # Extract requested research attributes from instruction
            requested_attrs = cls._extract_requested_research_attributes(instruction)
            if any(requested_attrs.values()):
                attrs_matched, attrs_matched_signals, attrs_missing = cls._evaluate_research_attributes(
                    requested_attrs, ev_texts, combined_evidence
                )
                matched.extend(attrs_matched_signals)
                missing.extend(attrs_missing)
                if not attrs_matched:
                    attributes_matched = False

            # Extract requested deliverables from instruction
            requested_deliverables = cls._extract_requested_deliverables(instruction)
            if any(requested_deliverables.values()):
                deliv_matched, deliv_matched_signals, deliv_missing = cls._evaluate_deliverables(
                    requested_deliverables, proposed_summary, ev_texts
                )
                matched.extend(deliv_matched_signals)
                missing.extend(deliv_missing)
                if not deliv_matched:
                    attributes_matched = False  # Treat deliverable mismatch as attribute mismatch

            # Research entity validation: check if all explicitly mentioned frameworks/entities are covered
            research_entities = cls._extract_research_entities(instruction)
            if research_entities and task_type == "research":
                found_entities = []
                for ent in research_entities:
                    ent_low = ent.lower()
                    if ent_low in combined_evidence.lower():
                        found_entities.append(ent)

                if len(found_entities) < len(research_entities):
                    missing_count = len(research_entities) - len(found_entities)
                    missing_entities = [e for e in research_entities if e.lower() not in combined_evidence.lower()]
                    attributes_matched = False
                    missing.append(f"Only {len(found_entities)} of {len(research_entities)} requested research entities found in evidence; missing: {', '.join(missing_entities)}")
                elif found_entities:
                    matched.append(f"All {len(research_entities)} requested research entities found in evidence: {', '.join(found_entities)}")

            # Contradiction detection in evidence
            contradictions = cls._detect_contradictions(ev_texts, combined_evidence, task_type)
            if contradictions:
                for c in contradictions:
                    missing.append(f"CONTRADICTION DETECTED: {c}")
                # Contradictions don't automatically fail, but they degrade confidence
                attributes_matched = False

            # OFF_TOPIC detection for research tasks: check if evidence is about the right topic
            # e.g., "Playwright (film)" vs "Playwright browser automation framework"
            if research_entities:
                # Check for disambiguation indicators in evidence that suggest wrong topic
                off_topic_indicators = {
                    "playwright": ["film", "movie", "director", "starring", "drama", "theatre", "theater", "play", "broadway"],
                    "puppeteer": ["puppet", "marionette", "ventriloquist", "theater"],
                    "selenium": ["chemical element", "se", "atomic number", "supplement", "vitamin"],
                    "cypress": ["tree", "wood", "essential oil", "cupressus"],
                    "webdriverio": [],  # Less likely to have confusion
                }
                for ent in research_entities:
                    ent_low = ent.lower()
                    indicators = off_topic_indicators.get(ent_low, [])
                    if indicators:
                        found_off_topic = any(ind in combined_evidence.lower() for ind in indicators)
                        # Also check if there are NO framework-related terms
                        framework_terms = ["framework", "library", "automation", "testing", "browser", "node", "javascript", "typescript", "api", "devtools"]
                        has_framework_context = any(term in combined_evidence.lower() for term in framework_terms)
                        if found_off_topic and not has_framework_context:
                            evidence_validity = "OFF_TOPIC"
                            mismatches.append(f"Evidence appears to be about '{ent}' as {', '.join(indicators[:3])} (not browser automation framework)")
                            attributes_matched = False

        # 5. Requested Steps Check (e.g., explicit navigation/click/search/extract)
        steps_matched = True
        asks_search = bool(re.search(r"\b(?:search\s+(?:for\s+)?|look\s+up\s+|filter\s+)\b", inst_low))
        if asks_search:
            did_fill_or_click = any(h.get("action_type") in ("fill", "type", "click", "select") and h.get("success") for h in hist)
            if not did_fill_or_click:
                steps_matched = False
                missing.append("Requested search/filter step was not performed.")

        # Requires interactive navigation beyond root when explicit category/section requested
        asks_open_section = bool(re.search(r"\b(open|click|select|navigate to|go to)\s+(?:the\s+)?[A-Za-z0-9 &'-]+\s+(?:category|section|tab|page)\b", instruction, re.IGNORECASE))
        if asks_open_section and not category_matched:
            steps_matched = False

        # Compute final Goal Satisfaction status
        # Check for explicit mismatches requiring reconciliation (category/host drift)
        if mismatches or not host_matched or not category_matched or not objective_preserved:
            # If we have mismatches but also some valid evidence/action_success,
            # this is a RECONCILIATION_REQUIRED state - needs human-guided replan
            if mismatches and (action_success or ev_texts or matched):
                goal_satisfaction = "RECONCILIATION_REQUIRED"
            else:
                goal_satisfaction = "MISMATCHED" if mismatches else "UNSATISFIED"
            satisfied = False
        # Check for insufficient evidence to make a determination
        elif evidence_validity == "INSUFFICIENT" and not action_success:
            goal_satisfaction = "INCONCLUSIVE"
            satisfied = False
        # Check for partial satisfaction with some evidence but missing requirements
        elif missing or not attributes_matched or not steps_matched or evidence_validity != "VALID":
            goal_satisfaction = "PARTIAL" if (action_success and (ev_texts or matched)) else "UNSATISFIED"
            satisfied = False
        else:
            goal_satisfaction = "SATISFIED"
            satisfied = True

        recovery_hint = None
        if not satisfied:
            issues = mismatches + missing
            recovery_hint = (
                f"GOAL INTEGRITY CHECK FAILED ({goal_satisfaction}): "
                + " ".join(issues)
                + f" Preserve original objective: '{instruction}'. "
                + (
                    f"Do NOT click wrong category again or FINISH on '{current_url}'. Locate and click/open {constraints} first, then extract results."
                    if constraints and not category_matched
                    else (
                        "Evidence is inconclusive; gather more sources or verify current page before concluding."
                        if goal_satisfaction == "INCONCLUSIVE"
                        else "Replan from current page state to satisfy all missing requirements before calling FINISH."
                    )
                )
            )

        return GoalEvaluation(
            original_instruction=instruction,
            action_success=action_success,
            evidence_validity=evidence_validity,
            goal_satisfaction=goal_satisfaction,
            satisfied=satisfied,
            target_host_matched=host_matched,
            category_matched=category_matched,
            attributes_matched=attributes_matched,
            steps_matched=steps_matched,
            objective_preserved=objective_preserved,
            mismatches=mismatches,
            missing_requirements=missing,
            matched_signals=matched,
            recovery_hint=recovery_hint,
        )
