from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import random
import re
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Tuple, Callable, Awaitable
from urllib.parse import quote_plus, urlparse, parse_qs
from pydantic import BaseModel

from backend.execution.primitives import BrowserPrimitives
from backend.execution.browser import BrowserManager
from backend.safety.security import SecurityGuard
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

SEARCH_ENGINE_DOMAINS = {
    "google.com", "www.google.com", "bing.com", "www.bing.com",
    "duckduckgo.com", "html.duckduckgo.com", "lite.duckduckgo.com",
    "yahoo.com", "search.yahoo.com", "microsoft.com", "www.microsoft.com",
    "msn.com", "www.msn.com",
}

NON_CONTENT_PATHS = {
    "/", "/search", "/preferences", "/advanced_search", "/settings",
    "/privacy", "/terms", "/help", "/feedback", "/about", "/intl",
}


class SearchProviderConfig(BaseModel):
    name: str
    display_name: str
    url_template: str


DEFAULT_PROVIDERS = [
    SearchProviderConfig(
        name="bing",
        display_name="Bing Search",
        url_template="https://www.bing.com/search?q={query}",
    ),
    SearchProviderConfig(
        name="duckduckgo",
        display_name="DuckDuckGo",
        url_template="https://html.duckduckgo.com/html/?q={query}",
    ),
]


def clean_research_query(instruction: str) -> str:
    """
    Extracts the core subject matter from a research request by stripping
    procedural instructions and quantifiers.
    Example: 'Research about AI using three different websites.' -> 'AI'
    """
    text = (instruction or "").strip()
    if not text:
        return ""

    # 1. Quoted query if provided: e.g. Research about "artificial intelligence"
    m_quote = re.search(r"['\"]([^'\"]{2,80})['\"]", text)
    if m_quote:
        return m_quote.group(1).strip()

    cleaned = text
    # Suffixes: procedural report/summary or multi-source phrasing
    patterns_suffix = [
        r"\s+and\s+(?:summarize|extract|compare|report|give\s+a\s+summary|provide\s+a\s+summary).*$",
        r"\s+(?:using|from|across|on|in)\s+(?:three|two|four|five|\d{1,2})\s+(?:different|distinct|separate|independent)?\s*(?:websites?|sources?|web\s+pages?|sites?).*$",
        r"\s+(?:using|from|across)\s+(?:multiple|several|different)\s+(?:websites?|sources?|sites?).*$",
        r"\s+(?:using|via)\s+(?:three|two|four|five|\d{1,2})\s+(?:sources?|websites?).*$",
        # Also strip trailing deliverable requirements
        r"\s+(?:provide|generate|create|output|produce|give)\s+(?:a\s+)?(?:structured\s+)?(?:comparison\s+table|excel\s+workbook|markdown\s+report|csv|json|pdf|html|spreadsheet|deliverable).*$",
    ]
    for pat in patterns_suffix:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE).strip()

    is_wikipedia = bool(re.search(r"\bwikipedia\b", text, re.IGNORECASE))
    is_docs = bool(re.search(r"\b(?:documentation|docs)\b", text, re.IGNORECASE))
    is_official = bool(re.search(r"\bofficial\b", text, re.IGNORECASE))

    # Strip procedural prefixes - extended to handle "Research five frameworks", "Research AI", etc.
    # Match: Research [number] [topic], Research [topic], Research about/on/into [topic], etc.
    prefix_pat = r"^(?:please\s+)?(?:can\s+you\s+)?(?:go\s+and\s+)?(?:conduct\s+)?(?:find|search|look\s+up|get|locate|show|research(?:\s+(?:about|on|into))?|investigate)\s+(?:me\s+)?(?:the\s+)?(?:official\s+)?(?:wikipedia\s+page\s+(?:for|of)?|wikipedia\s+(?:page\s+)?(?:for|of)?|webpage\s+(?:for|of)?|website\s+(?:for|of)?|page\s+(?:for|of)?|documentation\s+(?:for|of)?|docs\s+(?:for|of)?|portal\s+(?:for|of)?|info(?:rmation)?\s+(?:about|on|for|of)?|(?:for|of|about)\s+)?(?:\d+\s+)?(?:one|two|three|four|five|six|seven|eight|nine|ten\s+)?"
    cleaned = re.sub(prefix_pat, "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^(?:the|a|an)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = cleaned.strip(" .!?,:;")

    if is_wikipedia and "wikipedia" not in cleaned.lower():
        cleaned = f"{cleaned} Wikipedia"
    elif is_docs and "doc" not in cleaned.lower():
        cleaned = f"{cleaned} official documentation"
    elif is_official and "official" not in cleaned.lower() and "website" not in cleaned.lower() and "wikipedia" not in cleaned.lower():
        cleaned = f"{cleaned} official website"

    # If cleaning left it too empty or stripped everything, take core terms
    if len(cleaned) < 2:
        words = [w for w in instruction.split() if w.lower() not in {"research", "about", "using", "three", "different", "websites", "website", "find", "the", "a", "an", "five", "provide", "structured", "comparison", "table", "excel", "workbook", "markdown", "report", "with", "citations"}]
        cleaned = " ".join(words[:6]) if words else instruction

    return cleaned


def extract_requested_source_count(instruction: str) -> int:
    """Extracts the number of requested distinct sources/websites from the instruction. Defaults to 1."""
    low = (instruction or "").lower()
    word_map = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    }
    # First try explicit patterns like "five websites", "five sources", etc.
    source_types = r"(?:websites?|sources?|sites?|frameworks?|tools?|libraries?|platforms?|products?|options?|alternatives?|frameworks?|solutions?)"
    m = re.search(rf"\b(\d{{1,2}})\s+(?:different|distinct|separate|independent)?\s*{source_types}\b", low)
    if m:
        return max(1, min(10, int(m.group(1))))

    for word, val in word_map.items():
        if re.search(rf"\b{word}\s+(?:different|distinct|separate|independent)?\s*{source_types}\b", low):
            return val

    if re.search(rf"\b(?:multiple|several)\s+(?:different|distinct|separate|independent)?\s*{source_types}\b", low):
        return 3

    # Fallback: check if any number word AND any source type word both appear in the instruction
    # This handles cases like "Research five ... frameworks" where they're not adjacent
    # Find the number word closest to a source type word to avoid matching unrelated numbers
    source_type_words = [
        "website", "websites", "source", "sources", "site", "sites",
        "framework", "frameworks", "tool", "tools", "library", "libraries",
        "platform", "platforms", "product", "products", "option", "options",
        "alternative", "alternatives", "solution", "solutions",
    ]

    has_source_type = any(st in low for st in source_type_words)
    if not has_source_type:
        # Additional fallback: count distinct known frameworks/tools explicitly listed by name
        # This handles "Compare Playwright, Puppeteer, Selenium, Cypress, and WebdriverIO"
        known_frameworks = [
            "playwright", "puppeteer", "selenium", "cypress", "webdriverio",
            "chromium", "firefox", "webkit", "edge", "safari",
        ]
        found_frameworks = [fw for fw in known_frameworks if fw in low]
        if len(found_frameworks) >= 2:
            return min(len(found_frameworks), 10)
        return 1

    # Find positions of all number words and source type words
    number_positions = []
    for word, val in word_map.items():
        # Find all occurrences of this number word
        start = 0
        while True:
            idx = low.find(f" {word} ", start)
            if idx == -1:
                break
            number_positions.append((idx, word, val))
            start = idx + 1

    source_positions = []
    for st in source_type_words:
        start = 0
        while True:
            idx = low.find(st, start)
            if idx == -1:
                break
            source_positions.append(idx)
            start = idx + 1

    if not number_positions or not source_positions:
        return 1

    # Find the number word with minimum distance to any source type word
    best_val = 1
    best_dist = float('inf')
    for num_idx, word, val in number_positions:
        for src_idx in source_positions:
            dist = abs(num_idx - src_idx)
            if dist < best_dist:
                best_dist = dist
                best_val = val

    return best_val


