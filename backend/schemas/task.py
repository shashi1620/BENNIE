from typing import Optional, List, Dict, Any, Tuple
from pydantic import BaseModel, Field
from datetime import datetime
from backend.schemas.enums import TaskStatus, TaskType

class SubTask(BaseModel):
    id: str
    sequence: int
    description: str
    target_site: Optional[str] = None
    success_criteria: str
    status: str = "PENDING"  # PENDING, IN_PROGRESS, COMPLETED, FAILED, SKIPPED
    # Extended fields for CortexPlanner dynamic subtasks
    assigned_module: Optional[str] = None
    required_tools: Optional[List[str]] = None
    dependencies: Optional[List[str]] = None
    execution_order: Optional[int] = None
    objective: Optional[str] = None
    expected_output: Optional[str] = None
    completion_criteria: Optional[str] = None
    risk_level: Optional[str] = None
    requires_approval: Optional[bool] = None
    input_requirements: Optional[Dict[str, Any]] = None

class TaskPlan(BaseModel):
    plan_id: str
    task_id: str
    task_type: TaskType
    goal_summary: str
    subtasks: List[SubTask] = Field(default_factory=list)
    created_at: str

class TaskCreateRequest(BaseModel):
    instruction: str = Field(..., description="User natural language task instruction")
    target_url: Optional[str] = Field(None, description="Optional target starting website")
    task_type: Optional[TaskType] = None
    mode: Optional[str] = Field(default="work", description="Execution mode ('work' required for tasks)")

class TaskStep(BaseModel):
    id: str
    task_id: str
    subtask_id: Optional[str] = None
    sequence: int
    action_type: str
    action_summary: str
    expected_result: str
    actual_result: Optional[str] = None
    status: str
    verification_status: Optional[str] = None
    screenshot_path: Optional[str] = None
    started_at: str
    completed_at: Optional[str] = None

class EvidenceItem(BaseModel):
    id: str
    task_id: str
    step_id: Optional[str] = None
    evidence_type: str  # screenshot, fact, citation, dom_snippet
    source_url: str
    source_title: str
    content: str
    timestamp: str

def _normalize_nl_typos(text: str) -> str:
    """Normalize common spelling mistakes and informal variants without altering URLs."""
    import re
    url_tokens: Dict[str, str] = {}
    def _stash(m):
        k = f"__URL{len(url_tokens)}__"
        url_tokens[k] = m.group(0)
        return k
    work = re.sub(r"https?://\S+", _stash, text or "")
    repls = (
        (r"\bweathr\b|\bwether\b", "weather"),
        (r"\bfligt\b|\bflght\b|\bfligths\b|\bfligts\b", "flights"),
        (r"\bhotl\b|\bhotls\b", "hotel"),
        (r"\bbudjet\b", "budget"),
        (r"\bchepest\b|\bcheapst\b", "cheapest"),
        (r"\bcours\b|\bcource\b", "course"),
        (r"\bbengluru\b|\bbangalor\b", "bengaluru"),
        (r"\bhydrabad\b", "hyderabad"),
        (r"\bmumbay\b", "mumbai"),
        (r"\bdelhii\b", "delhi"),
        (r"\blaptopp\b", "laptop"),
        (r"\bsmartfone\b", "smartphone"),
    )
    for pat, rep in repls:
        work = re.sub(pat, rep, work, flags=re.IGNORECASE)
    for k, u in url_tokens.items():
        work = work.replace(k, u)
    return work