def is_search_engine_url(url: str) -> bool:
    """Detects whether a URL belongs to a search engine or non-content results page."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in SEARCH_ENGINE_DOMAINS):
            return True
        return False
    except Exception:
        return False


def decode_search_result_url(href: str) -> str:
    """Decodes provider redirect wrappers like Bing &u=a1... or Google /url?q=..."""
    if not href:
        return ""
    try:
        parsed = urlparse(href)
        # Bing redirect decode
        if "bing.com/ck/a" in href:
            qs = parse_qs(parsed.query)
            u_param = qs.get("u", [""])[0]
            if u_param.startswith("a1"):
                raw_b64 = u_param[2:]
                padded = raw_b64 + "=" * ((4 - len(raw_b64) % 4) % 4)
                decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
                if decoded.startswith(("http://", "https://")):
                    return decoded
        # Google redirect decode: /url?q=https://...
        if "/url" in parsed.path:
            qs = parse_qs(parsed.query)
            q_param = qs.get("q", [""])[0]
            if q_param.startswith(("http://", "https://")):
                return q_param
        # DuckDuckGo redirect decode: //duckduckgo.com/l/?uddg=https%3A%2F%2F...
        if "/l/" in parsed.path:
            qs = parse_qs(parsed.query)
            uddg = qs.get("uddg", [""])[0]
            if uddg.startswith(("http://", "https://")):
                return uddg
    except Exception:
        pass
    return href


class SearchProviderManager:
    """
    Manages search provider selection, explicit HTTP 429 detection,
    exponential backoff with jitter, provider fallback switching, and
    organic result link extraction.
    """

    _provider_cooldown: Dict[str, float] = {}
    _circuit_failures: Dict[str, int] = {}
    _query_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _daily_usage: Dict[str, int] = {}
    _provider_daily_usage: Dict[str, Dict[str, int]] = {}
    _task_usage: Dict[str, int] = {}
    _cache_hits: int = 0
    _active_provider: str = "exa"
    _cache_loaded: bool = False

    @classmethod
    def _cache_file(cls):
        from backend.core.config import TEMP_DIR
        return TEMP_DIR / "search_cache_state.json"

    @classmethod
    def _load_persistent_state(cls):
        if cls._cache_loaded:
            return
        cls._cache_loaded = True
        try:
            cf = cls._cache_file()
            if cf.exists():
                import time as _t
                data = json.loads(cf.read_text(encoding="utf-8"))
                now_wall = _t.time()
                for k, v in (data.get("cache") or {}).items():
                    if isinstance(v, dict) and v.get("wall_ts") and (now_wall - float(v["wall_ts"])) < 3600.0:
                        cls._query_cache[k] = (_t.monotonic(), v["result"])
                cls._daily_usage = dict(data.get("daily_usage") or {})
                cls._provider_daily_usage = dict(data.get("provider_daily_usage") or {})
                cls._cache_hits = int(data.get("cache_hits") or 0)
        except Exception:
            pass

    @classmethod
    def _save_persistent_state(cls):
        try:
            import time as _t
            cf = cls._cache_file()
            now_wall = _t.time()
            # Keep bounded recent 80 cached queries
            items = list(cls._query_cache.items())[-80:]
            payload = {
                "cache": {k: {"wall_ts": now_wall, "result": v[1]} for k, v in items},
                "daily_usage": cls._daily_usage,
                "provider_daily_usage": cls._provider_daily_usage,
                "cache_hits": cls._cache_hits,
            }
            cf.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def get_usage_stats(cls) -> Dict[str, Any]:
        cls._load_persistent_state()
        import time as _t
        from datetime import date as _date
        from backend.core.config import settings
        today = _date.today().isoformat()
        now = _t.monotonic()
        p_today = cls._provider_daily_usage.get(today, {})
        exa_used = int(p_today.get("exa", 0))
        tav_used = int(p_today.get("tavily", 0))
        exa_rem = max(0.0, settings.exa_configured_credits - float(exa_used))
        tav_rem = max(0.0, settings.tavily_configured_credits - float(tav_used))
        reserve_exa = settings.exa_configured_credits * (settings.exhibition_credit_reserve_pct / 100.0)
        reserve_tav = settings.tavily_configured_credits * (settings.exhibition_credit_reserve_pct / 100.0)
        return {
            "exa_configured": bool((settings.exa_api_key or "").strip()),
            "tavily_configured": bool((settings.tavily_api_key or "").strip()),
            "requests_today": int(cls._daily_usage.get(today, 0)),
            "exa_requests_today": exa_used,
            "tavily_requests_today": tav_used,
            "cache_hits": cls._cache_hits,
            "estimated_credits_consumed": exa_used + tav_used,
            "exa_search_mode": "fast",
            "exa_estimated_usd": round(exa_used * 0.005, 4),
            "exa_estimated_remaining": round(exa_rem, 1),
            "tavily_estimated_remaining": round(tav_rem, 1),
            "exhibition_reserve_credits": {"exa": round(reserve_exa, 1), "tavily": round(reserve_tav, 1)},
            "exhibition_mode": settings.exhibition_mode,
            "daily_limit": settings.search_global_daily_limit,
            "per_task_limit": settings.search_max_calls_per_task,
            "active_provider": cls._active_provider,
            "cooldowns": {
                p: round(max(0.0, ts - now), 1)
                for p, ts in cls._provider_cooldown.items()
                if ts > now
            },
        }

    def __init__(self, providers: Optional[List[SearchProviderConfig]] = None):
        self.providers = list(providers or DEFAULT_PROVIDERS)

    @staticmethod
    def _rank_discovered_items(
        items: List[Dict[str, str]],
        clean_q: str,
        desired_count: int,
    ) -> List[Dict[str, str]]:
        """Score, filter irrelevant/blocked/dictionary domains, and deduplicate by root domain."""
        bad_domains = {
            "thesaurus.com", "dictionary.com", "merriam-webster.com", "definitions.net",
            "vocabulary.com", "wordhippo.com", "wiktionary.org", "etymonline.com",
            "oxfordlearnersdictionaries.com", "collinsdictionary.com", "dictionary.cambridge.org",
            "three.co.uk", "facebook.com", "instagram.com", "pinterest.com", "linkedin.com",
        }
        bad_paths = ("/login", "/signin", "/sign-in", "/signup", "/register", "/privacy", "/terms", "/author/", "/authors/", "/profile/", "/user/")
        q_tokens = [
            t for t in re.findall(r"[a-z0-9]{2,}", clean_q.lower())
            if t not in {
                "the", "and", "for", "with", "based", "what", "are", "from", "into", "about",
                "using", "find", "latest", "current", "official", "documentation", "docs",
                "three", "five", "best", "top", "free", "beginner", "beginners", "under",
            }
        ]
        prefer_official = any(k in clean_q.lower() for k in ("official", "documentation", "docs"))
        prefer_release = any(k in clean_q.lower() for k in ("latest", "version", "release", "lts"))
        weather_loc = None
        m_w = re.match(r"^weather\s+([a-z0-9-]{3,})", clean_q.lower())
        if m_w:
            weather_loc = m_w.group(1)

        scored: List[Tuple[int, Dict[str, str]]] = []
        seen_urls = set()
        for it in items:
            u = str(it.get("url") or "").strip()
            if not u.startswith(("http://", "https://")) or u in seen_urls:
                continue
            if is_search_engine_url(u):
                continue
            low_u = u.lower()
            if any(bp in low_u for bp in bad_paths):
                continue
            if "online-compiler" in low_u and "compiler" not in clean_q.lower():
                continue
            parsed = urlparse(u)
            host = (parsed.hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            if any(host == bd or host.endswith("." + bd) for bd in bad_domains):
                continue
            safe, _, _ = SecurityGuard.validate_navigation_url(u)
            if not safe:
                continue

            txt = str(it.get("title") or it.get("text") or "").strip()
            desc = str(it.get("description") or it.get("snippet") or "").strip()
            hay = f"{u} {txt} {desc}".lower()
            if weather_loc and weather_loc not in hay:
                continue
            if q_tokens and not any(tok in hay for tok in q_tokens):
                continue

            score = sum(12 for tok in q_tokens if tok in hay)
            path_u = (parsed.path or "").lower()
            if prefer_official or prefer_release:
                if any(tok in host for tok in q_tokens):
                    score += 40
                if any(d in host or d in path_u for d in ("docs.", "/docs", "/learn", "/documentation", "/reference", "readthedocs", "/downloads", "/releases")):
                    score += 25
                if host.endswith((".dev", ".org", ".io")):
                    score += 10
                if "wikipedia.org" in host or "w3schools.com" in host or "geeksforgeeks.org" in host:
                    score -= 18
            if it.get("published_date"):
                score += 4
            # Intelligent authoritative source scoring (entity/course/official pages over generic blogs)
            if any(k in clean_q.lower() for k in ("course", "courses", "learn", "tutorial", "mooc", "bootcamp")):
                if any(ed in host for ed in (
                    "coursera.org", "edx.org", "kaggle.com", "fast.ai", "deeplearning.ai",
                    "developers.google.com", "skills.google", "cloudskillsboost.google",
                    "udacity.com", "harvard.edu", "stanford.edu", "mit.edu", "huggingface.co",
                    "freecodecamp.org", "microsoft.com", "ibm.com",
                )):
                    score += 35
                if any(p in path_u for p in ("/learn/", "/course/", "/courses/", "/specializations/")):
                    score += 20
                if any(bl in host for bl in ("dev.to", "medium.com", "towardsdatascience.com", "analyticsvidhya.com", "kdnuggets.com")):
                    score -= 20
            if any(k in clean_q.lower() for k in ("buy", "price", "inr", "india", "₹", "laptop", "smartphone", "phone", "headphone", "shoe", "t-shirt", "refrigerator", "backpack", "bag")):
                in_shop_q = any(k in clean_q.lower() for k in ("india", "inr", "₹", "rs"))
                if in_shop_q and any(sh in host for sh in (
                    "amazon.in", "flipkart.com", "croma.com", "reliancedigital.com", "vijaysales.com",
                    "myntra.com", "ajio.com", "tatacliq.com", "nykaa.com", "apple.com", "samsung.com",
                    "oneplus.in", "mi.com", "realme.com", "boat-lifestyle.com", "decathlon.in",
                    "wildcraft.com", "lenovo.com", "hp.com", "dell.com", "asus.com", "store.",
                )):
                    score += 45
                if any(p in path_u for p in ("/dp/", "/p/", "/product/", "/ip/", "/buy/")):
                    score += 25
                if any(sp in low_u for sp in ("/s?k=", "/s?", "/q/", "/search?", "/search/")):
                    score -= 55
                if any(np_h in host for np_h in (
                    "youtube.com", "youtu.be", "timesofindia.indiatimes.com", "indiatimes.com", "ndtv.com", "news18.com",
                    "livemint.com", "hindustantimes.com", "indianexpress.com", "forbes.com",
                    "91mobiles.com", "mysmartprice.com", "gadgets360.com", "techradar.com", "tomsguide.com",
                    "digit.in", "smartprix.com", "beebom.com", "geekman.in", "pricekeeda.com", "bestbuysindia.com",
                )) or any(p in path_u for p in ("/news/", "/tech/", "/blog/", "/article/", "/category/", "/categories/", "/tag/", "/best-", "/top-")):
                    score -= 45
                if in_shop_q and (any(us in host for us in ("bestbuy.com", "walmart.com", "target.com", "newegg.com")) or host == "amazon.com"):
                    score -= 45
            seen_urls.add(u)
            scored.append((score, {"url": u, "title": txt or u, "description": desc[:600], "snippet": desc[:600]}))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        ranked = [pair[1] for pair in scored]
        distinct_urls = SearchProviderManager._select_distinct_domain_urls([r["url"] for r in ranked], desired_count)
        by_url = {r["url"]: r for r in ranked}
        return [by_url[u] for u in distinct_urls if u in by_url]

    async def _search_api_provider(
        self,
        provider_name: str,
        clean_q: str,
        desired_count: int,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Call Exa or Tavily REST APIs securely with budget, cooldown, and circuit-breaker controls."""
        import time as _time
        from datetime import date as _date
        import httpx
        from backend.core.config import settings

        now = _time.monotonic()
        if now < SearchProviderManager._provider_cooldown.get(provider_name, 0.0):
            return {"success": False, "error": f"{provider_name} in cooldown", "discovered_urls": []}
        if SearchProviderManager._circuit_failures.get(provider_name, 0) >= 3:
            return {"success": False, "error": f"{provider_name} circuit breaker open", "discovered_urls": []}

        today = _date.today().isoformat()
        daily_cnt = SearchProviderManager._daily_usage.get(today, 0)
        if daily_cnt >= settings.search_global_daily_limit:
            return {"success": False, "error": "Global daily search API quota limit reached", "discovered_urls": []}
        if task_id:
            t_cnt = SearchProviderManager._task_usage.get(task_id, 0)
            if t_cnt >= settings.search_max_calls_per_task:
                return {"success": False, "error": "Per-task search API budget reached", "discovered_urls": []}

        # Exhibition credit reserve check (protect >= 50% credits when not in exhibition_mode)
        p_today = SearchProviderManager._provider_daily_usage.get(today, {})
        if not settings.exhibition_mode:
            if provider_name == "exa":
                rem = settings.exa_configured_credits - float(p_today.get("exa", 0))
                if rem <= settings.exa_configured_credits * (settings.exhibition_credit_reserve_pct / 100.0):
                    return {"success": False, "error": "Exa exhibition credit reserve reached", "discovered_urls": []}
            elif provider_name == "tavily":
                rem = settings.tavily_configured_credits - float(p_today.get("tavily", 0))
                if rem <= settings.tavily_configured_credits * (settings.exhibition_credit_reserve_pct / 100.0):
                    return {"success": False, "error": "Tavily exhibition credit reserve reached", "discovered_urls": []}

        num_res = min(max(desired_count * 2, 5), 10)
        try:
            if provider_name == "exa":
                api_key = (settings.exa_api_key or "").strip()
                if not api_key:
                    return {"success": False, "error": "EXA_API_KEY not configured", "discovered_urls": []}
                is_shop_q = ("buy" in clean_q.lower() and "price" in clean_q.lower())
                exa_payload: Dict[str, Any] = {"query": clean_q, "numResults": num_res, "type": "fast"}
                if is_shop_q:
                    exa_payload["contents"] = {"text": {"maxCharacters": 800}}
                async with httpx.AsyncClient(timeout=10.0) as hc:
                    resp = await hc.post(
                        "https://api.exa.ai/search",
                        headers={"x-api-key": api_key, "Content-Type": "application/json"},
                        json=exa_payload,
                    )
                    if resp.status_code == 400:
                        exa_payload["type"] = "auto"
                        exa_payload.pop("contents", None)
                        resp = await hc.post(
                            "https://api.exa.ai/search",
                            headers={"x-api-key": api_key, "Content-Type": "application/json"},
                            json=exa_payload,
                        )
                if resp.status_code in (401, 402, 403, 429) or resp.status_code >= 500:
                    cd = 600.0 if resp.status_code in (401, 402, 403) else 60.0
                    SearchProviderManager._provider_cooldown[provider_name] = now + cd
                    SearchProviderManager._circuit_failures[provider_name] = SearchProviderManager._circuit_failures.get(provider_name, 0) + 1
                    return {"success": False, "error": f"Exa API HTTP {resp.status_code}", "discovered_urls": []}
                resp.raise_for_status()
                raw_results = resp.json().get("results") or []
                raw_items = [
                    {
                        "url": r.get("url", ""),
                        "title": r.get("title", ""),
                        "description": r.get("text", "") or "",
                        "published_date": r.get("publishedDate", ""),
                    }
                    for r in raw_results if isinstance(r, dict)
                ]
            elif provider_name == "tavily":
                api_key = (settings.tavily_api_key or "").strip()
                if not api_key:
                    return {"success": False, "error": "TAVILY_API_KEY not configured", "discovered_urls": []}
                tav_payload: Dict[str, Any] = {
                    "api_key": api_key,
                    "query": clean_q,
                    "search_depth": "basic",
                    "max_results": num_res,
                    "include_answer": False,
                }
                if "buy" in clean_q.lower() and "price" in clean_q.lower():
                    tav_payload["exclude_domains"] = [
                        "youtube.com", "livemint.com", "indiatimes.com", "timesofindia.indiatimes.com",
                        "hindustantimes.com", "indianexpress.com", "forbes.com", "techradar.com",
                        "tomsguide.com", "ndtv.com", "91mobiles.com", "mysmartprice.com", "gadgets360.com",
                    ]
                async with httpx.AsyncClient(timeout=10.0) as hc:
                    resp = await hc.post(
                        "https://api.tavily.com/search",
                        headers={"Content-Type": "application/json"},
                        json=tav_payload,
                    )
                if resp.status_code in (401, 402, 403, 429) or resp.status_code >= 500:
                    cd = 600.0 if resp.status_code in (401, 402, 403) else 60.0
                    SearchProviderManager._provider_cooldown[provider_name] = now + cd
                    SearchProviderManager._circuit_failures[provider_name] = SearchProviderManager._circuit_failures.get(provider_name, 0) + 1
                    return {"success": False, "error": f"Tavily API HTTP {resp.status_code}", "discovered_urls": []}
                resp.raise_for_status()
                raw_results = resp.json().get("results") or []
                raw_items = [
                    {
                        "url": r.get("url", ""),
                        "title": r.get("title", ""),
                        "description": r.get("content", "") or "",
                    }
                    for r in raw_results if isinstance(r, dict)
                ]
            else:
                return {"success": False, "error": f"Unknown API provider: {provider_name}", "discovered_urls": []}

            SearchProviderManager._daily_usage[today] = daily_cnt + 1
            SearchProviderManager._provider_daily_usage.setdefault(today, {})
            SearchProviderManager._provider_daily_usage[today][provider_name] = (
                SearchProviderManager._provider_daily_usage[today].get(provider_name, 0) + 1
            )
            SearchProviderManager._active_provider = provider_name
            if task_id:
                SearchProviderManager._task_usage[task_id] = SearchProviderManager._task_usage.get(task_id, 0) + 1
            SearchProviderManager._circuit_failures[provider_name] = 0
            SearchProviderManager._save_persistent_state()

            ranked = self._rank_discovered_items(raw_items, clean_q, desired_count)
            if not ranked:
                return {"success": False, "error": f"{provider_name} returned no relevant URLs", "discovered_urls": []}
            return {
                "success": True,
                "provider": provider_name,
                "display_name": "Exa Search" if provider_name == "exa" else "Tavily Search",
                "search_url": f"https://api.{provider_name}.ai/search" if provider_name == "exa" else "https://api.tavily.com/search",
                "discovered_urls": [r["url"] for r in ranked],
                "discovered_items": ranked,
                "error": None,
                "blocked": False,
            }
        except Exception as exc:
            SearchProviderManager._circuit_failures[provider_name] = SearchProviderManager._circuit_failures.get(provider_name, 0) + 1
            return {"success": False, "error": f"{provider_name} request error: {type(exc).__name__}", "discovered_urls": []}

    async def search_and_discover_sources(
        self,
        page: Any,
        query: str,
        desired_count: int = 3,
        emit_fn: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
        task_id: Optional[str] = None,
        prefer_provider: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes search with multi-provider fallback (Exa -> Tavily -> Browser -> Wikipedia).
        """
        clean_q = query.strip()
        if not clean_q:
            return {
                "success": False,
                "blocked": False,
                "error": "Empty search query",
                "discovered_urls": [],
            }

        import time as _time
        from backend.core.config import settings
        SearchProviderManager._load_persistent_state()
        cache_key = f"v2::{prefer_provider or 'any'}::{re.sub(r'\\s+', ' ', clean_q.lower())}::{desired_count}"
        cached = SearchProviderManager._query_cache.get(cache_key)
        if cached and (_time.monotonic() - cached[0]) < settings.search_cache_ttl_s:
            SearchProviderManager._cache_hits += 1
            SearchProviderManager._save_persistent_state()
            return dict(cached[1])

        # Fast live weather source check (wttr.in) when query is weather-focused
        m_weather = re.match(r"^(?:weather\s+([A-Za-z][A-Za-z\s-]{1,30})|([A-Za-z][A-Za-z\s-]{1,30})\s+weather)$", clean_q.strip(), flags=re.IGNORECASE)
        if m_weather:
            loc_raw = (m_weather.group(1) or m_weather.group(2) or "").strip()
            loc_slug = quote_plus(loc_raw)
            fmt_url = f"https://wttr.in/{loc_slug}?format=%l:+%C,+Temperature:+%t,+Feels+like:+%f,+Humidity:+%h,+Wind:+%w,+Precipitation:+%p"
            try:
                import httpx
                async with httpx.AsyncClient(timeout=4.0, headers={"User-Agent": "curl/8.0"}) as hc:
                    wr = await hc.get(fmt_url)
                    if wr.status_code == 200 and wr.text.strip() and "unknown location" not in wr.text.lower():
                        res_w = {
                            "success": True,
                            "provider": "wttr_in",
                            "display_name": "wttr.in Live Weather",
                            "search_url": f"https://wttr.in/{loc_slug}",
                            "discovered_urls": [fmt_url],
                            "error": None,
                            "blocked": False,
                        }
                        SearchProviderManager._query_cache[cache_key] = (_time.monotonic(), res_w)
                        return res_w
            except Exception:
                pass

        # Primary & Secondary API Discovery: Exa -> Tavily (or Tavily -> Exa for recovery/current info)
        api_order = ["tavily", "exa"] if prefer_provider == "tavily" else ["exa", "tavily"]
        last_error = None
        tried_providers: List[str] = []
        merged_items: List[Dict[str, Any]] = []
        merged_urls: List[str] = []
        seen_api_urls: set = set()
        selected_res: Optional[Dict[str, Any]] = None

        for api_prov in api_order:
            tried_providers.append(api_prov)
            api_res = await self._search_api_provider(api_prov, clean_q, desired_count, task_id=task_id)
            if api_res.get("success") and api_res.get("discovered_urls"):
                for it in (api_res.get("discovered_items") or []):
                    u = it.get("url")
                    if u and u not in seen_api_urls:
                        seen_api_urls.add(u)
                        merged_items.append(it)
                        merged_urls.append(u)
                for u in (api_res.get("discovered_urls") or []):
                    if u and u not in seen_api_urls:
                        seen_api_urls.add(u)
                        merged_urls.append(u)
                if selected_res is None:
                    selected_res = dict(api_res)
                # When prefer_provider is explicitly set (quality-driven fallback), don't stop before trying it;
                # otherwise stop early only if primary already returned >= min_target candidates.
                min_target = max(1, min(int(desired_count or 3), 5))
                if prefer_provider == api_prov or (prefer_provider is None and len(merged_urls) >= min_target):
                    break
            else:
                last_error = api_res.get("error") or last_error

        if selected_res and merged_urls:
            selected_res["discovered_urls"] = merged_urls[: max(desired_count, 5)]
            selected_res["discovered_items"] = merged_items[: max(desired_count, 5)]
            if emit_fn:
                await emit_fn("research.provider_selected", {
                    "provider": selected_res.get("provider"),
                    "display_name": selected_res.get("display_name"),
                    "count": len(selected_res["discovered_urls"]),
                })
            SearchProviderManager._query_cache[cache_key] = (_time.monotonic(), selected_res)
            SearchProviderManager._save_persistent_state()
            return selected_res

        attempt = 0

        for idx, provider in enumerate(self.providers):
            if _time.monotonic() < SearchProviderManager._provider_cooldown.get(provider.name, 0.0):
                last_error = f"{provider.display_name} temporarily skipped (cooldown after block)."
                continue
            attempt += 1
            tried_providers.append(provider.name)
            search_url = provider.url_template.format(query=quote_plus(clean_q))

            if emit_fn:
                await emit_fn("research.provider_navigating", {
                    "provider": provider.name,
                    "display_name": provider.display_name,
                    "search_url": search_url,
                    "query": clean_q,
                })

            try:
                per_prov_timeout = 5.0 if provider.name == "duckduckgo" else 9.0
                nav_res = await asyncio.wait_for(BrowserPrimitives.navigate(page, search_url), timeout=per_prov_timeout)
                status_code = nav_res.get("status_code")
                error_msg = str(nav_res.get("error") or "")
                page_url = getattr(page, "url", "") or ""
                page_title = ""
                try:
                    page_title = await page.title()
                except Exception:
                    pass

                # Explicit HTTP 429 & Rate Limit Detection
                is_429 = (
                    status_code == 429
                    or "429" in error_msg
                    or "too many requests" in error_msg.lower()
                    or "sorry/index" in page_url
                    or "automated query" in page_title.lower()
                    or (status_code == 403 and provider.name == "duckduckgo")
                )

                if is_429:
                    next_provider = self.providers[idx + 1] if idx + 1 < len(self.providers) else None
                    last_error = f"{provider.display_name} temporarily rate-limited this request (HTTP {status_code or 429})."
                    if status_code == 403 and provider.name == "duckduckgo":
                        SearchProviderManager._provider_cooldown[provider.name] = _time.monotonic() + 60.0
                        continue

                    if emit_fn:
                        await emit_fn("research.provider_fallback", {
                            "provider": provider.name,
                            "display_name": provider.display_name,
                            "error": "HTTP 429 (Rate Limited)",
                            "message": f"{provider.display_name} temporarily rate-limited this request (HTTP 429). Attempting another search provider.",
                            "next_provider": next_provider.display_name if next_provider else None,
                        })

                    # Bounded exponential backoff with jitter
                    backoff = min(2.0, 0.4 * (2 ** attempt)) + random.uniform(0.05, 0.20)
                    await asyncio.sleep(backoff)
                    continue

                if not nav_res.get("success"):
                    last_error = f"{provider.display_name} navigation failed: {error_msg}"
                    continue

                if provider.name == "bing" and hasattr(page, "wait_for_selector"):
                    try:
                        await page.wait_for_selector("li.b_algo h2 a", timeout=3500)
                    except Exception:
                        pass

                # Search page loaded successfully! Extract organic result links + relevance metadata
                discovered_items = await self.extract_organic_items(page, provider.name, limit=desired_count * 4)
                q_tokens = [
                    t for t in re.findall(r"[a-z0-9]{3,}", clean_q.lower())
                    if t not in {"the", "and", "for", "with", "based", "what", "are", "from", "into", "about", "using", "find", "latest", "current", "official", "documentation", "docs"}
                ]
                prefer_official = any(k in clean_q.lower() for k in ("official", "documentation", "docs"))
                prefer_release = any(k in clean_q.lower() for k in ("latest", "version", "release"))
                weather_loc = None
                m_w = re.match(r"^weather\s+([a-z0-9-]{3,})", clean_q.lower())
                if m_w:
                    weather_loc = m_w.group(1)

                scored_items: List[Tuple[int, Dict[str, str]]] = []
                for item in discovered_items:
                    u = item["url"]
                    txt = item.get("text", "")
                    hay = f"{u} {txt}".lower()
                    if "online-compiler" in u.lower() and "compiler" not in clean_q.lower():
                        continue
                    if weather_loc and weather_loc not in hay:
                        continue
                    if q_tokens and not any(tok in hay for tok in q_tokens):
                        continue
                    parsed_u = urlparse(u)
                    host_u = (parsed_u.hostname or "").lower()
                    path_u = (parsed_u.path or "").lower()
                    score = sum(10 for tok in q_tokens if tok in hay)
                    if prefer_official or prefer_release:
                        if any(tok in host_u for tok in q_tokens):
                            score += 40
                        if any(d in host_u or d in path_u for d in ("docs.", "/docs", "/learn", "/documentation", "/reference", "readthedocs", "/downloads", "/releases")):
                            score += 25
                        if host_u.endswith((".dev", ".org", ".io")):
                            score += 10
                        if "wikipedia.org" in host_u or "w3schools.com" in host_u or "geeksforgeeks.org" in host_u:
                            score -= 20
                    scored_items.append((score, item))

                scored_items.sort(key=lambda pair: pair[0], reverse=True)
                relevant_items = [pair[1] for pair in scored_items]
                relevant_urls = [it["url"] for it in relevant_items]

                # Filter for distinct non-search domains
                distinct_sources = self._select_distinct_domain_urls(relevant_urls, desired_count, preferred_domains=[])

                if len(distinct_sources) >= 1:
                    item_by_url = {it["url"]: it for it in relevant_items}
                    return {
                        "success": True,
                        "provider": provider.name,
                        "display_name": provider.display_name,
                        "search_url": page.url or search_url,
                        "discovered_urls": distinct_sources,
                        "discovered_items": [
                            {"url": u, "title": item_by_url.get(u, {}).get("text", u), "description": ""}
                            for u in distinct_sources
                        ],
                        "error": None,
                        "blocked": False,
                    }
                else:
                    # Page loaded but no organic links could be extracted
                    last_error = f"{provider.display_name} returned no usable search result links."
                    continue

            except Exception as exc:
                last_error = f"{provider.display_name} error: {exc}"
                continue

        # Fast Wikipedia OpenSearch API fallback (with compliant User-Agent) when web search providers are blocked
        try:
            import httpx
            _wiki_stop = {
                "official", "documentation", "latest", "version", "versions", "release", "releases",
                "changes", "what", "summarize", "explain", "compare", "find", "top", "best", "good", "free",
                "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                "beginner", "friendly", "beginner-friendly",
            }
            wiki_tokens = [
                t for t in re.findall(r"[A-Za-z0-9-]{2,}", clean_q)
                if t.lower() not in _wiki_stop and not t.isdigit()
            ]
            wiki_q = " ".join(wiki_tokens[:4]) or clean_q
            wiki_tries = [wiki_q]
            if len(wiki_tokens) >= 2 and " ".join(wiki_tokens[:2]) not in wiki_tries:
                wiki_tries.append(" ".join(wiki_tokens[:2]))
            if len(wiki_tokens) >= 3 and " ".join(wiki_tokens[-2:]) not in wiki_tries:
                wiki_tries.append(" ".join(wiki_tokens[-2:]))
            if wiki_tokens and wiki_tokens[0] not in wiki_tries:
                wiki_tries.append(wiki_tokens[0])
            async with httpx.AsyncClient(
                timeout=4.0,
                headers={"User-Agent": "BennieResearchAgent/2.0 (https://github.com/bennie; contact@localhost)"},
            ) as hc:
                sr = await hc.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={"action": "query", "list": "search", "srsearch": wiki_q, "srlimit": str(max(desired_count, 5)), "format": "json"},
                )
                s_urls = []
                if sr.status_code == 200:
                    s_hits = ((sr.json().get("query") or {}).get("search") or [])
                    s_urls = [
                        f"https://en.wikipedia.org/wiki/{str(h['title']).replace(' ', '_')}"
                        for h in s_hits
                        if h.get("title") and "(disambiguation)" not in str(h["title"]).lower()
                    ]
                if s_urls and len(wiki_tokens) >= 2:
                    return {
                        "success": True,
                        "provider": "wikipedia_search",
                        "display_name": "Wikipedia Full-Text Search",
                        "search_url": str(sr.url),
                        "discovered_urls": s_urls[:desired_count],
                        "error": None,
                        "blocked": False,
                    }
                for wq_try in wiki_tries:
                    wr = await hc.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "opensearch", "search": wq_try, "limit": str(max(desired_count, 5)), "format": "json"},
                    )
                    if wr.status_code == 200:
                        wdata = wr.json()
                        wurls = [
                            u for u in (wdata[3] if isinstance(wdata, list) and len(wdata) > 3 else [])
                            if str(u).startswith("http") and "_(disambiguation)" not in str(u).lower()
                        ]
                        if wurls:
                            return {
                                "success": True,
                                "provider": "wikipedia_api",
                                "display_name": "Wikipedia OpenSearch",
                                "search_url": str(wr.url),
                                "discovered_urls": wurls[:desired_count],
                                "error": None,
                                "blocked": False,
                            }
                if s_urls:
                    return {
                        "success": True,
                        "provider": "wikipedia_search",
                        "display_name": "Wikipedia Full-Text Search",
                        "search_url": str(sr.url),
                        "discovered_urls": s_urls[:desired_count],
                        "error": None,
                        "blocked": False,
                    }
        except Exception:
            pass

        # All providers exhausted
        blocked_msg = "Research blocked: available search providers could not retrieve results. No sources were verified."
        suggestion = "Provide direct website URLs or check network connectivity."
        if emit_fn:
            await emit_fn("research.provider_blocked", {
                "message": blocked_msg,
                "suggestion": suggestion,
                "tried_providers": tried_providers,
                "last_error": last_error,
            })

        return {
            "success": False,
            "blocked": True,
            "error": blocked_msg,
            "suggestion": suggestion,
            "discovered_urls": [],
            "tried_providers": tried_providers,
        }

    @staticmethod
    async def extract_organic_items(page: Any, provider_name: str, limit: int = 10) -> List[Dict[str, str]]:
        """Extracts organic external links with link text from actual search result containers."""
        raw_items: List[Dict[str, str]] = []
        try:
            selectors = [
                "li.b_algo h2 a", ".b_algo a",  # Bing
                "a.result__a", "a.result__url", "a.result__snippet", ".result__body a", "a.result-link",  # DuckDuckGo
                "#search a[href]", ".g a[href]", "div[data-header-feature] a[href]",  # Google
            ]
            for sel in selectors:
                try:
                    found = await page.eval_on_selector_all(
                        sel,
                        "els => els.map(e => ({href: e.href || '', text: (e.innerText || e.textContent || '').trim()}))",
                    )
                    if found:
                        raw_items.extend(found)
                except Exception:
                    pass
        except Exception:
            pass

        DDG_OWN_DOMAINS = {
            "duck.ai", "spreadprivacy.com", "duckduckgo.com", "html.duckduckgo.com",
            "lite.duckduckgo.com", "duck.co", "app.apple.com", "apps.apple.com",
            "web.whatsapp.com", "play.google.com",
        }
        REFERENCE_DOMAINS = {
            "thesaurus.com", "dictionary.com", "merriam-webster.com", "definitions.net",
            "vocabulary.com", "wordhippo.com", "wiktionary.org", "etymonline.com",
            "oxfordlearnersdictionaries.com", "collinsdictionary.com", "dictionary.cambridge.org",
        }
        IRRELEVANT_PATH_TOKENS = ("/login", "/signin", "/sign-in", "/signup", "/register", "/privacy", "/terms")

        resolved: List[Dict[str, str]] = []
        seen_urls: set = set()
        for item in raw_items:
            href = item.get("href", "") if isinstance(item, dict) else str(item)
            txt = item.get("text", "") if isinstance(item, dict) else ""
            clean_href = decode_search_result_url(href)
            if not clean_href.startswith(("http://", "https://")):
                continue
            if is_search_engine_url(clean_href):
                continue
            low_href = clean_href.lower()
            if any(tok in low_href for tok in IRRELEVANT_PATH_TOKENS):
                continue
            try:
                parsed = urlparse(clean_href)
                host = (parsed.hostname or "").lower()
                if host.startswith("www."):
                    host = host[4:]
                if host in DDG_OWN_DOMAINS or host in REFERENCE_DOMAINS or host.startswith("accounts."):
                    continue
            except Exception:
                pass
            safe, _, _ = SecurityGuard.validate_navigation_url(clean_href)
            if safe and clean_href not in seen_urls:
                seen_urls.add(clean_href)
                resolved.append({"url": clean_href, "text": txt})
            if len(resolved) >= limit:
                break
        return resolved

    @staticmethod
    async def extract_organic_links(page: Any, provider_name: str, limit: int = 10) -> List[str]:
        """Extracts organic external links from the rendered search results page."""
        items = await SearchProviderManager.extract_organic_items(page, provider_name, limit=limit)
        return [it["url"] for it in items]

    @staticmethod
    def _select_distinct_domain_urls(
        urls: List[str], count: int, preferred_domains: Optional[List[str]] = None
    ) -> List[str]:
        """Selects URLs with distinct top-level domains, prioritizing preferred domains if specified."""
        selected: List[str] = []
        seen_domains = set()

        sorted_urls = list(urls)
        if preferred_domains:
            def _pref_rank(u: str) -> int:
                low = u.lower()
                for idx, p in enumerate(preferred_domains):
                    if p.lower() in low:
                        return idx
                return 999
            sorted_urls.sort(key=_pref_rank)

        for u in sorted_urls:
            try:
                parsed = urlparse(u)
                domain = (parsed.hostname or "").lower()
                # Extract root domain (e.g., wikipedia.org from en.wikipedia.org)
                parts = domain.split(".")
                root_domain = ".".join(parts[-2:]) if len(parts) >= 2 else domain
                if root_domain not in seen_domains:
                    seen_domains.add(root_domain)
                    selected.append(u)
                    if len(selected) >= count:
                        break
            except Exception:
                pass

        return selected

    @staticmethod
    def _compute_text_embedding_similarity(text1: str, text2: str) -> float:
        """
        Compute semantic similarity using a lightweight token-based approach.
        Falls back to token overlap / Jaccard if embeddings unavailable.
        """
        if not text1 or not text2:
            return 0.0

        # Normalize
        t1 = text1.lower().strip()
        t2 = text2.lower().strip()

        # Exact match
        if t1 == t2:
            return 1.0

        # Substring
        if t1 in t2 or t2 in t1:
            longer = max(len(t1), len(t2))
            shorter = min(len(t1), len(t2))
            return 0.7 + 0.3 * (shorter / longer)

        # Token-based Jaccard similarity
        tokens1 = set(t1.split())
        tokens2 = set(t2.split())

        if not tokens1 or not tokens2:
            return 0.0

        intersection = tokens1 & tokens2
        union = tokens1 | tokens2
        jaccard = len(intersection) / len(union) if union else 0.0

        # Boost for significant overlap
        if jaccard >= 0.5:
            return 0.5 + 0.4 * jaccard
        elif jaccard >= 0.3:
            return 0.3 + 0.3 * jaccard
        elif jaccard >= 0.1:
            return 0.1 + 0.2 * jaccard

        # Character-level Levenshtein-like ratio (difflib)
        import difflib
        ratio = difflib.SequenceMatcher(None, t1, t2).ratio()
        if ratio >= 0.6:
            return 0.1 + 0.2 * ratio

        return jaccard * 0.3

    @staticmethod
    async def _fetch_embedding_similarity(text1: str, text2: str) -> Optional[float]:
        """
        Attempt to fetch embedding similarity from a local embedding service.
        Returns None if unavailable, letting the caller fall back to token-based.
        """
        # Placeholder for embedding service integration
        # In production, this would call a local embedding model (e.g., sentence-transformers)
        # or an API endpoint
        return None

    @staticmethod
    def rank_links_by_intent(
        links: List[Dict[str, Any]],
        goal: str,
        page_context: str = "",
        top_k: int = 20,
        positive_nav_constraints: Optional[List[str]] = None,
        negative_nav_constraints: Optional[List[str]] = None,
    ) -> DiscoveredLinks:
        """
        Rank links by semantic relevance to the research goal.

        Uses embeddings (when available) + heuristics:
        - Semantic similarity between goal and link text/context
        - Heuristic boosts for: exact keyword matches, navigation indicators,
          content-rich anchors, non-generic links
        - Penalties for: generic anchors ("click here", "read more"),
          navigation chrome, social/media links

        Returns DiscoveredLinks with ranked RankedLink objects.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("rank_links_by_intent") as span:
            span.set_attribute("bennie.component", "research")
            span.set_attribute("bennie.research.goal", goal[:100])
            span.set_attribute("bennie.research.input_links", len(links))

            goal_lower = goal.lower().strip()
            goal_tokens = set(goal_lower.split())

            ranked = []

            for idx, link in enumerate(links):
                url = link.get("url", "")
                anchor = link.get("anchor_text", "") or link.get("text", "") or ""
                context = link.get("context_text", "") or link.get("surrounding_text", "") or ""
                source = link.get("source", "page_links")

                # Resolve relative URLs against page_context
                if url and not url.startswith(("http://", "https://")):
                    try:
                        from urllib.parse import urljoin
                        url = urljoin(page_context, url)
                    except Exception:
                        pass

                if not url or not url.startswith(("http://", "https://")):
                    continue

                # Compute semantic similarity scores
                anchor_sim = SearchProviderManager._compute_text_embedding_similarity(goal_lower, anchor.lower())
                context_sim = SearchProviderManager._compute_text_embedding_similarity(goal_lower, context.lower())

                # Combine: anchor text is more important than context
                semantic_score = 0.7 * anchor_sim + 0.3 * context_sim

                # Heuristic scoring
                heuristics = {}

                # 1. Keyword overlap boost
                anchor_tokens = set(anchor.lower().split())
                context_tokens = set(context.lower().split())
                all_link_tokens = anchor_tokens | context_tokens

                keyword_overlap = len(goal_tokens & all_link_tokens) / max(len(goal_tokens), 1)
                heuristics["keyword_overlap"] = keyword_overlap

                # 2. Exact phrase match boost
                if goal_lower in anchor.lower() or goal_lower in context.lower():
                    heuristics["exact_phrase_match"] = 1.0
                else:
                    heuristics["exact_phrase_match"] = 0.0

                # 3. Navigation indicator detection
                nav_indicators = ["next", "previous", "page", "more", "load", "view all", "show more", "continue"]
                is_navigation = any(ind in anchor.lower() for ind in nav_indicators)
                heuristics["is_navigation"] = 1.0 if is_navigation else 0.0

                # 4. Content richness (longer, descriptive anchors)
                anchor_len = len(anchor.split())
                heuristics["anchor_richness"] = min(1.0, anchor_len / 8.0)  # Normalize to ~8 words

                # 5. Generic anchor penalty
                generic_anchors = {"click here", "read more", "learn more", "here", "link", "more", "continue", "next", "previous"}
                is_generic = anchor.lower().strip() in generic_anchors
                heuristics["generic_penalty"] = -0.5 if is_generic else 0.0

                # 6. URL quality signals
                try:
                    parsed = urlparse(url)
                    path = parsed.path.lower()

                    # Boost for content-like paths
                    content_paths = ["/article", "/blog", "/post", "/news", "/guide", "/tutorial", "/docs", "/documentation"]
                    is_content_path = any(p in path for p in content_paths)
                    heuristics["content_path"] = 1.0 if is_content_path else 0.0

                    # Penalty for obviously non-content
                    non_content = ["/login", "/signup", "/register", "/cart", "/checkout", "/account", "/settings", "/privacy", "/terms"]
                    is_non_content = any(p in path for p in non_content)
                    heuristics["non_content_penalty"] = -0.3 if is_non_content else 0.0

                    # Domain relevance (if goal mentions a domain)
                    domain = parsed.hostname or ""
                    if domain and domain.replace(".", " ") in goal_lower:
                        heuristics["domain_match"] = 1.0
                    else:
                        heuristics["domain_match"] = 0.0
                except Exception:
                    heuristics["content_path"] = 0.0
                    heuristics["non_content_penalty"] = 0.0
                    heuristics["domain_match"] = 0.0

                # 7. Source quality
                if source == "search_results":
                    heuristics["source_quality"] = 0.2  # Search results are pre-ranked
                elif source == "navigation":
                    heuristics["source_quality"] = 0.1
                else:
                    heuristics["source_quality"] = 0.0

                # 8. Navigation constraint alignment (Workstream B - Cortex navigation constraints)
                nav_boost = 0.0
                if positive_nav_constraints:
                    # Boost links that match positive navigation patterns
                    positive_keywords = {
                        "pagination": ["page", "next", "previous", "prev", "1", "2", "3", "4", "5"],
                        "category_menu": ["category", "categories", "genre", "type", "section", "browse"],
                        "faceted_filter": ["filter", "refine", "narrow", "sort", "by price", "by rating", "by brand"],
                        "search_results": ["search", "results", "query", "find"],
                        "breadcrumbs": ["breadcrumb", "home", ">", "/"],
                        "sitemap": ["sitemap", "site map", "all pages", "directory"],
                    }
                    for pattern in positive_nav_constraints:
                        keywords = positive_keywords.get(pattern, [])
                        if any(kw in anchor.lower() or kw in context.lower() for kw in keywords):
                            nav_boost += 0.15
                            break  # Only boost once per link

                if negative_nav_constraints:
                    # Penalty for links matching negative navigation patterns
                    negative_keywords = {
                        "infinite_scroll": ["scroll", "endless", "infinite", "load more", "show more"],
                        "load_more_button": ["load more", "show more", "view more", "see more"],
                        "modal_popup": ["popup", "modal", "dialog", "overlay", "lightbox"],
                        "cookie_banner": ["cookie", "consent", "gdpr", "accept", "privacy"],
                        "auto_redirect": ["redirect", "forward", "auto"],
                        "dynamic_loading": ["lazy", "dynamic", "ajax", "progressive"],
                    }
                    for pattern in negative_nav_constraints:
                        keywords = negative_keywords.get(pattern, [])
                        if any(kw in anchor.lower() or kw in context.lower() for kw in keywords):
                            nav_boost -= 0.2
                            break  # Only penalize once per link

                heuristics["navigation_constraint_alignment"] = nav_boost

                # Compute final score
                heuristic_score = sum(heuristics.values())
                final_score = 0.6 * semantic_score + 0.4 * (heuristic_score / max(len(heuristics), 1) + 0.5)

                ranked.append(RankedLink(
                    url=url,
                    anchor_text=anchor[:200],
                    context_text=context[:300],
                    score=final_score,
                    rank=0,  # Will be set after sorting
                    heuristics=heuristics,
                    source=source
                ))

            # Sort by score descending
            ranked.sort(key=lambda x: x.score, reverse=True)

            # Assign ranks
            for i, rl in enumerate(ranked):
                rl.rank = i + 1

            # Take top_k
            top_ranked = ranked[:top_k]

            result = DiscoveredLinks(
                links=top_ranked,
                source_url=page_context,
                goal=goal,
                total_found=len(links),
                ranked_count=len(top_ranked)
            )

            span.set_attribute("bennie.research.ranked_count", len(top_ranked))
            span.set_attribute("bennie.research.top_score", top_ranked[0].score if top_ranked else 0.0)
            span.set_status(StatusCode.OK)

            return result

    @staticmethod
    async def discover_site_navigation(
        page: Any,
        goal: str = "",
        positive_nav_constraints: Optional[List[str]] = None,
        negative_nav_constraints: Optional[List[str]] = None,
    ) -> List[NavigationPattern]:
        """
        Domain-agnostic site navigation pattern discovery.
        Detects:
        - Pagination (next/prev, page numbers, load more)
        - Category/taxonomy navigation (menus, filters, tags)
        - Faceted search (filter panels, attribute selectors)
        - Infinite scroll (auto-load on scroll)
        - "View all" / "Show all" links
        - "Load more" buttons

        Returns list of NavigationPattern objects with selectors and confidence.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("discover_site_navigation") as span:
            span.set_attribute("bennie.component", "research")
            span.set_attribute("bennie.research.goal", goal[:100])

            patterns = []

            try:
                # Run detection in page context
                nav_data = await page.evaluate("""
                (args) => {
                    const goal = args.goal || "";
                    const positiveConstraints = args.positiveNavConstraints || [];
                    const negativeConstraints = args.negativeNavConstraints || [];
                    const goalLower = goal.toLowerCase();
                    const results = {
                        pagination: { selectors: [], confidence: 0, metadata: {} },
                        category: { selectors: [], confidence: 0, metadata: {} },
                        faceted: { selectors: [], confidence: 0, metadata: {} },
                        infinite_scroll: { selectors: [], confidence: 0, metadata: {} },
                        load_more: { selectors: [], confidence: 0, metadata: {} },
                        view_all: { selectors: [], confidence: 0, metadata: {} }
                    };

                    // Helper: check if pattern should be prioritized/skipped based on constraints
                    const shouldPrioritize = (patternType) => positiveConstraints.includes(patternType);
                    const shouldSkip = (patternType) => negativeConstraints.includes(patternType);

                    // Helper: check if element is visible
                    const isVisible = (el) => {
                        if (!el) return false;
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 &&
                               style.visibility !== 'hidden' && style.display !== 'none' &&
                               style.opacity !== '0';
                    };

                    // Helper: check if element is visible
                    const isVisible = (el) => {
                        if (!el) return false;
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 &&
                               style.visibility !== 'hidden' && style.display !== 'none' &&
                               style.opacity !== '0';
                    };

                    // 1. PAGINATION DETECTION
                    const paginationSelectors = [
                        'nav[aria-label*="pagination" i] a',
                        'nav.pagination a',
                        '.pagination a',
                        '[data-testid*="pagination"] a',
                        'a[rel="next"]',
                        'a[rel="prev"]',
                        'button:has-text("Next")',
                        'button:has-text("Previous")',
                        'a:has-text("Next")',
                        'a:has-text("Previous")',
                        '.page-numbers a',
                        '.pager a',
                        '[aria-label="Next page"]',
                        '[aria-label="Previous page"]'
                    ];

                    let paginationMatches = [];
                    for (const sel of paginationSelectors) {
                        try {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                if (isVisible(el)) {
                                    paginationMatches.push({
                                        selector: sel,
                                        text: (el.innerText || el.textContent || '').trim().slice(0, 50),
                                        href: el.href || el.getAttribute('href')
                                    });
                                }
                            }
                        } catch (e) {}
                    }

                    // Also check for page number links (1, 2, 3...)
                    const pageNumberLinks = document.querySelectorAll('a[href*="page"], a[href*="p="], a[href*="pagenum"]');
                    for (const el of pageNumberLinks) {
                        if (isVisible(el)) {
                            const text = (el.innerText || '').trim();
                            if (/^\\d+$/.test(text)) {
                                paginationMatches.push({
                                    selector: 'a[href*="page"]',
                                    text: text,
                                    href: el.href
                                });
                            }
                        }
                    }

                    if (paginationMatches.length > 0) {
                        results.pagination.selectors = paginationMatches.map(m => m.selector);
                        results.pagination.confidence = Math.min(0.9, 0.4 + 0.1 * paginationMatches.length);
                        results.pagination.metadata = {
                            matches: paginationMatches.slice(0, 10),
                            has_next: paginationMatches.some(m => /next|›|»|→/.test(m.text.toLowerCase())),
                            has_prev: paginationMatches.some(m => /prev|‹|«|←/.test(m.text.toLowerCase())),
                            page_count: paginationMatches.filter(m => /^\\d+$/.test(m.text)).length
                        };
                    }

                    // 2. LOAD MORE DETECTION
                    const loadMoreSelectors = [
                        'button:has-text("Load more")',
                        'button:has-text("Load More")',
                        'button:has-text("Show more")',
                        'button:has-text("Show More")',
                        'a:has-text("Load more")',
                        'a:has-text("Show more")',
                        '[data-testid*="load-more"]',
                        '[data-testid*="loadMore"]',
                        '.load-more',
                        '.load_more',
                        '#load-more',
                        'button[aria-label*="load more" i]',
                        'button[aria-label*="show more" i]'
                    ];

                    let loadMoreMatches = [];
                    for (const sel of loadMoreSelectors) {
                        try {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                if (isVisible(el)) {
                                    loadMoreMatches.push({
                                        selector: sel,
                                        text: (el.innerText || el.textContent || '').trim().slice(0, 50),
                                        tag: el.tagName.toLowerCase()
                                    });
                                }
                            }
                        } catch (e) {}
                    }

                    if (loadMoreMatches.length > 0) {
                        results.load_more.selectors = loadMoreMatches.map(m => m.selector);
                        results.load_more.confidence = Math.min(0.9, 0.5 + 0.1 * loadMoreMatches.length);
                        results.load_more.metadata = { matches: loadMoreMatches.slice(0, 5) };
                    }

                    // 3. VIEW ALL DETECTION
                    const viewAllSelectors = [
                        'a:has-text("View all")',
                        'a:has-text("View All")',
                        'a:has-text("Show all")',
                        'a:has-text("Show All")',
                        'button:has-text("View all")',
                        'button:has-text("View All")',
                        '[data-testid*="view-all"]',
                        '[data-testid*="viewAll"]',
                        '.view-all',
                        '.view_all',
                        'a[href*="view-all"]',
                        'a[href*="viewAll"]',
                        'a[href*="show-all"]'
                    ];

                    let viewAllMatches = [];
                    for (const sel of viewAllSelectors) {
                        try {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                if (isVisible(el)) {
                                    viewAllMatches.push({
                                        selector: sel,
                                        text: (el.innerText || el.textContent || '').trim().slice(0, 50),
                                        href: el.href || el.getAttribute('href')
                                    });
                                }
                            }
                        } catch (e) {}
                    }

                    if (viewAllMatches.length > 0) {
                        results.view_all.selectors = viewAllMatches.map(m => m.selector);
                        results.view_all.confidence = Math.min(0.9, 0.5 + 0.1 * viewAllMatches.length);
                        results.view_all.metadata = { matches: viewAllMatches.slice(0, 5) };
                    }

                    // 4. CATEGORY / TAXONOMY NAVIGATION
                    const categorySelectors = [
                        'nav[aria-label*="category" i] a',
                        'nav[aria-label*="menu" i] a',
                        '.category-nav a',
                        '.categories a',
                        '.taxonomy a',
                        '[data-testid*="category"] a',
                        '[data-testid*="taxonomy"] a',
                        'aside nav a',
                        '.sidebar nav a',
                        '.filter-panel a',
                        '.facet-nav a'
                    ];

                    let categoryMatches = [];
                    for (const sel of categorySelectors) {
                        try {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                if (isVisible(el)) {
                                    categoryMatches.push({
                                        selector: sel,
                                        text: (el.innerText || el.textContent || '').trim().slice(0, 50),
                                        href: el.href || el.getAttribute('href')
                                    });
                                }
                            }
                        } catch (e) {}
                    }

                    // Also check for breadcrumb navigation
                    const breadcrumbs = document.querySelectorAll('[aria-label="breadcrumb"] a, .breadcrumb a, .breadcrumbs a, nav[aria-label="breadcrumb"] a');
                    for (const el of breadcrumbs) {
                        if (isVisible(el)) {
                            categoryMatches.push({
                                selector: 'breadcrumb',
                                text: (el.innerText || el.textContent || '').trim().slice(0, 50),
                                href: el.href
                            });
                        }
                    }

                    if (categoryMatches.length > 0) {
                        results.category.selectors = [...new Set(categoryMatches.map(m => m.selector))];
                        results.category.confidence = Math.min(0.85, 0.3 + 0.08 * categoryMatches.length);
                        results.category.metadata = { matches: categoryMatches.slice(0, 15) };
                    }

                    // 5. FACETED SEARCH / FILTERS
                    const facetedSelectors = [
                        '[data-testid*="facet"] input, [data-testid*="facet"] button',
                        '[data-testid*="filter"] input, [data-testid*="filter"] button',
                        '.facet input, .facet button',
                        '.filter input, .filter button',
                        '.refinement input, .refinement button',
                        'aside input[type="checkbox"]',
                        'aside input[type="radio"]',
                        '.sidebar input[type="checkbox"]',
                        '.sidebar input[type="radio"]',
                        '[aria-label*="filter" i] input',
                        '[aria-label*="facet" i] input'
                    ];

                    let facetedMatches = [];
                    for (const sel of facetedSelectors) {
                        try {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                if (isVisible(el)) {
                                    const label = el.closest('label') || el.parentElement;
                                    facetedMatches.push({
                                        selector: sel,
                                        text: (label?.innerText || el.getAttribute('aria-label') || el.value || '').trim().slice(0, 50),
                                        type: el.type || el.tagName.toLowerCase(),
                                        name: el.name || el.getAttribute('name')
                                    });
                                }
                            }
                        } catch (e) {}
                    }

                    if (facetedMatches.length > 0) {
                        results.faceted.selectors = [...new Set(facetedMatches.map(m => m.selector))];
                        results.faceted.confidence = Math.min(0.85, 0.3 + 0.07 * facetedMatches.length);
                        results.faceted.metadata = {
                            matches: facetedMatches.slice(0, 20),
                            filter_count: facetedMatches.length
                        };
                    }

                    // 6. INFINITE SCROLL DETECTION
                    // Check for common infinite scroll indicators
                    let infiniteScrollDetected = false;
                    let infiniteScrollMetadata = {};

                    // Check for IntersectionObserver usage (common for infinite scroll)
                    const scripts = document.querySelectorAll('script');
                    for (const script of scripts) {
                        const content = script.textContent || '';
                        if (content.includes('IntersectionObserver') &&
                            (content.includes('load') || content.includes('fetch') || content.includes('append'))) {
                            infiniteScrollDetected = true;
                            infiniteScrollMetadata.intersection_observer = true;
                            break;
                        }
                    }

                    // Check for scroll event listeners that load content
                    if (!infiniteScrollDetected) {
                        // Look for common infinite scroll containers
                        const scrollContainers = document.querySelectorAll('[data-infinite-scroll], .infinite-scroll, [data-auto-load], .auto-load');
                        if (scrollContainers.length > 0) {
                            infiniteScrollDetected = true;
                            infiniteScrollMetadata.container_class = true;
                        }
                    }

                    // Check for "end of content" markers
                    const endMarkers = document.querySelectorAll('[data-end-of-content], .end-of-content, .no-more-results');
                    if (endMarkers.length > 0) {
                        infiniteScrollDetected = true;
                        infiniteScrollMetadata.end_marker = true;
                    }

                    if (infiniteScrollDetected) {
                        results.infinite_scroll.selectors = ['window.scroll'];
                        results.infinite_scroll.confidence = 0.7;
                        results.infinite_scroll.metadata = infiniteScrollMetadata;
                    }

                    return results;
                }
                """, {
                    "goal": goal,
                    "positiveNavConstraints": positive_nav_constraints or [],
                    "negativeNavConstraints": negative_nav_constraints or [],
                })

                # Convert to NavigationPattern objects
                pattern_map = {
                    "pagination": "pagination",
                    "category": "category",
                    "faceted": "faceted",
                    "infinite_scroll": "infinite_scroll",
                    "load_more": "load_more",
                    "view_all": "view_all"
                }

                # Apply Cortex navigation constraints to filter/adjust patterns
                positive_set = set(positive_nav_constraints or [])
                negative_set = set(negative_nav_constraints or [])

                for key, pattern_type in pattern_map.items():
                    data = nav_data.get(key, {})
                    confidence = data.get("confidence", 0)
                    selectors = data.get("selectors", [])

                    if confidence > 0.3 and selectors:
                        # Skip if in negative constraints
                        if pattern_type in negative_set:
                            logger.debug(f"Skipping navigation pattern '{pattern_type}' due to negative constraint")
                            continue

                        # Boost confidence if in positive constraints
                        if pattern_type in positive_set:
                            confidence = min(0.95, confidence + 0.15)

                        patterns.append(NavigationPattern(
                            pattern_type=pattern_type,
                            selectors=selectors,
                            confidence=confidence,
                            metadata=data.get("metadata", {})
                        ))

                span.set_attribute("bennie.navigation.patterns_found", len(patterns))
                span.set_attribute("bennie.navigation.types", ",".join([p.pattern_type for p in patterns]))
                span.set_status(StatusCode.OK)

            except Exception as e:
                span.set_status(StatusCode.ERROR, description=str(e))

            return patterns

# ==================== WORKSTREAM B: Semantic Link Ranking & Site Navigation Discovery ====================

@dataclass
class RankedLink:
    """Represents a link ranked by semantic relevance to a goal."""
    url: str
    anchor_text: str
    context_text: str
    score: float
    rank: int
    heuristics: Dict[str, float]
    source: str  # "search_results" | "page_links" | "navigation"


@dataclass
class DiscoveredLinks:
    """Container for ranked links with metadata."""
    links: List[RankedLink]
    source_url: str
    goal: str
    total_found: int
    ranked_count: int


@dataclass
class NavigationPattern:
    """Detected navigation pattern on a page."""
    pattern_type: str  # "pagination" | "category" | "faceted" | "infinite_scroll" | "load_more" | "view_all"
    selectors: List[str]
    confidence: float
    metadata: Dict[str, Any]