def build_intent_contract(goal: str, target_url: Optional[str] = None, _cross_depth: int = 0) -> Dict[str, Any]:
    """
    Derive a strict, domain-agnostic user-intent contract from any natural-language goal.
    Preserves original request, subjects, required dimensions/topics, format, count, and completion criteria.
    """
    import re

    orig_raw = (goal or "").strip()
    raw = _normalize_nl_typos(orig_raw)
    gl = raw.lower()

    # 1. Objective type (English + Hinglish, word-boundary safe)
    if any(k in gl for k in ("hotel", "hotels", "accommodation", "resort", "stay in", "stay at")) and any(
        k in gl for k in ("find", "compare", "book", "in ", "near ", "under ", "mein ", "ke paas", "dhundh", "batao")
    ):
        objective_type = "hotel_search"
    elif any(k in gl for k in ("flight", "flights", "train", "trains", "airline", "ticket", "tickets")) and any(
        k in gl for k in ("find", "search", "cheapest", "from ", " to ", "discover", "compare", " se ", " ki ", "dhundh", "batao", "karo", "chahiye", "book")
    ):
        objective_type = "travel_search"
    elif (
        any(k in gl for k in (
            "laptop", "laptops", "smartphone", "smartphones", "phone", "phones",
            "headphone", "headphones", "earbuds", "earphones", "speaker", "speakers",
            "shoe", "shoes", "sneakers", "footwear", "t-shirt", "t-shirts", "tshirt", "shirt", "shirts",
            "jeans", "jacket", "watch", "watches", "refrigerator", "fridge", "washing machine",
            "tv", "television", "monitor", "monitors", "tablet", "camera", "chair", "chairs", "desk", "furniture",
            "book", "books", "backpack", "backpacks", "bag", "bags", "lunch box", "lunch boxes", "tiffin",
            "gift", "appliance", "keyboard", "keyboards", "mouse", "mice",
            "under ₹", "under rs", "ke andar", "budget",
        ))
        or re.search(r"\b(?:buy|purchase|shop(?:ping)?|buying\s+link)\b", gl)
        or re.search(r"\bunder\s*(?:₹|rs\.?|inr|\$|usd|€)\s*\d", gl)
    ) and any(
        k in gl for k in ("find", "compare", "best", "cheapest", "list", "show", "suggest", "recommend", "dhundh", "batao", "chahiye", "dikhao", "buy", "under", "ke andar", "price", "link")
    ) and not any(k in gl for k in ("course", "courses", "mooc", "bootcamp", "tutorial", "tutorials")):
        objective_type = "shopping"
    elif any(k in gl for k in ("weather", "temperature", "forecast", "mausam", "baarish", "barish")) or (
        re.search(r"\brain\b", gl) and any(k in gl for k in ("today", "tomorrow", "kal", "aaj", "in ", "mein ", "for ", "will ", "hogi", "chance", "forecast"))
    ):
        objective_type = "weather"
    elif any(k in gl for k in ("course", "courses", "mooc", "bootcamp", "tutorial", "tutorials")) and any(
        k in gl for k in ("find", "list", "show", "recommend", "suggest", "dhundh", "batao", "extract", "get")
    ):
        objective_type = "extraction"
    elif (
        any(k in gl for k in ("difference between", "explain the difference", "what is the difference"))
        or (re.match(r"^(?:explain|what\s+is|define|describe)\b", gl) and not any(
            k in gl for k in ("research", "sources", "citations", "http", "www.", "latest version", "latest release", "courses", "products", "benefits", "risks", "applications", "limitations", "ethical", "future scope", "advantages", "disadvantages")
        ))
    ) and not re.search(r"\bclick\b", gl):
        objective_type = "conceptual_explanation"
    elif (
        re.search(r"\b(?:research|investigate)\b", gl)
        and not re.match(r"^\s*compare\b", gl)
        and " vs " not in gl
        and " versus " not in gl
        and not re.search(r"\bclick\b", gl)
    ):
        objective_type = "research"
    elif any(k in gl for k in ("compare ", "comparison", " vs ", " versus ", "advantages aur disadvantages", "fayde aur nuksan")):
        objective_type = "comparison"
    elif any(k in gl for k in ("add to cart", "add the", "to my cart", "to cart", "add to bag")):
        objective_type = "cart"
    elif any(k in gl for k in ("book ", "booking", "reserve ", "reservation")):
        objective_type = "booking"
    elif re.search(r"\b(?:fill\s+(?:in\s+|out\s+|the\s+|this\s+|a\s+)?form|form\s+filling|register\s+(?:for|on|account)|sign\s+up)\b", gl) and not any(
        k in gl for k in ("course", "courses", "find ", "research ")
    ):
        objective_type = "form_filling"
    elif any(k in gl for k in ("summarize", "summary", "overview of", "explain ", "describe ", "samjhao")) and not any(k in gl for k in ("research", "investigate")) and not re.search(r"\bclick\b", gl):
        objective_type = "summarization"
    elif any(k in gl for k in ("extract ", "scrape ", "list ")):
        objective_type = "extraction"
    elif any(k in gl for k in ("research", "find ", "investigate", "look up", "what is", "what are", "dhundh", "batao", "seekhne", "karo")) and not re.search(r"\bclick\b", gl):
        objective_type = "research"
    else:
        objective_type = "action"

    # 2. Requested output format
    if objective_type == "weather":
        requested_format = "weather"
    elif objective_type in ("travel_search", "hotel_search", "shopping"):
        requested_format = "table" if "compare" in gl else "search_results"
    elif "table" in gl:
        requested_format = "table"
    elif "bullet" in gl:
        requested_format = "bullet_list"
    elif "numbered" in gl:
        requested_format = "numbered_list"
    elif "step-by-step" in gl or "step by step" in gl:
        requested_format = "steps"
    elif objective_type == "comparison":
        requested_format = "comparison"
    elif re.match(r"^(?:find|search)\s+(?:three|two|four|five|\d+)\b", gl):
        requested_format = "search_results"
    else:
        requested_format = "text"

    # 3. Requested record count (English + Hindi/Hinglish; strip budget/spec/dimension numbers first)
    num_words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "ek": 1, "teen": 3, "chaar": 4, "paanch": 5,
    }
    count_text = re.sub(
        r"(?:₹|\brs\.?|\binr|\$|\busd|€|\beur)?\s*\d[\d,]*(?:\.\d+)?\s*(?:k|hazaar|hazar|thousand|lakh|crore)\b(?:\s*(?:ke\s+andar|tak|under|below|budget))?",
        " ",
        gl,
        flags=re.IGNORECASE,
    )
    count_text = re.sub(
        r"\b\d[\d,]*(?:\.\d+)?\s*(?:ke\s+andar|tak|rupees?|inr)\b",
        " ",
        count_text,
        flags=re.IGNORECASE,
    )
    count_text = re.sub(
        r"(?:₹|\brs\.?|\binr|\$|\busd|€|\beur)\s*\d[\d,]*(?:\.\d+)?\b",
        " ",
        count_text,
        flags=re.IGNORECASE,
    )
    count_text = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:gb|tb|mb|mah|mp|hz|khz|ghz|mhz|ml|l|litre|liter|gsm|w|watt|watts|inch|inches|cm|mm|kg|g|grams?|hrs?|hours?|mins?|minutes?|days?|weeks?|months?|years?|fps|nits)\b",
        " ",
        count_text,
        flags=re.IGNORECASE,
    )
    count_text = re.sub(
        r"\b(?:\d+|one|two|three|four|five)\s+(?:reliable\s+|official\s+|authoritative\s+|independent\s+)?sources?\b",
        " ",
        count_text,
        flags=re.IGNORECASE,
    )
    count_text = re.sub(
        r"\b(?:\d+\s+(?:passengers?|adults?|travelers?|travellers?|guests?|rooms?|nights?|stops?|stars?)|(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2}(?:\s*[-–to]+\s*\d{1,2})?(?:,?\s*\d{4})?|\d{1,2}(?:\s*[-–to]+\s*\d{1,2})?\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)(?:\s+\d{4})?|\d{4}-\d{2}-\d{2})\b",
        " ",
        count_text,
        flags=re.IGNORECASE,
    )
    requested_count = None
    m_cnt = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|ek|teen|chaar|paanch)\s+(?:[1-5][- ]?star\s+|distinct\s+|different\s+|good\s+|achhe\s+|budget\s+|luxury\s+|boutique\s+|free\s+|best\s+|direct\s+|non[- ]?stop\s+|economy\s+|business\s+)*[a-z]+", count_text)
    if m_cnt:
        tok = m_cnt.group(1)
        val = int(tok) if tok.isdigit() else num_words.get(tok)
        if val and val <= 50 and objective_type in ("extraction", "research", "comparison", "shopping", "hotel_search", "travel_search"):
            requested_count = val
    if requested_count is None and objective_type in ("shopping", "travel_search", "hotel_search"):
        requested_count = 3

    # 4. Required dimensions / topics ("based on X, Y and Z", "including X and Y", "explain its X, Y and Z")
    required_topics: List[str] = []
    topic_clauses = re.findall(
        r"\b(?:based on|including|covering|focusing on|comparing|(?:explain|cover|discuss)\s+(?:its|their))\s+([^.!?;]+)",
        raw,
        flags=re.IGNORECASE,
    )
    for clause in topic_clauses:
        parts = re.split(r"\s*,\s*|\s+\band\b\s+", clause.strip())
        for p in parts:
            pt = re.sub(r"^(?:their|the|its|both)\s+", "", p.strip(), flags=re.IGNORECASE).strip(" .,:;")
            if pt and 2 <= len(pt) <= 45 and pt.lower() not in ("table", "bullet points", "numbered list"):
                if pt.lower() not in [x.lower() for x in required_topics]:
                    required_topics.append(pt.lower())

    # 5. Subject / entity extraction (without URLs or scaffolding)
    no_url = re.sub(r"https?://\S+", " ", raw)
    # Strip trailing topic/format clauses to isolate subject phrase
    subj_text = re.split(
        r"\b(?:based on|including|covering|(?:explain|cover|discuss)\s+(?:its|their)|use\s+at\s+least|provide\s+a\s+structured|include\s+a\s+balanced|using\s+(?:\d+|one|two|three|four|five)\s+(?:reliable\s+|official\s+|authoritative\s+|independent\s+)?sources?|and explain|and summarize|and list|and extract|and present|in a table|in bullet|without submitting)\b",
        no_url,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    subj_text = re.sub(
        r"^(?:please\s+)?(?:can\s+you\s+)?(?:open\s+(?:and\s+)?|research\s+|summarize\s+|explain\s+|compare\s+|find\s+|extract\s+|tell\s+me\s+about\s+)(?:what\s+|how\s+|the\s+)?",
        "",
        subj_text.strip(),
        flags=re.IGNORECASE,
    )
    subj_text = re.sub(
        r"^(?:the\s+)?(?:(?:advantages|disadvantages|pros|cons|benefits|applications|real-world\s+applications|use\s+cases|limitations|risks)(?:\s*,\s*|\s+and\s+)*)+\s+of\s+",
        "",
        subj_text.strip(),
        flags=re.IGNORECASE,
    )
    subj_text = re.sub(r"^(?:and\s+|of\s+)?", "", subj_text.strip(), flags=re.IGNORECASE)
    subj_text = re.sub(r"\s+(?:is|are|programming\s+languages?)\.?$", "", subj_text, flags=re.IGNORECASE).strip(" .,?!")

    subjects: List[str] = []
    if objective_type == "comparison":
        comp_parts = re.split(r"\s+\band\b\s+|\s+\bvs\.?\b\s+|\s+\bversus\b\s+|(?<!\d),(?!\d)", subj_text, flags=re.IGNORECASE)
        for cp in comp_parts:
            c = cp.strip(" .,?!")
            if c and len(c) >= 2 and c.lower() not in ("both", "them", "these", "those"):
                subjects.append(c.lower())
    # 5b. Budget / Currency / Market / Shopping flags
    max_budget = None
    min_budget = None
    currency = None
    if any(k in gl for k in ("₹", "rs.", "rs ", "inr", "rupees", "hazaar", "lakh", "india", "ke andar")):
        currency = "INR"
    elif any(k in gl for k in ("$", "usd", "dollar")):
        currency = "USD"
    elif any(k in gl for k in ("€", "eur", "euro")):
        currency = "EUR"

    market = "IN" if (currency == "INR" or any(k in gl for k in ("india", "indian", "flipkart", "amazon.in", "ke andar", "chahiye", "dikhao", "dhundh"))) else None
    wants_comparison = any(k in gl for k in ("compare", "comparing", "comparison", " vs ", " versus "))
    wants_recommendation = any(k in gl for k in ("best", "recommend", "suggest", "suitable", "achhe", "achha", "good "))
    requires_image = any(k in gl for k in ("image", "images", "photo", "photos", "picture", "pictures"))

    hotel_params: Dict[str, Any] = {}
    if objective_type == "hotel_search":
        h_dest = ""
        m_hloc = re.search(
            r"\b(?:in|at|near)\s+([A-Za-z][A-Za-z\s-]{1,28}?)(?=\s+(?:with|under|for|below|from|on|between|having|mein|me|ke)\b|[,.!?]|$)",
            raw,
            flags=re.IGNORECASE,
        )
        if not m_hloc:
            # Hinglish: "Goa mein 3000 ke andar achhe hotels dhundho" / "Jaipur me budget hotels"
            h_clean = re.sub(
                r"^(?:mujhe|please|pls|kindly|find|show|compare|list|search|book|batao|dikhao|dhundh(?:\s+ke\s+do)?|dhundho)\s+",
                "",
                raw.strip(),
                flags=re.IGNORECASE,
            ).strip()
            m_hloc = re.search(r"^([A-Za-z][A-Za-z\s-]{1,25}?)\s+(?:mein|me|ke\s+paas)\b", h_clean, flags=re.IGNORECASE)
        if m_hloc:
            h_dest = re.sub(r"\b(?:hotels?|stays?|resorts?|hostels?|rooms?|the|a|an)\b", " ", m_hloc.group(1), flags=re.IGNORECASE)
            h_dest = re.sub(r"\s+", " ", h_dest).strip(" .,?!")

        h_check_in = ""
        h_check_out = ""
        h_nights = None
        m_dr = re.search(
            r"\b((?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2})\s*(?:[-–]|to)\s*(\d{1,2})(?:,?\s*(\d{4}))?\b",
            raw,
            flags=re.IGNORECASE,
        )
        if m_dr:
            yr = f", {m_dr.group(3)}" if m_dr.group(3) else ""
            mon = m_dr.group(1).split()[0]
            d1 = int(m_dr.group(1).split()[1])
            d2 = int(m_dr.group(2))
            h_check_in = f"{mon} {d1}{yr}"
            h_check_out = f"{mon} {d2}{yr}"
            if d2 > d1:
                h_nights = d2 - d1
        else:
            m_dr2 = re.search(r"\b(\d{4}-\d{2}-\d{2})\s*(?:to|[-–])\s*(\d{4}-\d{2}-\d{2})\b", raw)
            if m_dr2:
                h_check_in, h_check_out = m_dr2.group(1), m_dr2.group(2)
        m_ng = re.search(r"\b(\d+)\s+nights?\b", gl)
        if m_ng and h_nights is None:
            h_nights = int(m_ng.group(1))

        h_guests = 2
        m_gst = re.search(r"\b(\d+)\s+(?:guests?|adults?|people|persons?)\b", gl)
        if m_gst:
            h_guests = int(m_gst.group(1))
        h_rooms = 1
        m_rm = re.search(r"\b(\d+)\s+rooms?\b", gl)
        if m_rm:
            h_rooms = int(m_rm.group(1))

        is_per_night_explicit = bool(
            re.search(r"(?:under|below|within|upto|up\s+to|budget(?:\s+of)?|max(?:imum)?)\s*(?:₹|rs\.?|inr|\$|usd|€)?\s*[\d,]+(?:\.\d+)?\s*(?:k|hazaar)?\s*(?:per\s+night|/\s*night|a\s+night|nightly)", gl)
            or re.search(r"\b(?:per\s+night|/\s*night|nightly)\b", gl.split("compare")[0])
        )
        is_total_explicit = bool(
            re.search(r"(?:under|below|within|upto|up\s+to|budget(?:\s+of)?|max(?:imum)?)\s*(?:₹|rs\.?|inr|\$|usd|€)?\s*[\d,]+(?:\.\d+)?\s*(?:k|hazaar)?\s*(?:total(?:\s+stay)?|for\s+the\s+stay|for\s+all\s+nights|poora)", gl)
        )
        if is_per_night_explicit and not is_total_explicit:
            budget_scope = "per_night"
        elif is_total_explicit:
            budget_scope = "total"
        else:
            budget_scope = "total" if any(k in gl.split("compare")[0] for k in ("total stay", "total budget", "for the stay", "for all nights", "poora")) else "per_night"
        h_cat = ""
        for cat_k in ("5-star", "5 star", "4-star", "4 star", "3-star", "3 star", "luxury", "boutique", "resort", "hostel", "budget"):
            if cat_k in gl:
                h_cat = cat_k
                break

        amenity_map = (
            ("wi-fi", "Wi-Fi"), ("wifi", "Wi-Fi"), ("free wifi", "Wi-Fi"),
            ("breakfast", "Breakfast"), ("pool", "Pool"), ("swimming pool", "Pool"),
            ("parking", "Parking"), ("ac", "AC"), ("air conditioning", "AC"),
            ("gym", "Gym"), ("spa", "Spa"), ("pet friendly", "Pet-friendly"),
            ("airport shuttle", "Airport Shuttle"),
        )
        req_amenities: List[str] = []
        # Only treat amenities as mandatory filter constraints when phrased as "with/having/must have <amenity>"
        # rather than "Include ... <amenity> availability" (which requests reporting Included vs Unverified).
        m_with_clause = re.search(r"\b(?:with|having|must\s+have)\s+([^.!?;]+)", gl)
        if m_with_clause and "availability" not in m_with_clause.group(1):
            w_clause = m_with_clause.group(1)
            for ak, alabel in amenity_map:
                if re.search(rf"\b{re.escape(ak)}\b", w_clause) and alabel not in req_amenities:
                    req_amenities.append(alabel)

        min_rating = None
        m_rat = re.search(r"\b(\d(?:\.\d)?)\+?\s*(?:rating|rated)\b", gl)
        if m_rat:
            try:
                min_rating = float(m_rat.group(1))
            except Exception:
                min_rating = None

        hotel_params = {
            "destination": h_dest,
            "check_in": h_check_in,
            "check_out": h_check_out,
            "nights": h_nights,
            "guests": h_guests,
            "is_default_guests": not bool(m_gst),
            "rooms": h_rooms,
            "budget_scope": budget_scope,
            "hotel_category": h_cat,
            "required_amenities": req_amenities,
            "min_rating": min_rating,
        }
        if h_dest:
            subjects = [h_dest.lower(), "hotels"]
        else:
            subjects = ["hotels"]
    elif objective_type == "shopping":
        # Dynamically extract product category/subtype for arbitrary consumer categories (English, Hindi, Hinglish)
        first_shop = re.split(r"[.?!]|\binclude\b|\bhar\b|\bcompare\b|\brecommend\b", no_url, maxsplit=1, flags=re.IGNORECASE)[0]
        shop_subj = re.sub(
            r"\b(?:find|show|give|suggest|recommend|compare|buy|get|search|for|me|mujhe|please|top|best|good|achhe|achha|under|below|within|upto|up\s+to|ke\s+andar|ke\s+liye|available|in|india|with|excellent|and|the|them|one|dhundh|ke|do|dikhao|chahiye|batao|inr|rs|rupees|dollars|usd)\b",
            " ",
            first_shop,
            flags=re.IGNORECASE,
        )
        shop_subj = re.sub(r"(?:₹|rs\.?|inr|\$|usd|€)\s*[\d,]+(?:\.\d+)?\s*(?:k|hazaar|hazar|thousand|lakh)?", " ", shop_subj, flags=re.IGNORECASE)
        shop_subj = re.sub(r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|chaar|paanch)\b", " ", shop_subj, flags=re.IGNORECASE)
        shop_subj = re.sub(r"\s+", " ", shop_subj).strip(" .,?!")
        if shop_subj and len(shop_subj) >= 2:
            subjects = [shop_subj.lower()[:60]]
        else:
            for prod in ("laptops", "laptop", "smartphones", "smartphone", "phones", "phone", "wireless headphones", "headphones", "earbuds", "t-shirts", "t-shirt", "tshirts", "shirts", "shoes", "sneakers", "water bottles", "bottles", "office chairs", "chairs", "refrigerator", "backpacks", "watches", "books", "tablets", "monitors"):
                if prod in gl:
                    subjects = [prod]
                    break

    # 5c. Universal Shopping Attributes (color, fit, material, size, excluded_brands, subtype)
    shop_color = None
    color_aliases = {
        "kaala": "black", "kala": "black", "black": "black",
        "safed": "white", "white": "white",
        "neela": "blue", "blue": "blue", "navy": "navy",
        "laal": "red", "red": "red",
        "hara": "green", "green": "green",
        "grey": "grey", "gray": "grey", "beige": "beige", "brown": "brown",
        "pink": "pink", "yellow": "yellow", "orange": "orange", "purple": "purple", "silver": "silver",
    }
    for ck, cv in color_aliases.items():
        if re.search(rf"\b{re.escape(ck)}\b", gl):
            shop_color = cv
            break

    shop_fit = None
    for fk in ("oversized", "slim fit", "regular fit", "relaxed fit", "loose fit", "baggy", "skinny"):
        if fk in gl:
            shop_fit = fk
            break

    shop_material = None
    for mk in ("stainless steel", "cotton", "leather", "mesh", "wooden", "wood", "linen", "polyester", "denim", "silk", "glass", "ceramic", "silicone", "aluminum", "aluminium"):
        if mk in gl:
            shop_material = mk
            break

    shop_size = None
    m_sz = re.search(r"\b(\d+(?:\.\d+)?\s*(?:ml|l|litre|liter|inch|inches|gb|tb|oz|kg|cm)|(?:xs|s|m|l|xl|xxl|xxxl)\s+size)\b", gl, flags=re.IGNORECASE)
    if m_sz:
        shop_size = m_sz.group(1).strip()

    excluded_brands: List[str] = []
    excluded_attributes: List[str] = []
    excluded_prerequisites: List[str] = []
    for m_ex in re.finditer(r"\b(?:without|exclude|excluding|except|no|not)\s+([a-z0-9][a-z0-9\-\s]{1,40}?)(?=\s*(?:[.,;?!]|required|knowledge|experience|prerequisites?|and\s+recommend|aur|$))", gl):
        ex_clause = m_ex.group(1).strip()
        for ex_part in re.split(r"\s*(?:,|/|\band\b|\bor\b|\baur\b)\s*", ex_clause):
            ex_w = ex_part.strip(" .,:;-")
            if not ex_w or len(ex_w) < 2:
                continue
            if ex_w in ("submitting", "submit", "links", "ads", "shipping", "delivery", "discount", "exchange", "emi", "knowledge", "experience", "prerequisites", "prerequisite"):
                continue
            if ex_w in ("programming", "coding", "networking", "calculus", "math", "mathematics", "prior coding", "prior programming", "prior networking"):
                excluded_prerequisites.append(ex_w)
            elif any(attr_k in ex_w for attr_k in ("membrane", "mechanical-feel", "mechanical feel", "semi-mechanical", "wired", "wireless", "plastic", "paid trial", "subscription", "paid", "trial")):
                excluded_attributes.append(ex_w)
            elif len(ex_w.split()) <= 2:
                excluded_brands.append(ex_w)
    # Hinglish negative constraints: "membrane keyboards nahi chahiye", "plastic nahi chahiye"
    for m_hi_ex in re.finditer(r"\b([a-z0-9\-]+(?:\s+[a-z0-9\-]+)?)\s+(?:nahi\s+chahiye|mat\s+dikhao|nahi\s+hona\s+chahiye|bina)\b", gl):
        hi_w = m_hi_ex.group(1).strip()
        hi_w = re.sub(r"^(?:aur|ya|the|a|an)\s+", "", hi_w).strip()
        hi_w = re.sub(r"\s+(?:keyboards?|products?|courses?|items?|ones?)$", "", hi_w).strip()
        if hi_w and hi_w not in excluded_attributes:
            excluded_attributes.append(hi_w)

    required_features: List[str] = []
    for feat_k in ("mechanical", "rgb", "backlit", "wireless", "bluetooth", "wired", "waterproof", "usb-c", "usb c", "power delivery", "lumbar support", "adjustable lumbar", "stainless steel"):
        if re.search(rf"\b{re.escape(feat_k)}\b", gl):
            # Only add if not negated
            if not any(feat_k in ex for ex in excluded_attributes):
                required_features.append(feat_k)

    product_subtype = None
    for st_k in (
        "mechanical keyboard", "gaming keyboard", "keyboard",
        "usb-c monitor", "monitor", "hiking backpack", "backpack",
        "lunch box", "tiffin", "wireless mouse", "mouse", "office chair", "chair",
        "t-shirt", "tshirt", "shirt", "track pant", "jogger", "jeans",
        "laptop", "smartphone", "headphone", "earbud", "shoe", "sneaker",
        "bottle", "watch", "book", "tablet", "camera", "desk",
    ):
        if st_k in gl:
            product_subtype = "t-shirt" if st_k == "tshirt" else st_k
            break

    mandatory_attributes: List[str] = []
    if product_subtype:
        mandatory_attributes.append(f"subtype:{product_subtype}")
    if shop_color:
        mandatory_attributes.append(f"color:{shop_color}")
    if shop_fit:
        mandatory_attributes.append(f"fit:{shop_fit}")
    if shop_material:
        mandatory_attributes.append(f"material:{shop_material}")
    if shop_size:
        mandatory_attributes.append(f"size:{shop_size}")
    if not subjects and objective_type != "comparison" and subj_text and len(subj_text) >= 2:
        # Remove leading count if extraction ("10 quotes", "three courses") and qualifier noise
        cleaned_s = re.sub(r"^(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+", "", subj_text, flags=re.IGNORECASE).strip()
        cleaned_s = re.sub(r"\s+with\s+links?\.?$", "", cleaned_s, flags=re.IGNORECASE).strip()
        cleaned_s = re.sub(
            r"\b(?:official|documentation|docs|latest|current|stable|lts|versions?|releases?|changes|free|beginner[- ]friendly|cheapest|mujhe|seekhne|ke\s+liye|dhundh\s+ke\s+do|batao|chahiye|karo|teen|paanch)\b",
            "",
            cleaned_s,
            flags=re.IGNORECASE,
        )
        cleaned_s = re.sub(r"\s{2,}", " ", cleaned_s).strip(" .,?!")
        if cleaned_s and cleaned_s.lower() not in (
            "it", "this", "that", "them", "something", "page", "website",
            "its contents", "the page", "this page", "this website", "the website", "contents",
            "open", "visit", "check", "go to", "navigate to",
        ):
            subjects.append(cleaned_s.lower())

    # 6. Constraints & travel/field parameters
    constraints: List[str] = []
    for c_pat in ("without submitting", "do not submit", "do not buy", "do not purchase", "stop before"):
        if c_pat in gl:
            constraints.append(c_pat)

    requested_fields: List[str] = []
    m_fields = re.search(r"\bextract\s+(?:its|the|their)?\s*([a-z0-9,\s]+?)(?=\.|$)", gl)
    if m_fields and objective_type != "extraction":
        for fp in re.split(r"\s*,\s*|\s+\band\b\s+", m_fields.group(1)):
            ft = fp.strip(" .,:;")
            if ft and 2 <= len(ft) <= 30 and ft not in requested_fields:
                requested_fields.append(ft)
    m_inc = re.search(r"\binclude\s+([a-z0-9,\s-]+?)(?=\.|$)", gl)
    if m_inc:
        for fp in re.split(r"\s*,\s*|\s+\band\b\s+", m_inc.group(1)):
            ft = fp.strip(" .,:;")
            if ft and 2 <= len(ft) <= 32 and ft not in requested_fields:
                requested_fields.append(ft)
    for known_f in ("description", "programming language", "stars", "forks", "authors", "tags", "price", "release", "platform", "duration", "topics", "certificate", "flight number", "stops", "location", "guest rating", "amenities"):
        if known_f in gl and known_f not in requested_fields:
            requested_fields.append(known_f)

    travel_params: Dict[str, Any] = {}
    if objective_type == "travel_search":
        from backend.flights.flight_engine import resolve_airport_code
        m_route = re.search(
            r"\bfrom\s+([A-Za-z][A-Za-z\s-]{1,25}?)\s+to\s+([A-Za-z][A-Za-z\s-]{1,25}?)(?=\s+(?:for|on|in|under|below|with|returning|departing|next\s+(?:month|week)|this\s+(?:week|weekend)|tomorrow|today)\b|[,.!?]|$)",
            raw,
            flags=re.IGNORECASE,
        )
        if not m_route:
            m_route = re.search(
                r"(?:^|\b(?:flights?\s+(?:from|between)|fly\s+from|find|search|book|show|compare)\s+)(?:flights?\s+)?([A-Za-z][A-Za-z\s-]{1,25}?)\s+to\s+([A-Za-z][A-Za-z\s-]{1,25}?)(?=\s+(?:for|on|in|under|below|with|returning|departing|next\s+(?:month|week)|this\s+(?:week|weekend)|tomorrow|today)\b|[,.!?]|$)",
                raw,
                flags=re.IGNORECASE,
            )
        if not m_route:
            m_route = re.search(
                r"\b([A-Za-z][A-Za-z\s-]{1,25}?)\s+se\s+([A-Za-z][A-Za-z\s-]{1,25}?)(?=\s+(?:ke\s+liye|for|on|ko|mein|under)\b|[,.!?]|$)",
                raw,
                flags=re.IGNORECASE,
            )
        if m_route:
            orig_s = re.sub(r"^(?:mujhe|find|search|book|show|cheapest|direct|non-stop|flights?\s+(?:from|for)?|a\s+flight\s+from)\s+", "", m_route.group(1).strip(), flags=re.I).strip()
            dest_s = re.sub(r"\s+(?:next\s+(?:month|week)|this\s+(?:week|weekend)|tomorrow|today)\s*$", "", m_route.group(2).strip(), flags=re.I).strip()
            travel_params["origin"] = orig_s
            travel_params["destination"] = dest_s
            travel_params["origin_code"] = resolve_airport_code(orig_s)
            travel_params["dest_code"] = resolve_airport_code(dest_s)
            subjects = [orig_s.lower(), dest_s.lower()]

        m_date = re.search(
            r"\b(?:for|on|ko)?\s*((?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2}(?:,?\s*\d{4})?|\d{1,2}\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)(?:\s+\d{4})?|\d{4}-\d{2}-\d{2})\b",
            raw,
            flags=re.IGNORECASE,
        )
        if m_date:
            travel_params["date"] = m_date.group(1).strip()
        else:
            from datetime import datetime as _dt_rel, timedelta as _td_rel
            _now_d = _dt_rel.now().date()
            if "tomorrow" in gl or re.search(r"\bkal\b", gl):
                travel_params["date"] = (_now_d + _td_rel(days=1)).isoformat()
                travel_params["date_window_label"] = f"Tomorrow ({travel_params['date']})"
            elif "today" in gl or re.search(r"\baaj\b", gl):
                travel_params["date"] = _now_d.isoformat()
                travel_params["date_window_label"] = f"Today ({travel_params['date']})"
            elif "next week" in gl:
                _nw = _now_d + _td_rel(days=7)
                travel_params["date"] = _nw.isoformat()
                travel_params["date_window_label"] = f"Next week (searched {_nw.isoformat()})"
            elif "next month" in gl:
                _nm_y = _now_d.year + (1 if _now_d.month == 12 else 0)
                _nm_m = 1 if _now_d.month == 12 else _now_d.month + 1
                _nm_d = _now_d.replace(year=_nm_y, month=_nm_m, day=15)
                travel_params["date"] = _nm_d.isoformat()
                travel_params["date_window_label"] = f"Next month (searched {_nm_d.isoformat()})"
            elif "this weekend" in gl:
                _days_sat = (5 - _now_d.weekday()) % 7 or 7
                _sat = _now_d + _td_rel(days=_days_sat)
                travel_params["date"] = _sat.isoformat()
                travel_params["date_window_label"] = f"This weekend (searched {_sat.isoformat()})"

        m_ret = re.search(
            r"\b(?:returning|return(?:\s+on)?)\s+((?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2}(?:,?\s*\d{4})?|\d{1,2}\s+[A-Za-z]{3,9}(?:\s+\d{4})?|\d{4}-\d{2}-\d{2})\b",
            raw,
            flags=re.IGNORECASE,
        )
        if m_ret:
            travel_params["return_date"] = m_ret.group(1).strip()
        travel_params["trip_type"] = "round-trip" if ("round-trip" in gl or "round trip" in gl or travel_params.get("return_date")) else "one-way"

        m_pax = re.search(r"\b(\d+)\s*(?:passengers?|adults?|travelers?|travellers?)\b", gl)
        travel_params["passengers"] = int(m_pax.group(1)) if m_pax else 1

        cabin = "Economy"
        if "business" in gl:
            cabin = "Business"
        elif "first class" in gl:
            cabin = "First"
        elif "premium economy" in gl:
            cabin = "Premium Economy"
        travel_params["cabin_class"] = cabin
        travel_params["direct_only"] = any(k in gl for k in ("direct", "non-stop", "nonstop"))
        if "cheapest" in gl or "lowest price" in gl:
            travel_params["preference"] = "cheapest"

    # 7. Clean search query & weather/official overrides
    prefer_official = any(k in gl for k in ("official", "documentation", "docs"))
    is_latest_version = any(k in gl for k in ("latest", "current", "newest")) and any(k in gl for k in ("version", "release"))
    is_course_list = bool(requested_count and any(k in gl for k in ("course", "courses", "tutorial", "tutorials", "class", "classes")))
    intent_subtype = (
        "latest_version" if is_latest_version
        else ("official_docs" if prefer_official else ("course_list" if is_course_list else objective_type))
    )
    weather_params: Dict[str, Any] = {}
    if objective_type == "weather":
        w_locs: List[str] = []
        # 1) Multi-city comparison: "Compare today's weather in Bengaluru, Ranchi and Delhi" / "Mumbai aur Pune ka mausam compare karo"
        m_cmp_w = re.search(
            r"(?:\bcompare\s+(?:today'?s\s+|tomorrow'?s\s+|the\s+)?(?:weather\s+(?:of|in|between)\s+)?|^)([A-Za-z][A-Za-z\s,.-]{1,65}?)\s+(?:and|vs\.?|versus|aur)\s+([A-Za-z][A-Za-z\s,.-]{1,35}?)(?=\s*(?:ka\s+mausam|ki\s+weather|weather|temperature|forecast|mausam|compare|\?|\.|,|today|tomorrow|$))",
            raw,
            flags=re.IGNORECASE,
        )
        if m_cmp_w:
            raw_parts = re.split(r"\s*,\s*", m_cmp_w.group(1)) + [m_cmp_w.group(2)]
            for g in raw_parts:
                c_g = re.sub(r"\b(?:today'?s|tomorrow'?s|weather|temperature|forecast|mausam|compare|the|of|in|between)\b", " ", g, flags=re.I)
                c_g = re.sub(r"\s+", " ", c_g).strip(" .,?!")
                if c_g and c_g.lower() not in [x.lower() for x in w_locs]:
                    w_locs.append(c_g)
        if not w_locs:
            m_clar = re.search(r"\.\s*([A-Za-z][A-Za-z\s,.-]{1,40})\s*$", raw)
            if m_clar:
                cand_w = re.sub(r"\b(?:for|in|at|city|location|today|tomorrow|weather|forecast)\b", " ", m_clar.group(1), flags=re.I)
                cand_w = re.sub(r"\s+", " ", cand_w).strip(" .,?!")
                if cand_w and cand_w.lower() not in ("weather", "forecast", "today", "tomorrow"):
                    w_locs = [c.strip() for c in re.split(r"\s*,\s*|\s+and\s+", cand_w) if c.strip()]
            # 2) "in <City>", "for <City>", "at <City>"
            m_loc = re.search(
                r"\b(?:in|for|at|of)\s+([A-Za-z][A-Za-z\s.-]{1,40}?)(?=\s*(?:today|tomorrow|this\s+week|for\s+\d+|including\b|with\b|covering\b|showing\b|featuring\b|and\b|,|\?|\.|!|$))",
                raw,
                flags=re.IGNORECASE,
            )
            if not m_loc:
                # 3) Hindi/Hinglish: "Kal Ranchi mein baarish hogi kya?" / "Bengaluru ka mausam batao"
                cleaned_loc = re.sub(
                    r"^(?:mujhe|aaj|kal|parso|abhi|please|pls|kindly|can\s+you|could\s+you|tell\s+me|show|find|check|get|what\s+is|batao|dikhao)\s+",
                    "",
                    raw.strip(),
                    flags=re.IGNORECASE,
                ).strip()
                cleaned_loc = re.sub(
                    r"^(?:mujhe|aaj|kal|parso|abhi|please|pls|kindly|tell\s+me)\s+",
                    "",
                    cleaned_loc,
                    flags=re.IGNORECASE,
                ).strip()
                m_loc = re.search(r"^([A-Za-z][A-Za-z\s,.-]{1,30}?)\s+(?:ka|ki|ke|mein|me)\b", cleaned_loc, flags=re.IGNORECASE)
            if m_loc:
                loc_str = re.sub(r"\b(?:weather|temperature|forecast|mausam|today|tomorrow|hourly|seven-day|7-day|rain|baarish)\b", " ", m_loc.group(1), flags=re.I)
                loc_str = re.sub(r"\s+", " ", loc_str).strip(" .,?!")
                if loc_str:
                    w_locs.append(loc_str)

        timeframe = "current"
        if any(k in gl for k in ("7-day", "7 day", "seven-day", "seven day", "week", "weekly")):
            timeframe = "7day"
        elif "hourly" in gl or "hour by hour" in gl:
            timeframe = "hourly"
        elif "tomorrow" in gl or re.search(r"\bkal\b", gl):
            timeframe = "tomorrow"
        elif "today" in gl or re.search(r"\baaj\b", gl):
            timeframe = "today"

        weather_params = {
            "locations": w_locs,
            "timeframe": timeframe,
            "day_offset": 1 if ("tomorrow" in gl or re.search(r"\bkal\b", gl)) else 0,
            "is_comparison": len(w_locs) >= 2,
            "wants_rain": any(k in gl for k in ("rain", "baarish", "barish", "umbrella", "precipitation")),
        }
        if w_locs:
            subjects = [l.lower() for l in w_locs]
            search_query = f"weather {', '.join(w_locs)}"
        else:
            search_query = "current weather"
    max_budget = None
    min_budget = None
    m_range = re.search(r"(?:₹|rs\.?|inr|\$|usd|€)?\s*([\d,]+)\s*(?:(k|hazaar|thousand)\b\s*)?(?:[-–]|\bto\b)\s*(?:₹|rs\.?|inr|\$|usd|€)?\s*([\d,]+)\s*(?:(k|hazaar|thousand)\b)?", gl, flags=re.I)
    if m_range:
        try:
            v1 = float(m_range.group(1).replace(",", "")) * (1000.0 if m_range.group(2) else 1.0)
            v2 = float(m_range.group(3).replace(",", "")) * (1000.0 if m_range.group(4) else 1.0)
            if v2 >= 100:
                min_budget, max_budget = min(v1, v2), max(v1, v2)
        except Exception:
            pass
    if max_budget is None:
        m_bud = re.search(r"(?:₹|rs\.?|inr|\$|usd|€)?\s*([\d,]+(?:\.\d+)?)\s*(?:(k|hazaar|thousand|lakh)\b\s*)?(?:ke\s+andar|tak|or\s+less|budget)", gl, flags=re.I)
        if not m_bud:
            m_bud = re.search(r"(?:under|below|less\s+than|max(?:imum)?|within|upto|up\s+to|ke\s+andar|budget(?:\s+of)?)\s*(?:₹|rs\.?|inr|\$|usd|€)?\s*([\d,]+(?:\.\d+)?)\s*(?:(k|hazaar|thousand|lakh)\b)?", gl, flags=re.I)
        if m_bud:
            try:
                mult = 100000.0 if (m_bud.group(2) or "").lower() == "lakh" else (1000.0 if m_bud.group(2) else 1.0)
                cand_b = float(m_bud.group(1).replace(",", "")) * mult
                if cand_b >= 50:
                    max_budget = cand_b
            except Exception:
                max_budget = None
    if max_budget is not None and f"budget_max:{int(max_budget)}" not in constraints:
        constraints.append(f"budget_max:{int(max_budget)}")

    if objective_type == "shopping":
        sq_parts: List[str] = []
        for p_tok in (shop_color, shop_fit, shop_material, product_subtype or (subjects[0] if subjects else "")):
            if p_tok and p_tok not in sq_parts:
                sq_parts.append(p_tok)
        if max_budget is not None:
            sq_parts.append(f"under {int(max_budget)}")
        if market == "IN":
            sq_parts.append("India")
        sq_parts.extend(["buy online", "price"])
        search_query = " ".join(sq_parts).strip()

    currency = None
    if any(k in gl for k in ("₹", "rs.", "rs ", "inr", "rupees", "hazaar", "lakh", "india", "ke andar")):
        currency = "INR"
    elif any(k in gl for k in ("$", "usd", "dollar")):
        currency = "USD"
    elif any(k in gl for k in ("€", "eur", "euro")):
        currency = "EUR"

    market = "IN" if (currency == "INR" or any(k in gl for k in ("india", "indian", "flipkart", "amazon.in", "ke andar", "chahiye", "dikhao", "dhundh"))) else None
    wants_comparison = any(k in gl for k in ("compare", "comparing", "comparison", " vs ", " versus "))
    wants_recommendation = any(k in gl for k in ("best", "recommend", "suggest", "suitable", "achhe", "achha", "good "))
    requires_image = any(k in gl for k in ("image", "images", "photo", "photos", "picture", "pictures"))

    if objective_type == "shopping":
        # Build clean, concise product search query from structured attributes instead of raw Hinglish sentences
        sq_bits: List[str] = []
        for tok in (shop_color, shop_fit, shop_material, product_subtype or (subjects[0] if subjects else "")):
            if tok and tok not in sq_bits:
                sq_bits.append(tok)
        for rf in required_features[:2]:
            if rf not in " ".join(sq_bits):
                sq_bits.append(rf)
        if max_budget is not None:
            sq_bits.append(f"under {int(max_budget)} {currency or 'INR'}")
        elif currency == "INR":
            sq_bits.append("INR")
        if market == "IN":
            sq_bits.append("India")
        search_query = " ".join(sq_bits).strip()
    elif objective_type == "hotel_search":
        h_dest = hotel_params.get("destination") or ""
        h_cat = hotel_params.get("hotel_category") or ""
        h_amens = " ".join(hotel_params.get("required_amenities") or [])
        h_bud = f"under {int(max_budget)} {currency or 'INR'}" if max_budget is not None else ""
        search_query = re.sub(
            r"\s+",
            " ",
            f"{h_dest} {h_cat} hotels {h_amens} {h_bud} booking tariff".strip(),
        )
    elif objective_type == "travel_search" and travel_params.get("origin") and travel_params.get("destination"):
        oc = travel_params.get("origin_code") or ""
        dc = travel_params.get("dest_code") or ""
        dir_tok = "nonstop direct" if travel_params.get("direct_only") else ""
        search_query = f"flights {travel_params['origin']} {oc} to {travel_params['destination']} {dc} {travel_params.get('date', '')} {dir_tok} schedule fare".strip()
    elif prefer_official and subjects:
        search_query = f"{' '.join(subjects)} documentation".strip()
    elif is_latest_version and subjects:
        search_query = f"{' '.join(subjects)} latest version release".strip()
    elif objective_type == "comparison" and len(subjects) >= 2:
        search_query = f"{subjects[0]} {' '.join(required_topics[:2])}".strip()
    elif subjects and required_topics:
        search_query = f"{' '.join(subjects)} {' '.join(required_topics[:3])}".strip()
    elif subjects:
        search_query = " ".join(subjects).strip()
    else:
        search_query = re.sub(r"https?://\S+", "", raw).strip()

    # Avoid leading "beginner" / "beginner-friendly" which triggers dictionary cards on search engines
    m_beg = re.match(r"^(?:beginner[- ]friendly|beginner)\s+(.+)$", search_query, flags=re.IGNORECASE)
    if m_beg:
        search_query = f"{m_beg.group(1).strip()} for beginners"

    requires_sources = objective_type in ("research", "comparison", "summarization", "extraction", "travel_search", "weather", "shopping", "hotel_search") and not bool(target_url and target_url == "about:blank")
    completion_criteria: List[str] = []
    if subjects:
        completion_criteria.append(f"Result must address subject(s): {', '.join(subjects)}")
    if required_topics:
        completion_criteria.append(f"Result must cover required topics: {', '.join(required_topics)}")
    if requested_fields:
        completion_criteria.append(f"Extract requested fields: {', '.join(requested_fields)}")
    if requested_count:
        completion_criteria.append(f"Extract {requested_count} verified distinct records")
    if requires_sources:
        completion_criteria.append("Support deliverable with relevant source evidence")

    all_urls = [u.rstrip(".,;:!?") for u in re.findall(r"https?://[^\s<>\"'\)\]]+", raw)]
    fallback_urls = [u for u in all_urls[1:] if u != (target_url or "")]
    expected_verification_text = None
    m_exp = re.search(r"\b(?:displays?|shows?|contains?|renders?)\s+[`'\"]?([A-Za-z0-9_.-]{3,40})[`'\"]?", raw)
    if m_exp:
        expected_verification_text = m_exp.group(1).strip(".,;:!?")

    # Education-specific normalized constraints
    free_only = bool(is_course_list or any(k in gl for k in ("course", "courses", "tutorial", "tutorials", "learn", "seekhna"))) and (
        "free" in gl or "muft" in gl
    )
    completely_free = any(k in gl for k in ("completely free", "100% free", "totally free", "fully free"))
    requires_free_certificate = ("certificate" in gl or "certificates" in gl or "cert" in gl) and ("free" in gl)
    difficulty = None
    if any(k in gl for k in ("absolute beginner", "bilkul basic", "from scratch", "zero experience", "complete beginner")):
        difficulty = "Absolute Beginner"
    elif "beginner" in gl or "basic" in gl:
        difficulty = "Beginner"
    elif "intermediate" in gl:
        difficulty = "Intermediate"
    elif "advanced" in gl:
        difficulty = "Advanced"
    course_subject = None
    if is_course_list or any(k in gl for k in ("course", "courses", "tutorial", "tutorials", "seekhna", "learn")):
        first_sent = re.split(r"[.?!]|\binclude\b|\bcompare\b|\brecommend\b|\bexclude\b|\bexcluding\b", gl, maxsplit=1)[0]
        # Strip negative prerequisite clauses ("with no programming or networking knowledge", "without calculus prerequisites") before extracting subject
        first_sent = re.sub(r"\b(?:with\s+no|without|no)\s+[a-z0-9,\s/-]+?(?:knowledge|experience|prerequisites?|required)\b", " ", first_sent, flags=re.IGNORECASE)
        subj_clean = re.sub(
            r"\b(?:find|show|give|me|mujhe|please|top|best|three|four|five|\d+|genuinely|completely|totally|fully|100%|free|courses?|tutorials?|classes?|programs?|for|absolute|beginners?|bilkul|basic|se|seekhne|seekhna|ke|liye|dhundh|do|batao|with|certificates?|online|in|english|hindi|and|or|no|without|prerequisites?|knowledge|experience|required)\b",
            " ",
            first_sent,
        )
        subj_clean = re.sub(r"\s+", " ", subj_clean).strip(" .,?!")
        if len(subj_clean) >= 2:
            course_subject = subj_clean
            subjects = [course_subject]
            search_query = f"{'free ' if free_only else ''}{course_subject} course{' for beginners' if difficulty else ''}".strip()

    # Research subtopics & source count (English + Hindi/Hinglish)
    if any(k in gl for k in ("how it works", "working principle", "working principles")) and "working principles" not in required_topics:
        required_topics.append("working principles")
    if any(k in gl for k in ("fayde", "advantages", "pros", "benefits")) and "advantages" not in required_topics:
        required_topics.append("advantages")
    if any(k in gl for k in ("nuksan", "disadvantages", "cons", "drawbacks")) and "disadvantages" not in required_topics:
        required_topics.append("disadvantages")
    if "limitations" in gl and "limitations" not in required_topics:
        required_topics.append("limitations")
    if any(k in gl for k in ("applications", "upayog", "use cases", "use-cases")) and "applications" not in required_topics and "use cases" not in required_topics:
        required_topics.append("applications")
    if "environmental impact" in gl and "environmental impact" not in required_topics:
        required_topics.append("environmental impact")
    if any(k in gl for k in ("future opportunities", "future scope", "future outlook")) and "future opportunities" not in required_topics:
        required_topics.append("future opportunities")
    if "conclusion" in gl and "conclusion" not in required_topics:
        required_topics.append("conclusion")
    required_sources = 1 if target_url else 2
    m_src = re.search(r"\b(\d+|one|two|three|four|five)\s+(?:reliable\s+|official\s+|authoritative\s+|independent\s+)?sources?\b", gl)
    if m_src:
        st_tok = m_src.group(1)
        st_val = int(st_tok) if st_tok.isdigit() else num_words.get(st_tok, 2)
        if 1 <= st_val <= 6:
            required_sources = st_val

    if objective_type in ("research", "summarization") and not target_url and not is_course_list and not is_latest_version:
        if subjects:
            search_query = f"{' '.join(subjects[:2])} {' '.join(required_topics[:3])}".strip()[:120]
        else:
            rq_clean = re.sub(
                r"\b(?:kya\s+hai|aur|iske|ke\s+baare\s+mein|batao|samjhao|dhundh|karo|explain|research|summarize|what\s+is|tell\s+me\s+about|in\s+simple\s+words|using|sources?|reliable|official)\b",
                " ",
                no_url,
                flags=re.IGNORECASE,
            )
            rq_clean = re.sub(r"\s+", " ", rq_clean).strip(" .,?!")
            if len(rq_clean) >= 3:
                search_query = rq_clean[:120]

    ledger_items: List[Dict[str, Any]] = []
    if max_budget is not None:
        ledger_items.append({"id": "budget", "category": "mandatory", "label": f"Max budget {int(max_budget)} {currency or 'INR'}", "status": "UNVERIFIED"})
    for ex in excluded_attributes + excluded_prerequisites + excluded_brands:
        ledger_items.append({"id": f"excl_{ex}", "category": "exclusion", "label": f"Exclude {ex}", "status": "UNVERIFIED"})
    for rf in required_features:
        ledger_items.append({"id": f"feat_{rf}", "category": "mandatory", "label": f"Feature: {rf}", "status": "UNVERIFIED"})
    if requested_count:
        ledger_items.append({"id": "count", "category": "quantity", "label": f"Requested count: {requested_count}", "status": "UNVERIFIED"})
    if wants_comparison:
        ledger_items.append({"id": "comparison", "category": "comparison", "label": "Comparison table", "status": "UNVERIFIED"})
    if wants_recommendation:
        ledger_items.append({"id": "recommendation", "category": "recommendation", "label": "Best-value / learning-order recommendation", "status": "UNVERIFIED"})

    approval_required = bool(
        re.search(
            r"\b(?:wait\s+for\s+(?:my|user|human)\s+(?:approval|permission|confirmation)|"
            r"ask\s+(?:me\s+)?before\s+(?:proceeding|opening|continuing|booking|buying|submitting|going)|"
            r"let\s+me\s+(?:confirm|approve)\s+first|confirm\s+with\s+me\s+first|"
            r"before\s+(?:proceeding|opening|going|continuing)\s+(?:to\s+)?(?:the\s+)?official|"
            r"require(?:s)?\s+(?:my|human|explicit)\s+approval|approval\s+before\s+(?:proceeding|opening|handoff)|"
            r"meri\s+permission\s+ka\s+wait\s+karo|pehle\s+mujhse\s+(?:confirm|puch|puchh)\s*(?:karo|lena)|"
            r"mujhse\s+puch\s+ke|bina\s+(?:meri\s+)?(?:approval|permission)\s+ke\s+(?:mat|na))\b",
            gl,
        )
    )
    human_review_requested = bool(
        approval_required
        or re.search(
            r"\b(?:prepare\s+(?:it|them|this|the\s+(?:details?|course|product|hotel|flight|result|option))?\s*for\s+human\s+review|"
            r"human\s+review|human[- ]in[- ]the[- ]loop|review\s+card|aegis\s+review|review\s+ke\s+liye\s+prepare)\b",
            gl,
        )
    )
    review_mode = "approval_required" if approval_required else ("review_only" if human_review_requested else None)

    if human_review_requested:
        ledger_items.append({"id": "human_review", "category": "approval", "label": "Prepare Aegis human review", "status": "UNVERIFIED"})
    if approval_required:
        ledger_items.append({"id": "explicit_approval", "category": "approval", "label": "Wait for explicit user approval before handoff", "status": "UNVERIFIED"})

    requirement_ledger = {
        "objective": search_query or raw[:120],
        "domain": objective_type,
        "entity_category": product_subtype or ("course" if is_course_list else objective_type),
        "requested_count": requested_count,
        "mandatory_fields": requested_fields[:],
        "mandatory_constraints": constraints[:] + mandatory_attributes[:] + [f"feature:{rf}" for rf in required_features],
        "preferred_attributes": [],
        "exclusions": {
            "attributes": excluded_attributes[:],
            "prerequisites": excluded_prerequisites[:],
            "brands": excluded_brands[:],
        },
        "budget": max_budget,
        "currency": currency,
        "location": (
            (weather_params.get("locations") or [None])[0]
            or hotel_params.get("destination")
            or travel_params.get("destination")
        ),
        "dates": (
            f"{hotel_params.get('check_in', '')} {hotel_params.get('check_out', '')}".strip()
            or travel_params.get("date")
            or None
        ),
        "output_format": requested_format,
        "wants_comparison": wants_comparison,
        "wants_recommendation": wants_recommendation,
        "requires_sources": requires_sources,
        "required_sources": required_sources,
        "requested_subtopics": required_topics[:],
        "human_review_requested": human_review_requested,
        "approval_required": approval_required,
        "review_mode": review_mode,
        "items": ledger_items,
    }

    # 9. Cross-domain sub-objectives, follow-up detection, clarification & assumptions
    sub_objectives: List[Dict[str, Any]] = []
    if _cross_depth == 0:
        clauses = [c.strip() for c in re.split(r"\s+(?:and\s+(?:also\s+)?|aur\s+)\s*", raw, flags=re.I) if len(c.strip()) >= 8]
        if len(clauses) >= 2:
            sub_contracts = [build_intent_contract(cl, target_url=target_url, _cross_depth=1) for cl in clauses[:3]]
            distinct_types = {sc.get("objective_type") for sc in sub_contracts if sc.get("objective_type") not in (None, "action")}
            if len(distinct_types) >= 2:
                for idx_s, sc in enumerate(sub_contracts, 1):
                    sub_objectives.append({
                        "id": f"sub_{idx_s}",
                        "objective_type": sc.get("objective_type"),
                        "sub_goal": sc.get("original_request"),
                        "contract": sc,
                    })

    follow_up_type: Optional[str] = None
    follow_up_params: Dict[str, Any] = {}
    if any(k in gl for k in ("remove the expensive", "remove expensive", "exclude expensive", "cheaper ones only", "filter out expensive")):
        follow_up_type = "remove_expensive"
    elif re.search(r"\bcompare\s+(?:the\s+)?(?:first|1st)\s+and\s+(?:third|3rd|second|2nd)\b", gl):
        follow_up_type = "compare_indices"
        follow_up_params["indices"] = [0, 2] if ("third" in gl or "3rd" in gl) else [0, 1]
    elif any(k in gl for k in ("explain the previous", "previous result in hindi", "in hindi", "hindi mein samjhao")):
        follow_up_type = "explain_hindi"
    elif any(k in gl for k in ("same specifications", "same specs", "similar alternatives", "alternatives with")):
        follow_up_type = "same_spec_alternatives"
    elif re.search(r"\b(?:change|switch)\s+(?:the\s+)?destination\s+to\s+([a-z\s]{2,25})", gl):
        follow_up_type = "change_destination"
        m_cd = re.search(r"\b(?:change|switch)\s+(?:the\s+)?destination\s+to\s+([a-z\s]{2,25})", gl)
        if m_cd:
            follow_up_params["new_destination"] = m_cd.group(1).strip(" .,?!")

    needs_clarification = False
    clarification_question: Optional[str] = None
    if not follow_up_type and not target_url:
        if objective_type == "travel_search" and not travel_params.get("destination"):
            needs_clarification = True
            clarification_question = "Which departure and destination cities (and travel date, if any) would you like to search for?"
        elif objective_type == "weather" and not weather_params.get("locations"):
            needs_clarification = True
            clarification_question = "Which city or location would you like the weather forecast for?"
        elif objective_type == "hotel_search" and not hotel_params.get("destination"):
            needs_clarification = True
            clarification_question = "Which city or destination are you looking for hotels in?"
        elif objective_type == "comparison" and len([s for s in subjects if s not in ("these", "those", "them", "this", "that")]) < 2:
            needs_clarification = True
            clarification_question = "Which two or more items, technologies, or options would you like me to compare, and on what criteria?"
        elif objective_type == "research" and (
            not subjects or all(s in ("something", "anything", "topic", "this", "that", "it", "for me", "something for me") for s in subjects)
        ):
            needs_clarification = True
            clarification_question = "What specific topic or question would you like me to research?"
        elif objective_type == "shopping" and max_budget is None and min_budget is None and not shop_color and not shop_fit and not shop_material and not shop_size and len(raw.split()) <= 5 and not re.search(
            r"\b(?:for|gaming|coding|programming|student|office|best|cheapest|top)\b", gl
        ):
            subj_lbl = subjects[0] if subjects else "product"
            needs_clarification = True
            clarification_question = f"What budget range, use case, or key specifications would you like for the {subj_lbl}?"

    assumptions: List[str] = []
    if objective_type == "hotel_search" and hotel_params.get("is_default_guests"):
        assumptions.append("Assumed 2 guests and 1 room since not explicitly specified.")
    if objective_type == "travel_search" and travel_params.get("date_window_label"):
        assumptions.append(f"Resolved relative travel date to {travel_params['date_window_label']}.")

    return {
        "original_request": orig_raw,
        "normalized_request": raw,
        "objective_type": objective_type,
        "primary_objective": search_query or orig_raw[:120],
        "sub_objectives": sub_objectives,
        "is_cross_domain": len(sub_objectives) >= 2,
        "follow_up_type": follow_up_type,
        "follow_up_params": follow_up_params,
        "needs_clarification": needs_clarification,
        "clarification_question": clarification_question,
        "assumptions": assumptions,
        "dependencies": [so["id"] for so in sub_objectives],
        "expected_deliverable": (
            "mixed_domain" if len(sub_objectives) >= 2
            else ("weather" if objective_type == "weather"
            else ("flight_results" if objective_type == "travel_search"
            else ("hotel_results" if objective_type == "hotel_search"
            else ("research_report" if objective_type in ("research", "comparison")
            else ("markdown" if objective_type == "conceptual_explanation" else "structured_entities")))))
        ),
        "intent_subtype": intent_subtype,
        "subjects": subjects,
        "required_topics": required_topics,
        "requested_fields": requested_fields,
        "travel_params": travel_params,
        "hotel_params": hotel_params,
        "weather_params": weather_params,
        "requirement_ledger": requirement_ledger,
        "prefer_official": prefer_official,
        "requested_count": requested_count,
        "requested_format": requested_format,
        "constraints": constraints,
        "min_budget": min_budget,
        "max_budget": max_budget,
        "currency": currency,
        "market": market,
        "wants_comparison": wants_comparison,
        "wants_recommendation": wants_recommendation,
        "human_review_requested": human_review_requested,
        "approval_required": approval_required,
        "review_mode": review_mode,
        "requires_image": requires_image,
        "required_sources": required_sources,
        "product_subtype": product_subtype,
        "color": shop_color,
        "fit": shop_fit,
        "material": shop_material,
        "size": shop_size,
        "excluded_brands": excluded_brands,
        "excluded_attributes": excluded_attributes,
        "excluded_prerequisites": excluded_prerequisites,
        "required_features": required_features,
        "mandatory_attributes": mandatory_attributes,
        "free_only": free_only,
        "completely_free": completely_free,
        "requires_free_certificate": requires_free_certificate,
        "difficulty": difficulty,
        "course_subject": course_subject,
        "requires_sources": requires_sources,
        "search_query": search_query,
        "completion_criteria": completion_criteria,
        "all_urls": all_urls,
        "fallback_urls": fallback_urls,
        "expected_verification_text": expected_verification_text,
    }


def build_structured_result(
    task_id: str,
    status: TaskStatus,
    title: str,
    summary: Optional[str] = None,
    evidence: Optional[List[Any]] = None,
    steps: Optional[List[Any]] = None,
    duration_ms: float = 0.0,
    error_message: Optional[str] = None,
    extracted_data: Optional[Dict[str, Any]] = None,
    deliverable: Optional[Dict[str, Any]] = None,
    verification_checks: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build the unified structured result object rendered by the frontend Result Card."""
    raw = status.value if hasattr(status, "value") else str(status)
    if raw == TaskStatus.COMPLETED.value:
        card_status = "Success"
    elif raw == TaskStatus.PARTIALLY_COMPLETED.value:
        card_status = "Partial"
    elif raw in (
        TaskStatus.AWAITING_APPROVAL.value,
        TaskStatus.AWAITING_CONFIRMATION.value,
        TaskStatus.AWAITING_CLARIFICATION.value,
        TaskStatus.CLARIFICATION_REQUIRED.value,
        TaskStatus.NEEDS_USER_INPUT.value,
        TaskStatus.PAUSED_BY_USER.value,
    ):
        card_status = "Needs you"
    elif raw == TaskStatus.BLOCKED.value:
        card_status = "Refused"
    else:
        card_status = "Failed"

    fields: List[Dict[str, Any]] = []
    if isinstance(extracted_data, dict):
        skip_keys = {
            "final_summary", "raw_text", "screenshot", "page_text",
            "deliverable", "deliverable_records", "page_metadata",
            "verification_checks", "requirements", "sources", "files",
        }
        for k, v in extracted_data.items():
            if k in skip_keys or v is None or v == "":
                continue
            val_str = v if isinstance(v, str) else str(v)
            fields.append({"label": str(k).replace("_", " ").title(), "value": val_str[:300], "source": "extracted"})

    sources: List[Dict[str, str]] = []
    seen_urls = set()
    cortex_meta: Dict[str, Any] = {}
    for ev in (evidence or [])[:25]:
        ev_type = getattr(ev, "evidence_type", None) or (ev.get("evidence_type") if isinstance(ev, dict) else None) or ""
        ev_title = getattr(ev, "source_title", None) or (ev.get("source_title") if isinstance(ev, dict) else None) or "Source"
        ev_url = getattr(ev, "source_url", None) or (ev.get("source_url") if isinstance(ev, dict) else None) or ""
        ev_content = getattr(ev, "content", None) or (ev.get("content") if isinstance(ev, dict) else None) or ""
        if ev_type == "cortex_metadata" and ev_content:
            try:
                import json
                parsed_meta = json.loads(ev_content)
                if isinstance(parsed_meta, dict):
                    cortex_meta = parsed_meta
            except Exception:
                pass
            continue
        if ev_type == "deliverable" and deliverable is None and ev_content:
            try:
                import json
                deliverable = json.loads(ev_content)
            except Exception:
                pass
            continue
        if ev_type == "verification_checks" and verification_checks is None and ev_content:
            try:
                import json
                verification_checks = json.loads(ev_content)
            except Exception:
                pass
            continue
        if ev_url and ev_url not in seen_urls:
            # Never inject placeholder Wikipedia/MDN citations into shopping results
            if ev_type == "citation" and any(ph in ev_url.lower() for ph in ("en.wikipedia.org", "developer.mozilla.org")):
                if isinstance(deliverable, dict) and deliverable.get("entity_type") == "product":
                    continue
                if cortex_meta.get("intent_contract", {}).get("objective_type") == "shopping":
                    continue
            seen_urls.add(ev_url)
            sources.append({"title": str(ev_title)[:100], "url": str(ev_url)})

    if not sources and isinstance(deliverable, dict):
        d_urls = list(deliverable.get("sources") or ([] if not deliverable.get("source_url") else [deliverable.get("source_url")]))
        for it in (deliverable.get("items") or []):
            if isinstance(it, dict):
                u_it = it.get("source_url") or it.get("link") or it.get("url")
                if u_it:
                    d_urls.append(u_it)
        for u in d_urls:
            if isinstance(u, str) and u.startswith("http") and u not in seen_urls:
                seen_urls.add(u)
                sources.append({"title": "Inspected Source", "url": u})

    formatted_steps: List[Dict[str, Any]] = []
    for st in (steps or []):
        if isinstance(st, dict):
            formatted_steps.append({
                "sequence": st.get("sequence", 0),
                "action_type": st.get("action_type", ""),
                "summary": st.get("action_summary") or st.get("actual_result") or st.get("description") or "",
                "status": st.get("status", ""),
                "duration_ms": float(st.get("duration_ms", 0.0) or 0.0),
            })
        else:
            st_dur = 0.0
            s_at = getattr(st, "started_at", None)
            c_at = getattr(st, "completed_at", None)
            if s_at and c_at:
                try:
                    t0 = datetime.fromisoformat(s_at.replace("Z", "+00:00"))
                    t1 = datetime.fromisoformat(c_at.replace("Z", "+00:00"))
                    st_dur = round(max(0.0, (t1 - t0).total_seconds() * 1000.0), 2)
                except Exception:
                    st_dur = 0.0
            formatted_steps.append({
                "sequence": getattr(st, "sequence", 0),
                "action_type": getattr(st, "action_type", ""),
                "summary": getattr(st, "action_summary", None) or getattr(st, "actual_result", None) or "",
                "status": getattr(st, "status", ""),
                "duration_ms": st_dur,
            })

    def _sanitize_err_msg(msg: Optional[str]) -> str:
        s = (msg or "").strip()
        if not s:
            return ""
        if "Page.goto:" in s or "Call log:" in s:
            if "ERR_CONNECTION_RESET" in s:
                return "Target site reset the connection before products could be loaded."
            if "ERR_TIMED_OUT" in s or "Timeout" in s:
                return "Target site timed out before products could be loaded."
            return "Target site could not be loaded in the browser."
        return s.splitlines()[0][:240]

    final_summary = _sanitize_err_msg(summary) if ("Page.goto:" in (summary or "") or "Call log:" in (summary or "")) else (summary or "").strip()
    if not final_summary:
        clean_err = _sanitize_err_msg(error_message)
        if card_status == "Failed" and clean_err:
            completed_cnt = sum(1 for s in formatted_steps if str(s.get("status", "")).upper() == "COMPLETED")
            final_summary = f"Completed {completed_cnt}/{len(formatted_steps)} steps before stopping: {clean_err}"
        elif card_status == "Needs you":
            final_summary = clean_err or "Waiting for your approval or input before proceeding."
        elif card_status == "Refused":
            final_summary = clean_err or "Action blocked by safety policy."
        else:
            final_summary = f"Completed {len(formatted_steps)} step(s)."

    if deliverable is None and isinstance(extracted_data, dict):
        deliverable = extracted_data.get("deliverable")
    if isinstance(deliverable, dict) and deliverable.get("type") == "research_report" and deliverable.get("citations"):
        sources = [
            {"title": str(c.get("title") or "Source")[:100], "url": str(c.get("url") or "")}
            for c in deliverable["citations"]
            if isinstance(c, dict) and str(c.get("url") or "").startswith("http")
        ]
    elif isinstance(deliverable, dict) and deliverable.get("entity_type") == "product" and deliverable.get("items"):
        bound_urls = set()
        bound_sources: List[Dict[str, str]] = []
        for it in deliverable["items"]:
            if not isinstance(it, dict):
                continue
            for u_cand in (it.get("source_url"), it.get("link")):
                if isinstance(u_cand, str) and u_cand.startswith("http") and u_cand not in bound_urls:
                    bound_urls.add(u_cand)
                    bound_sources.append({"title": str(it.get("seller") or it.get("name") or "Product Source")[:100], "url": u_cand})
        if bound_sources:
            sources = bound_sources
    if verification_checks is None and isinstance(extracted_data, dict):
        verification_checks = extracted_data.get("verification_checks")
    files = extracted_data.get("files", []) if isinstance(extracted_data, dict) else []
    warnings = list(extracted_data.get("warnings", [])) if isinstance(extracted_data, dict) else []
    incomplete_objectives = list(extracted_data.get("incomplete_objectives", [])) if isinstance(extracted_data, dict) else []

    return {
        "task_id": task_id,
        "status": card_status,
        "raw_status": raw,
        "title": title,
        "summary": final_summary,
        "dtype": (deliverable.get("type") or deliverable.get("format")) if isinstance(deliverable, dict) else None,
        "deliverable": deliverable,
        "fields": fields,
        "sources": sources,
        "files": files,
        "warnings": warnings,
        "incomplete_objectives": incomplete_objectives,
        "verification_checks": verification_checks or [],
        "steps": formatted_steps,
        "planned_steps": (extracted_data.get("planned_steps", []) if isinstance(extracted_data, dict) else []) or cortex_meta.get("planned_steps", []),
        "duration_ms": round(float(duration_ms or 0.0), 2),
        "intent_contract": (extracted_data.get("intent_contract") if isinstance(extracted_data, dict) else None) or cortex_meta.get("intent_contract"),
        "entity_schema": (extracted_data.get("entity_schema") if isinstance(extracted_data, dict) else None) or cortex_meta.get("entity_schema"),
        "rejected_sources": (extracted_data.get("rejected_sources", []) if isinstance(extracted_data, dict) else []) or cortex_meta.get("rejected_sources", []),
        "recovery_events": (extracted_data.get("recovery_events", []) if isinstance(extracted_data, dict) else []) or cortex_meta.get("recovery_events", []),
        "aegis_review": (extracted_data.get("aegis_review") if isinstance(extracted_data, dict) else None) or cortex_meta.get("aegis_review"),
    }


class TaskResponse(BaseModel):
    id: str
    instruction: str
    normalized_goal: str
    task_type: TaskType
    status: TaskStatus
    plan: Optional[TaskPlan] = None
    current_step: int = 0
    total_steps: int = 0
    steps: List[TaskStep] = Field(default_factory=list)
    evidence: List[EvidenceItem] = Field(default_factory=list)
    result_summary: Optional[str] = None
    error_message: Optional[str] = None
    created_at: str
    updated_at: str
    completed_at: Optional[str] = None
    sources: List[str] = Field(default_factory=list)
    dtype: Optional[str] = None
    deliverable: Optional[Dict[str, Any]] = None
    structured_result: Optional[Dict[str, Any]] = None


def validate_evidence_text(
    text: str,
    subject: Optional[str] = None,
    dimension: Optional[str] = None,
    min_length: int = 20,
) -> Tuple[bool, str]:
    """
    Universal deterministic evidence quality gate.
    Rejects boilerplate, JS-disabled warnings, cookie banners, disambiguation stubs,
    and text lacking subject/dimension relevance.
    """
    import re

    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) < min_length:
        return False, "Evidence too short or empty"
    low = clean.lower()

    noise_markers = (
        "interactive scripts did not run",
        "enable javascript",
        "javascript is disabled",
        "accept all cookies",
        "manage cookie preferences",
        "privacy policy",
        "may refer to:",
        "from wikipedia, the free encyclopedia",
        "visit the python developer's guide",
        "just a moment",
        "verify you are human",
        "unusual traffic from your computer",
        "sorry/index",
        "oops...too many requests",
        "too many requests",
        "high volume of requests",
        "by clicking continue to join or sign in",
        "sign in to view",
        "access denied",
        "403 forbidden",
        "you don't have permission to access",
        "reference #",
        "edgesuite.net",
        "akamai",
        "vercel security checkpoint",
        "verifying your browser",
        "something went wrong",
        "unable to find flights",
        "no flights found",
        "temporarily unavailable",
        "service unavailable",
        "502 bad gateway",
        "503 service",
        "504 gateway",
        "attention required!",
        "an official website of the united states government",
        "here's how you know",
        "official websites use .gov",
        ".gov websites use https",
        "share sensitive information only on official",
    )
    if any(m in low for m in noise_markers):
        return False, "Boilerplate or non-content notice"

    if subject:
        subj_toks = [t for t in re.findall(r"[a-z0-9]{2,}", subject.lower()) if t not in ("the", "and", "for")]
        if subj_toks and not any(re.search(rf"\b{re.escape(t)}\b", low) for t in subj_toks):
            return False, f"Missing subject relevance ({subject})"

    if dimension:
        dim_toks = [t for t in re.findall(r"[a-z0-9]{3,}", dimension.lower()) if t not in ("the", "and", "for", "with")]
        if dim_toks and not any(t in low for t in dim_toks):
            return False, f"Missing dimension relevance ({dimension})"

    return True, "ok"


def detect_entity_schema(intent_contract: Dict[str, Any]) -> Dict[str, Any]:
    """Derive entity type and mandatory/optional fields from the user's intent contract."""
    import re

    raw_low = str(intent_contract.get("original_request") or "").lower()
    req_fields = [str(f).lower() for f in (intent_contract.get("requested_fields") or [])]

    if any(k in raw_low for k in ("course", "courses", "mooc", "bootcamp", "certification")):
        mandatory = ["name", "platform", "link"]
        if "free" in raw_low:
            mandatory.append("free_status")
        return {"entity_type": "course", "mandatory_fields": mandatory, "optional_fields": ["duration", "description", "level", "syllabus", "prerequisites", "certificate"]}

    if any(k in raw_low for k in ("flight", "flights", "airline", "airfare")):
        return {
            "entity_type": "flight",
            "mandatory_fields": ["name", "price", "timing", "link"],
            "optional_fields": ["stops", "duration"],
        }

    if any(k in raw_low for k in ("hotel", "hotels", "resort", "stay", "accommodation")):
        return {
            "entity_type": "hotel",
            "mandatory_fields": ["name", "price", "link"],
            "optional_fields": ["rating", "location"],
        }

    if (
        intent_contract.get("objective_type") == "shopping"
        or any(k in raw_low for k in (
            "laptop", "smartphone", "phone", "product", "headphone", "tablet", "monitor", "camera",
            "shoe", "shoes", "sneaker", "t-shirt", "tshirt", "shirt", "refrigerator", "fridge", "watch", "furniture", "gift",
            "keyboard", "mouse", "backpack", "lunch box", "chair",
        ))
    ):
        mandatory = ["name", "price", "link"]
        if any(k in raw_low for k in (
            "spec", "ram", "processor", "storage", "battery", "camera", "feature", "size", "color", "material",
            "switch", "connectivity", "rgb", "lumbar", "power delivery", "waterproof",
        )) or "specs" in req_fields:
            mandatory.append("specs")
        if intent_contract.get("requires_image"):
            mandatory.append("image")
        return {"entity_type": "product", "mandatory_fields": mandatory, "optional_fields": ["image", "brand", "seller", "availability", "currency", "rating"]}

    return {"entity_type": "generic", "mandatory_fields": ["name", "link"], "optional_fields": ["details"]}


def is_article_or_metadata_noise(text: str, link: str = "", entity_type: str = "generic") -> Tuple[bool, str]:
    """Reject author bylines, publication timestamps, read-time labels, and generic prose paragraphs."""
    import re

    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) < 4:
        return True, "Empty or too short"

    ok_ev, ev_reason = validate_evidence_text(clean, min_length=4)
    if not ok_ev:
        return True, ev_reason

    low = clean.lower()
    meta_patterns = (
        r"^by\s+[a-z]",
        r"\bauthor\s+(?:at|on|for|\|)\b",
        r",\s*author\b",
        r"\b(?:staff\s+writer|editorial\s+team|contributor)\b",
        r"^(?:published|updated|posted|written)\s+(?:on|by|in)\b",
        r"\b\d+\s*min(?:ute)?s?\s*read\b",
        r"^(?:table of contents|read more|share this|subscribe|follow us|related articles|in summary|overview|conclusion|verdict)\b",
        r"^(?:add to compare|add to cart|buy now|quick view|view details|add to wishlist|compare|filter|sort by|page \d+\s+of\s+\d+|showing\s+\d+)\b",
        r"^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4}\b",
    )
    if any(re.search(pat, low) for pat in meta_patterns):
        return True, "Publication/author metadata noise"

    # Reject long prose sentences when extracting named entities (courses, products, flights, hotels)
    if entity_type in ("course", "product", "flight", "hotel"):
        if len(clean) > 160 and not re.search(r"(?:\$|₹|€|£|free|hours?|weeks?|months?|coursera|edx|udemy|kaggle|harvard|stanford|google)", low):
            return True, "Prose paragraph rather than structured entity"
        if re.match(r"^(?:in this article|however,|therefore,|moreover,|when you|if you want|artificial intelligence is)\b", low):
            return True, "Editorial prose sentence"

    return False, "ok"


def validate_entity_record(
    rec: Dict[str, Any],
    entity_schema: Dict[str, Any],
    intent_contract: Dict[str, Any],
) -> Tuple[bool, Dict[str, Any], List[str], str]:
    """
    Validate and normalize a candidate entity record against the task's entity schema.
    Returns (is_valid, normalized_entity, missing_fields, rejection_reason).
    """
    import re
    from urllib.parse import urlparse

    etype = entity_schema.get("entity_type", "generic")
    mandatory = list(entity_schema.get("mandatory_fields") or ["name", "link"])

    raw_name = " ".join(str(rec.get("name") or rec.get("text") or "").split()).strip()
    raw_attr = " ".join(str(rec.get("attribution") or rec.get("details") or "").split()).strip()
    raw_blob = " ".join(str(rec.get("raw_text") or rec.get("evidence_text") or f"{raw_name} {raw_attr}").split()).strip()
    link = str(rec.get("link") or rec.get("url") or "").strip()
    source_url = str(rec.get("source_url") or link or "").strip()
    hay = f"{raw_name} {raw_attr} {raw_blob} {link}".lower()

    is_noise, noise_reason = is_article_or_metadata_noise(raw_name, link=link, entity_type=etype)
    if is_noise:
        return False, {}, [], noise_reason

    # Canonical key for deduplication across pages/retailers/publishers/variants
    canon_title = re.sub(
        r"\s*(?:[-|•:]\s*(?:amazon\.in|amazon|flipkart|croma|reliance digital|myntra|ajio|tatacliq|buy online|price in india|full specs|specifications|review).*|\s+at\s+(?:₹|rs\.?|inr|\$).*|\|.*$)",
        "",
        raw_name,
        flags=re.I,
    ).strip()
    canon_title = re.sub(r"\s*\([^)]{0,60}\)", "", canon_title).strip()
    canon_title = re.sub(r"\s+(?:price\s+in\s+india|specifications?|specs|review|features)\s*$", "", canon_title, flags=re.I).strip()
    name_norm = re.sub(r"[^a-z0-9]+", " ", (canon_title or raw_name).lower()).strip()
    link_path = ""
    if link.startswith("http"):
        try:
            pu = urlparse(link)
            link_path = f"{pu.netloc.lower()}{pu.path.rstrip('/').lower()}"
        except Exception:
            link_path = link.lower()
    if etype == "product" and name_norm:
        canonical_key = name_norm
    elif etype == "flight" and name_norm:
        t_norm = re.sub(r"[^a-z0-9]+", "", str(rec.get("timing") or "").lower())
        canonical_key = f"{name_norm}::{t_norm}" if t_norm else name_norm
    elif etype == "hotel" and name_norm:
        canonical_key = name_norm
    else:
        canonical_key = f"{name_norm}::{link_path}" if name_norm else link_path

    # Extract domain/platform
    platform = str(rec.get("platform") or "").strip()
    if not platform:
        if etype == "course":
            known_platforms = (
                ("scrimba.com", "Scrimba"), ("scrimba", "Scrimba"),
                ("freecodecamp", "freeCodeCamp"), ("codecademy", "Codecademy"),
                ("realpython", "Real Python"), ("w3schools", "W3Schools"),
                ("coursera.org", "Coursera"), ("edx.org", "edX"), ("udemy.com", "Udemy"),
                ("udacity.com", "Udacity"), ("deeplearning.ai", "DeepLearning.AI"),
                ("kaggle.com", "Kaggle"), ("fast.ai", "fast.ai"),
                ("cs50", "Harvard CS50"), ("harvard", "Harvard"), ("stanford", "Stanford"), ("mit.edu", "MIT"),
                ("coursera", "Coursera"), ("edx", "edX"), ("udemy", "Udemy"), ("udacity", "Udacity"),
                ("kaggle", "Kaggle"), ("google", "Google"), ("microsoft", "Microsoft"), ("ibm", "IBM"),
                ("huggingface", "Hugging Face"), ("khanacademy", "Khan Academy"), ("youtube", "YouTube"),
            )
            link_low = link.lower()
            for pat, label in known_platforms:
                if pat in link_low:
                    platform = label
                    break
            if not platform:
                for pat, label in known_platforms:
                    if pat in hay:
                        platform = label
                        break
        if not platform and link.startswith("http"):
            try:
                netloc = urlparse(link).netloc.lower().replace("www.", "")
                if netloc and netloc not in ("127.0.0.1", "localhost"):
                    platform = netloc.split(".")[0].title()
            except Exception:
                pass

    # Extract duration
    duration = str(rec.get("duration") or "").strip()
    if not duration:
        m_dur = re.search(r"\b(\d+(?:\.\d+)?\s*(?:-\s*\d+\s*)?(?:hours?|hrs?|weeks?|months?|days?|mins?|minutes?))\b", raw_blob, flags=re.I)
        if m_dur:
            duration = m_dur.group(1)
        elif "self-paced" in hay or "self paced" in hay:
            duration = "Self-paced"

    # Extract free status & certificate (distinguish Start Free / Free Trial from genuinely free learning access)
    free_status = str(rec.get("free_status") or "").strip()
    certificate = str(rec.get("certificate") or "").strip()
    if etype == "course":
        if not free_status:
            if any(k in hay for k in ("start free", "free trial", "7-day free", "try for free", "free with subscription")):
                free_status = "Free trial / Paid after trial"
            elif any(k in hay for k in ("free to audit", "audit for free")):
                free_status = "Free to audit (paid certificate)"
            elif any(k in hay for k in ("100% free", "completely free", "free course", "free certificate", "free")) or any(
                fp in link.lower() for fp in ("netacad.com", "oli.cmu.edu", "cs50.harvard.edu", "freecodecamp.org", "khanacademy.org", "kaggle.com/learn", "open.edu/openlearn", "udacity.com/course/intro", "pll.harvard.edu")
            ):
                free_status = "Free"
            elif any(k in hay for k in ("$", "₹", "€", "paid")):
                free_status = "Paid / Check pricing"
        if not certificate:
            if any(k in hay for k in ("free certificate", "free verified certificate", "certificate included free", "certificate of completion free")):
                certificate = "Free certificate"
            elif any(k in hay for k in ("paid certificate", "certificate costs", "audit for free", "free to audit")):
                certificate = "Paid certificate"
            elif "certificate" in hay:
                certificate = "Certificate available"
        # Reject collection/blog/roundup pages, navigation headings, and generic advice as individual courses
        course_bad_paths = ("/blog/", "/article/", "/articles/", "/news/", "/top-", "/best-", "/collections/", "/category/", "free-python-courses", "best-python-courses")
        if (
            any(p in link.lower() for p in course_bad_paths)
            or (raw_name.isupper() and len(raw_name.split()) >= 2)
            or re.match(r"^(?:discover|browse|explore|view\s+all|all\s+courses|learning\s+resources|course\s+catalog|popular\s+courses|featured\s+courses|categories|topics|menu|home|sign\s+in|log\s+in)\b", raw_name.lower())
            or re.search(r"(?:^|\b)(?:best|top\s+\d+|\d+\s+best)\s+.*?(?:courses?|tutorials?|certifications?)\b", raw_name.lower())
            or re.match(r"^(?:start\s+by|you\s+can|practice\s+|focus\s+on|remember\s+to|learn\s+the\s+basics|if\s+you\s+want)\b", raw_name.lower())
            or (len(raw_name.split()) > 14 and not re.search(r"\b(?:course|bootcamp|specialization|certificate|nanodegree|cs50)\b", raw_name.lower()))
            or link.rstrip("/").lower().endswith(("/courses", "/learn", "/catalog"))
        ):
            return False, {}, [], "Course collection/blog/navigation heading or generic advice rather than individual course"
        # Enforce subject relevance strictly (multi-word subjects handle plural stems & "A and B" topics, never generic "learning")
        c_subj = str(intent_contract.get("course_subject") or "").strip().lower()
        if c_subj:
            subj_toks = [t for t in re.findall(r"[a-z0-9+#]+", c_subj) if len(t) >= 2 and t not in ("for", "and", "the", "with", "from", "programming", "language", "skills", "management")]
            def _tok_match(tok: str) -> bool:
                if tok in hay:
                    return True
                if len(tok) >= 5 and tok[:5] in hay:
                    return True
                if tok.endswith("s") and tok[:-1] in hay:
                    return True
                return False
            if len(subj_toks) >= 2:
                raw_goal_l = str(intent_contract.get("original_request") or intent_contract.get("goal") or "").lower()
                # If user asked for "A and B" (e.g. "SQL and Database Management"), matching any core topic stem is valid
                if " and " in raw_goal_l:
                    if c_subj not in hay and not any(_tok_match(t) for t in subj_toks):
                        return False, {}, [], f"Course does not match requested subject ({c_subj})"
                elif c_subj not in hay and not all(_tok_match(t) for t in subj_toks[:2]):
                    return False, {}, [], f"Course does not match requested subject ({c_subj})"
            elif subj_toks and not any(_tok_match(t) for t in subj_toks):
                return False, {}, [], f"Course does not match requested subject ({c_subj})"
        # Enforce free-access constraints strictly
        if intent_contract.get("free_only"):
            fs_low = free_status.lower()
            if "trial" in fs_low or "paid /" in fs_low:
                return False, {}, [], f"Not genuinely free learning ({free_status})"
            if intent_contract.get("completely_free") and not free_status:
                return False, {}, [], "Access cost unverified for completely free request"
        if intent_contract.get("requires_free_certificate"):
            if "paid certificate" in certificate.lower() or "paid certificate" in free_status.lower():
                return False, {}, [], "Certificate is paid rather than free"
        # Enforce excluded prerequisites (e.g. "no programming or networking knowledge")
        ex_prereqs = [str(ep).lower() for ep in (intent_contract.get("excluded_prerequisites") or []) if ep]
        c_subj_low = str(intent_contract.get("course_subject") or "").lower()
        for ep in ex_prereqs:
            if ep and ep not in c_subj_low:
                if re.search(rf"\b(?:free\s+)?{re.escape(ep)}\s+course\b", raw_name.lower()) or re.search(
                    rf"\b(?:requires?|prerequisite[s]?\s*[:\-]|prior\s+knowledge\s+of)\s+{re.escape(ep)}\b", hay
                ):
                    return False, {}, [], f"Course violates excluded prerequisite ({ep})"

    # Extract price & currency (only for commercial entities, not courses; exclude EMI/installments)
    price = str(rec.get("price") or "").strip()
    price_currency = str(rec.get("currency") or "").strip().upper()
    if not price and etype != "course":
        clean_for_price = re.sub(r"(?:₹|\$|€|£|\binr|\busd)\s*\d[\d,]*(?:\.\d{1,2})?\s*(?:/\s*mo(?:nth)?|per\s+month|emi)", " ", raw_blob, flags=re.I)
        # Never confuse user budget / article heading limits ("under ₹25,000", "below Rs 5,000") or exchange/discount offers with an actual product selling price
        clean_for_price = re.sub(
            r"\b(?:under|below|within|upto|up\s+to|less\s+than|budget(?:\s+of)?|starting\s+(?:at|from)|save|flat|get)\s*(?:₹|\bRs\.?|\bINR|\$|\bUSD|€|\bEUR|£)?\s*\d[\d,]*(?:\.\d{1,2})?\s*(?:k|K|hazaar|lakh)?(?:\s*off)?\b",
            " ",
            clean_for_price,
            flags=re.I,
        )
        clean_for_price = re.sub(r"\b\d[\d,]*(?:\.\d+)?\s*(?:k|hazaar|lakh)?\s*(?:ke\s+andar|tak)\b", " ", clean_for_price, flags=re.I)
        m_pr = re.search(r"((?:₹|\bRs\.?|\bINR|\$|\bUSD|€|\bEUR|£)\s*\d[\d,]*(?:\.\d{1,2})?)\s*(k|K)?", clean_for_price, flags=re.I)
        if m_pr:
            raw_p = m_pr.group(1)
            if m_pr.group(2):
                m_digits = re.search(r"([\d,]+(?:\.\d+)?)", raw_p)
                if m_digits:
                    sym = raw_p[:m_digits.start()].strip() or "₹"
                    val_k = int(float(m_digits.group(1).replace(",", "")) * 1000)
                    price = f"{sym}{val_k:,}"
                else:
                    price = raw_p
            else:
                price = raw_p
    if price and not price_currency:
        pl_low = price.lower()
        if any(c in pl_low for c in ("₹", "rs", "inr")):
            price_currency = "INR"
        elif "$" in pl_low or "usd" in pl_low:
            price_currency = "USD"
        elif "€" in pl_low or "eur" in pl_low:
            price_currency = "EUR"

    # Extract timing (only for flights)
    timing = str(rec.get("timing") or "").strip()
    if not timing and etype == "flight":
        m_tm = re.search(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM)?(?:\s*[-–]\s*\d{1,2}:\d{2}\s*(?:AM|PM)?)?)\b", raw_blob, flags=re.I)
        if m_tm:
            timing = m_tm.group(1)

    # Category-specific editorial/generic-page/market rejection
    low_link = link.lower()
    if etype == "product":
        non_product_hosts = (
            "youtube.com", "youtu.be", "timesofindia.indiatimes.com", "ndtv.com", "news18.com",
            "indiatoday.in", "indianexpress.com", "hindustantimes.com", "forbes.com", "techradar.com",
            "tomsguide.com", "cnet.com", "pcmag.com", "91mobiles.com", "mysmartprice.com",
            "pricebaba.com", "gadgets360.com", "digit.in", "beebom.com", "smartprix.com",
            "kabsasta.com", "pricehistory", "buyhatke.com",
        )
        has_sku_path = any(seg in low_link for seg in ("/dp/", "/gp/product/", "/p/", "/itm/", "/product/", "-p-"))
        is_directory_url = (
            any(p in low_link for p in (
                "/news/", "/tech/", "/blog/", "/article/", "/articles/", "/reviews/", "/review/",
                "/author/", "/authors/", "/profile/", "/user/",
                "/category/", "/categories/", "/collections/", "/tag/", "/best-", "/top-", "/price-list",
                "/s?k=", "/s?", "/search?", "/search/", "/b?", "/b/", "/pr?", "/browse/", "/gp/bestsellers",
            ))
            or (not has_sku_path and re.search(r"/(?:c|l)/[a-z0-9_-]+", low_link))
        )
        is_feature_only_name = bool(
            re.match(
                r"^(?:up\s+to\s+\d+|easily\s+|easy\s+to\s+|built\s+for\s+|designed\s+for\s+|enjoy\s+|experience\s+|ergonomic\s+design|silent\s+clicks?|plug\s+and\s+play|high\s+precision|ultra\s+slim|compact\s+lightweight|compatible\s+with|multi-?device\s+support|adjustable\s+dpi|long\s+battery|buy\s+.*\s+online|amazon\.in\s*:|flipkart\.com\s*:|computer\s+mice|wireless\s+mice|gaming\s+mice|wired\s+mice)\b",
                raw_name.lower().strip(),
            )
            or (len(raw_name.split(",")) >= 3 and not re.search(r"\b[A-Z][a-z0-9]+(?:\s+[A-Z0-9][A-Za-z0-9.\-]{1,})\b", raw_name))
        )
        if (
            raw_name.lower().startswith(("http://", "https://"))
            or low_link.split("?")[0].endswith(".pdf")
            or any(nh in low_link for nh in non_product_hosts)
            or is_directory_url
            or is_feature_only_name
            or re.search(
                r"(?:^|\b)(?:best|bestsellers?|best\s+sellers?|most\s+popular\s+items|top\s+\d+|buying\s+guide|how\s+to\s+choose|\d+\s+best|price\s+list|price\s+history|price\s+tracker|products?\s+price\s+in|what\s+actually\s+changes|stand\s+out\s+during|and\s+more\b|one\s+clear\s+winner|(?:smartphones?|laptops?|headphones?|mice|mouse|keyboards?|shoes?|backpacks?)\s+under\s+(?:₹|rs\.?|inr|\$)?\s*[\d,]+k?)\b",
                raw_name.lower(),
            )
            or (": " in raw_name and " vs " in raw_name.lower())
        ):
            return False, {}, [], "Editorial/news/directory/feature-description page rather than individual product"

        # Enforce connectivity consistency (wireless vs wired)
        name_and_attr_low = f"{raw_name} {raw_attr}".lower()
        goal_low = str(intent_contract.get("original_request") or intent_contract.get("goal") or "").lower()
        if any(wk in goal_low for wk in ("wireless", "bluetooth", "cordless")) and re.search(r"\bwired\b", name_and_attr_low) and not any(
            wk in name_and_attr_low for wk in ("wireless", "bluetooth", "2.4ghz", "2.4 ghz", "dual mode", "tri-mode")
        ):
            return False, {}, [], "Wired product rejected for wireless request"
        if re.search(r"\bwired\b", goal_low) and "wireless" not in goal_low and re.search(r"\b(?:wireless|bluetooth)\b", name_and_attr_low) and "wired" not in name_and_attr_low:
            return False, {}, [], "Wireless-only product rejected for wired request"

        # Enforce mandatory shopping attributes (subtype, color, fit, material, excluded_brands)
        req_sub = str(intent_contract.get("product_subtype") or "").lower()
        if req_sub == "t-shirt":
            if any(bad_sub in name_and_attr_low for bad_sub in ("track pant", "trackpant", "jogger", "trouser", "jeans", "shorts", "hoodie", "sweatshirt", "kurta", "jacket", "sneaker", "shoe")):
                return False, {}, [], "Product subtype mismatch (not a t-shirt)"

        req_col = str(intent_contract.get("color") or "").lower()
        if req_col:
            other_colors = ("black", "white", "navy", "blue", "red", "green", "grey", "gray", "beige", "brown", "pink", "yellow", "orange", "purple", "maroon", "olive")
            conflict_cols = [c for c in other_colors if c != req_col and not (req_col == "grey" and c == "gray") and not (req_col == "gray" and c == "grey")]
            if not re.search(rf"\b{re.escape(req_col)}\b", hay):
                if any(re.search(rf"\b{re.escape(cc)}\b", name_and_attr_low) for cc in conflict_cols):
                    return False, {}, [], f"Color mismatch (expected {req_col})"
                return False, {}, [], f"Missing required color ({req_col})"

        req_fit = str(intent_contract.get("fit") or "").lower()
        if req_fit:
            fit_syns = [req_fit]
            if req_fit == "oversized":
                fit_syns.extend(["drop shoulder", "dropped shoulder", "baggy", "loose fit", "relaxed fit"])
            if not any(fs in hay for fs in fit_syns):
                return False, {}, [], f"Missing required fit ({req_fit})"

        req_mat = str(intent_contract.get("material") or "").lower()
        if req_mat and req_mat not in hay:
            return False, {}, [], f"Missing required material ({req_mat})"

        for ex_b in (intent_contract.get("excluded_brands") or []):
            if ex_b and re.search(rf"\b{re.escape(str(ex_b).lower())}\b", hay):
                return False, {}, [], f"Excluded brand ({ex_b})"

        # Reject clearly unrelated off-category items (generalized across product categories)
        req_subjs_l = " ".join(str(s).lower() for s in (intent_contract.get("subjects") or []) if s)
        req_cat = str(intent_contract.get("product_subtype") or "").lower().strip()
        if not req_cat and req_subjs_l:
            req_cat = req_subjs_l
        category_conflicts = {
            "keyboard": ("earphone", "earbud", "zeb-buds", "headphone", "headset", "speaker", "webcam", "mousepad", "desk mat", "keycap", "wrist rest", "switch tester", "cable only", "adapter"),
            "mouse": ("keyboard", "mousepad", "desk mat", "earphone", "earbud", "headphone", "speaker"),
            "monitor": ("monitor stand", "monitor arm", "screen protector", "hdmi cable", "displayport cable", "earphone", "keyboard"),
            "backpack": ("rain cover only", "luggage tag", "shoe bag", "earphone", "keyboard"),
            "lunch box": ("water bottle only", "cutlery set", "earphone", "keyboard"),
            "chair": ("chair cover", "seat cushion", "caster wheel", "gas lift", "earphone", "keyboard"),
            "smartphone": ("led display", "smart home display", "smart display", "digital signage", "television", "smart tv", "projector", "smartwatch", "phone case", "tempered glass"),
            "laptop": ("laptop bag", "laptop sleeve", "laptop stand", "cooling pad", "charger only", "men women clothing", "t-shirt"),
            "headphone": ("earbud case", "earpad", "headphone stand", "keyboard", "mouse"),
        }
        matched_cat_key = None
        for ck in category_conflicts:
            if ck in req_cat or ck in req_subjs_l:
                matched_cat_key = ck
                break
        if matched_cat_key:
            # 1) Reject explicit conflicting category terms unless the requested category noun is clearly the main product
            if any(re.search(rf"\b{re.escape(bad_t)}\b", name_and_attr_low) for bad_t in category_conflicts[matched_cat_key]):
                if not re.search(rf"\b{re.escape(matched_cat_key)}\b", raw_name.lower()):
                    return False, {}, [], f"Off-category product for {matched_cat_key} request"
            # 2) Require the core category noun (or close synonym) in the product title/text
            cat_syns = [matched_cat_key]
            if matched_cat_key == "lunch box":
                cat_syns.extend(["lunchbox", "tiffin"])
            elif matched_cat_key == "headphone":
                cat_syns.extend([
                    "headphones", "headset", "earphone", "earphones",
                    "earbud", "earbuds", "anc", "over-ear", "on-ear",
                    "soundcore", "wh-ch", "wh-1000", "tune",
                    "noise cancelling", "noise cancellation", "multipoint bluetooth",
                ])
            elif matched_cat_key == "laptop":
                cat_syns.extend([
                    "notebook", "ultrabook", "chromebook", "macbook",
                    "ideapad", "thinkpad", "aspire", "vivobook", "zenbook",
                    "pavilion", "inspiron", "latitude", "ryzen",
                    "core i3", "core i5", "core i7", "core i9", "512gb ssd",
                ])
            elif matched_cat_key == "smartphone":
                cat_syns.extend(["phone", "mobile", "5g"])
            if not any(re.search(rf"\b{re.escape(cs)}s?\b", f"{name_and_attr_low} {raw_blob[:400].lower()}") for cs in cat_syns):
                return False, {}, [], f"Product does not match requested category ({matched_cat_key})"

        if any(k in req_subjs_l for k in ("laptop", "smartphone", "phone", "headphone", "earbud", "monitor", "tablet", "camera", "keyboard", "mouse")):
            if any(off in hay for off in ("men women clothing", "apparel", "t-shirt", "kurta", "jeans", "pilot pen", "ball pen", "stationery")):
                return False, {}, [], "Off-category product for electronics request"

        # Enforce excluded attributes (e.g. membrane, mechanical-feel, plastic)
        for ex_attr in (intent_contract.get("excluded_attributes") or []):
            ea = str(ex_attr).lower().strip()
            if not ea:
                continue
            if ea == "membrane":
                if re.search(r"\b(?:membrane|semi[- ]?mechanical|mechanical[- ]?feel|mem[- ]?chanical)\b", name_and_attr_low):
                    return False, {}, [], "Excluded membrane/mechanical-feel product"
            elif ea in ("mechanical-feel", "mechanical feel", "semi-mechanical"):
                if re.search(r"\b(?:semi[- ]?mechanical|mechanical[- ]?feel|membrane)\b", name_and_attr_low):
                    return False, {}, [], "Excluded mechanical-feel/membrane product"
            elif ea == "plastic":
                if re.search(r"\bplastic\b", name_and_attr_low) and not re.search(r"\b(?:plastic[- ]?free|no\s+plastic|non[- ]?plastic)\b", name_and_attr_low):
                    return False, {}, [], "Excluded plastic product"
            elif re.search(rf"\b{re.escape(ea)}\b", name_and_attr_low):
                return False, {}, [], f"Excluded attribute ({ea})"

        # Enforce required features (e.g. mechanical switches for mechanical keyboard)
        for req_f in (intent_contract.get("required_features") or []):
            rf_l = str(req_f).lower()
            if rf_l == "mechanical" and matched_cat_key == "keyboard":
                if re.search(r"\b(?:membrane|semi[- ]?mechanical|mechanical[- ]?feel)\b", hay):
                    return False, {}, [], "Membrane/pseudo-mechanical keyboard rejected for mechanical request"
                if "mechanical" not in hay:
                    return False, {}, [], "Missing mechanical switch confirmation"

        req_market = intent_contract.get("market")
        if req_market == "IN":
            us_only_hosts = ("bestbuy.com", "walmart.com", "target.com", "newegg.com", "bhphotovideo.com", "microcenter.com")
            if any(uh in low_link for uh in us_only_hosts) or ("amazon.com/" in low_link and "amazon.in/" not in low_link):
                return False, {}, [], "Wrong market (non-Indian store for Indian shopping request)"

        req_curr = intent_contract.get("currency")
        if req_curr and price_currency and req_curr != price_currency:
            return False, {}, [], f"Incompatible currency ({price_currency} != {req_curr})"

    elif etype == "flight":
        if any(k in raw_name.lower() for k in ("cheap flights", "book flights", "flight tickets", "airfare deals", "compare flights", "flights from", "flight schedule", "attention required", "cloudflare", "security checkpoint")) and not (timing and rec.get("flight_number")):
            return False, {}, [], "Generic flight search/route page rather than individual flight"
        if any(host in low_link for host in ("agoda.com/flights", "kayak.", "skyscanner.", "cheapflights.", "momondo.", "ixigo.com/flights", "makemytrip.com/flights", "yatra.com/flights", "goibibo.com/flights")) and not (rec.get("flight_number") and (rec.get("departure_time") or timing)):
            return False, {}, [], "Generic OTA route page without individual flight number and schedule"
        req_curr = intent_contract.get("currency")
        if req_curr and price_currency and req_curr != price_currency:
            return False, {}, [], f"Incompatible currency ({price_currency} != {req_curr})"
        if "return included" in raw_name.lower() or (
            not rec.get("airline") and not rec.get("flight_number") and re.search(r"\b\d+\s*days?\b", hay)
        ):
            return False, {}, [], "Date-range chip rather than individual flight listing"
        if any(hf in hay for hf in ("historical fare", "average price", "cheapest month to fly", "price trend")):
            return False, {}, [], "Historical fare / trend article rather than date-specific flight"
        tp_f = intent_contract.get("travel_params") or {}
        if tp_f.get("direct_only") and re.search(r"\b(?:1\s*stop|2\s*stops|3\s*stops|connecting)\b", f"{hay} {rec.get('stops') or ''}".lower()):
            return False, {}, [], "Connecting flight rejected for direct-only request"
        orig_l = str(tp_f.get("origin") or "").lower()
        dest_l = str(tp_f.get("destination") or "").lower()
        orig_c = str(tp_f.get("origin_code") or "").lower()
        dest_c = str(tp_f.get("dest_code") or "").lower()
        orig_codes = [orig_c] if orig_c else []
        dest_codes = [dest_c] if dest_c else []
        try:
            from backend.flights.flight_engine import resolve_city_airports
            orig_codes = [c.lower() for c in resolve_city_airports(orig_l)] or orig_codes
            dest_codes = [c.lower() for c in resolve_city_airports(dest_l)] or dest_codes
        except Exception:
            pass
        # Reject if an explicit different route is mentioned without our origin/destination
        if orig_l and dest_l and re.search(r"\b[a-z]{3}\s*(?:->|to|–|-)\s*[a-z]{3}\b", hay):
            orig_ok = orig_l in hay or any(oc in hay for oc in orig_codes if oc)
            dest_ok = dest_l in hay or any(dc in hay for dc in dest_codes if dc)
            if not (orig_ok and dest_ok):
                return False, {}, [], "Flight route does not match requested origin/destination"

    elif etype == "hotel":
        nm_low = raw_name.lower().strip()
        if (
            any(k in nm_low for k in (
                "best hotels in", "top hotels in", "top 10", "top 15", "top 20", "top 5",
                "cheap hotels in", "travel guide", "things to do", "compare hotel prices",
                "book hotels online", "booking tariff", "oyo hotels in", "attention required", "cloudflare", "security checkpoint",
            ))
            or re.match(r"^(?:\d+\s+)?(?:best|top|cheap|budget|luxury|oyo)?\s*hotels?\s+in\b", nm_low)
            or any(cp in low_link for cp in ("/hotels-in-", "/oyo-hotels-in-", "oyorooms.com/hotels-in-"))
            or nm_low in ("budget hotel", "budget hotels", "luxury hotel", "hotels", "hotel", "resort", "hostel")
            or ("guide)" in nm_low)
            or re.search(r"\bstarting\s+(?:at|from)\s+(?:₹|rs\.?|inr|\$)", hay) and not re.search(r"\b(?:palace|residency|haveli|inn|suites|marriott|hyatt|taj|oberoi|radisson|hilton|lemon tree|ibis|ginger|zostel|trident|sheraton|westin|ramada|fern)\b", nm_low)
        ):
            return False, {}, [], "Generic hotel category/listicle page rather than individual hotel"
        req_curr = intent_contract.get("currency")
        if req_curr and price_currency and req_curr != price_currency:
            return False, {}, [], f"Incompatible currency ({price_currency} != {req_curr})"
        hp = intent_contract.get("hotel_params") or {}
        if int(hp.get("guests") or 1) >= 2 and hp.get("hotel_category") != "hostel":
            room_low = f"{nm_low} {rec.get('room_type') or ''} {hay}".lower()
            if re.search(r"\b(?:dorm|dormitory|bunk\s+bed|bed\s+in\s+\d+-?bed|shared\s+dorm)\b", room_low) and not re.search(r"\bprivate\s+room\b", room_low):
                return False, {}, [], "Hostel dorm-bed listing rejected for multi-guest hotel request"
        req_dest = str(hp.get("destination") or "").strip().lower()
        if req_dest:
            dest_variants = [req_dest]
            if req_dest in ("bengaluru", "bangalore"):
                dest_variants = ["bengaluru", "bangalore"]
            elif req_dest in ("mysuru", "mysore"):
                dest_variants = ["mysuru", "mysore"]
            elif req_dest in ("mumbai", "bombay"):
                dest_variants = ["mumbai", "bombay"]
            elif req_dest in ("kolkata", "calcutta"):
                dest_variants = ["kolkata", "calcutta"]
            hotel_loc_hay = f"{hay} {rec.get('location') or ''} {rec.get('source_title') or ''} {source_url}".lower()
            if not any(dv in hotel_loc_hay for dv in dest_variants):
                return False, {}, [], f"Hotel location does not match requested destination ({req_dest})"
        req_amens = [str(a).lower() for a in (hp.get("required_amenities") or []) if a]
        if req_amens:
            rec_amens = " ".join(str(a).lower() for a in (rec.get("amenities") or []))
            amen_hay = f"{hay} {rec_amens}"
            for ra in req_amens:
                ra_pats = ["wifi", "wi-fi"] if ra in ("wi-fi", "wifi") else [ra]
                if not any(rp in amen_hay for rp in ra_pats):
                    return False, {}, [], f"Missing required hotel amenity ({ra})"

    # Enforce budget constraint when specified
    max_budget = intent_contract.get("max_budget")
    min_budget = intent_contract.get("min_budget")
    if (max_budget is not None or min_budget is not None) and etype in ("product", "flight", "hotel") and price:
        m_num = re.search(r"([\d,]+(?:\.\d{1,2})?)", price)
        if m_num:
            try:
                p_val = float(m_num.group(1).replace(",", ""))
                cmp_val = p_val
                cmp_lbl = price
                if etype == "hotel":
                    hp_b = intent_contract.get("hotel_params") or {}
                    if hp_b.get("budget_scope") == "total":
                        tp_str = str(rec.get("total_price") or "").strip()
                        m_tp = re.search(r"([\d,]+(?:\.\d{1,2})?)", tp_str)
                        if m_tp:
                            cmp_val = float(m_tp.group(1).replace(",", ""))
                            cmp_lbl = tp_str
                        else:
                            n_nights = max(1, int(hp_b.get("nights") or 1))
                            n_rooms = max(1, int(hp_b.get("rooms") or 1))
                            cmp_val = p_val * n_nights * n_rooms
                            cmp_lbl = f"{int(round(cmp_val))} (total)"
                if max_budget is not None and cmp_val > float(max_budget):
                    return False, {}, [], f"Exceeds budget ({cmp_lbl} > {int(max_budget)})"
                if min_budget is not None and cmp_val < float(min_budget):
                    return False, {}, [], f"Below minimum budget ({cmp_lbl} < {int(min_budget)})"
            except Exception:
                pass

    # Specs / details (never accept availability/placeholder text as mandatory technical specifications)
    specs = str(rec.get("specs") or raw_attr or "").strip()
    if etype == "product":
        if specs.lower() in ("available", "in stock", "instock", "check listing", "not disclosed", "unavailable"):
            specs = ""
        if not specs or "specs" in mandatory:
            spec_blob = raw_blob
            spec_hits = re.findall(
                r"\b(?:\d+(?:\.\d+)?\s*(?:gb|tb|mb|mah|mp|hz|ghz|nits|inch|inches)|(?:snapdragon|dimensity|exynos|mediatek|helio|ryzen|intel\s+core|i3|i5|i7|i9|amoled|oled|ips|anc|bluetooth\s*\d*(?:\.\d+)?|cotton|stainless\s+steel|usb[- ]?c|power\s+delivery|red\s+switch(?:es)?|blue\s+switch(?:es)?|brown\s+switch(?:es)?|outemu|cherry\s+mx|gateron|hot[- ]?swappable|rgb(?:\s+backlit)?|wired|wireless|2\.4\s*ghz|tri[- ]?mode|lumbar\s+support|waterproof|tkl|tenkeyless|60%|75%|full[- ]?size)[^\.,;|]{0,25})",
                spec_blob,
                flags=re.I,
            )
            clean_hits: List[str] = []
            for sh in spec_hits:
                sh_s = " ".join(sh.split()).strip()
                if sh_s and sh_s.lower() not in [x.lower() for x in clean_hits]:
                    clean_hits.append(sh_s)
            if clean_hits:
                specs = " • ".join(clean_hits[:5])
            elif "specs" in mandatory and not str(rec.get("specs") or "").strip():
                specs = ""

    normalized = {
        "entity_type": etype,
        "name": raw_name[:180],
        "text": raw_name[:180],
        "platform": platform,
        "duration": duration,
        "free_status": free_status,
        "certificate": certificate if etype == "course" else "",
        "topics": str(rec.get("topics") or "").strip(),
        "price": price,
        "currency": price_currency,
        "seller": str(rec.get("seller") or platform or "").strip(),
        "brand": str(rec.get("brand") or "").strip(),
        "availability": str(rec.get("availability") or "").strip(),
        "timing": timing,
        "airline": str(rec.get("airline") or "").strip(),
        "flight_number": str(rec.get("flight_number") or "").strip(),
        "origin_code": str(rec.get("origin_code") or "").strip(),
        "dest_code": str(rec.get("dest_code") or "").strip(),
        "departure_time": str(rec.get("departure_time") or "").strip(),
        "arrival_time": str(rec.get("arrival_time") or "").strip(),
        "stops": str(rec.get("stops") or "").strip(),
        "cabin_class": str(rec.get("cabin_class") or "").strip(),
        "baggage": str(rec.get("baggage") or "").strip(),
        "refundability": str(rec.get("refundability") or "").strip(),
        "layover": str(rec.get("layover") or "").strip(),
        "total_fare": str(rec.get("total_fare") or "").strip(),
        "trip_type": str(rec.get("trip_type") or "").strip(),
        "return_leg": rec.get("return_leg") if isinstance(rec.get("return_leg"), dict) else None,
        "travel_date": str(rec.get("travel_date") or "").strip(),
        "retrieved_at": str(rec.get("retrieved_at") or "").strip(),
        "location": str(rec.get("location") or "").strip(),
        "guest_rating": str(rec.get("guest_rating") or "").strip(),
        "star_category": str(rec.get("star_category") or "").strip(),
        "review_count": str(rec.get("review_count") or "").strip(),
        "amenities": rec.get("amenities") if isinstance(rec.get("amenities"), list) else [],
        "breakfast_status": str(rec.get("breakfast_status") or "").strip(),
        "cancellation_policy": str(rec.get("cancellation_policy") or "").strip(),
        "taxes_status": str(rec.get("taxes_status") or "").strip(),
        "room_type": str(rec.get("room_type") or "").strip(),
        "landmark_distance": str(rec.get("landmark_distance") or "").strip(),
        "total_price": str(rec.get("total_price") or "").strip(),
        "price_indicative": bool(rec.get("price_indicative")),
        "specs": specs[:220],
        "syllabus": str(rec.get("syllabus") or rec.get("topics") or "").strip()[:260],
        "prerequisites": str(rec.get("prerequisites") or ("None / Beginner-friendly" if etype == "course" and any(k in hay for k in ("no prerequisites", "no prior", "no experience", "for beginners", "beginner")) else "")).strip()[:160],
        "certificate_cost": str(rec.get("certificate_cost") or "").strip()[:80],
        "attribution": raw_attr[:220] or " • ".join([v for v in (platform, duration, free_status, price) if v]),
        "link": link,
        "image": (
            ""
            if re.search(
                r"(?:top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|offer|deal[-_ ]?tag|amazons[-_ ]?choice|sprite|logo|icon|favicon|1x1|pixel|placeholder|star|rating)",
                str(rec.get("image") or ""),
                flags=re.I,
            )
            else str(rec.get("image") or "").strip()
        ),
        "source_url": source_url,
        "canonical_key": canonical_key,
        "evidence_text": raw_blob[:300],
    }

    missing: List[str] = []
    for mf in mandatory:
        val = normalized.get(mf)
        if mf == "link":
            if not (isinstance(val, str) and (val.startswith("http://") or val.startswith("https://"))):
                missing.append("link")
        elif not val:
            missing.append(mf)

    # For courses/products/flights/hotels, require at least name + valid link + (platform or duration or price or specs)
    if missing:
        return False, normalized, missing, f"Missing mandatory field(s): {', '.join(missing)}"

    return True, normalized, [], "ok"

