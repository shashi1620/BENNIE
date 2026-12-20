"""General-purpose Hotel Search extraction, validation helpers, and comparison builder."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_AMENITY_PATTERNS = (
    ("Wi-Fi", r"\b(?:free\s+)?wi-?fi\b"),
    ("Breakfast", r"\b(?:free\s+)?breakfast\b"),
    ("Pool", r"\b(?:swimming\s+)?pool\b"),
    ("Parking", r"\b(?:free\s+)?parking\b"),
    ("AC", r"\b(?:air\s*conditioning|a/c|\bac\b)\b"),
    ("Spa", r"\bspa\b"),
    ("Gym", r"\b(?:gym|fitness\s+center)\b"),
    ("Restaurant", r"\brestaurant\b"),
)


def extract_hotels_from_text(
    text: str,
    source_url: str,
    source_title: str = "",
    hotel_params: Optional[Dict[str, Any]] = None,
    image_url: str = "",
) -> List[Dict[str, Any]]:
    """Extract individual hotel candidate records from observed DOM or provider text."""
    if not text or not source_url.startswith("http"):
        return []
    hp = hotel_params or {}
    dest = str(hp.get("destination") or "").strip()
    nights = int(hp.get("nights") or 1)
    now_iso = datetime.now(timezone.utc).isoformat()
    candidates: List[Dict[str, Any]] = []

    # Strip budget-limit phrases before scanning prices
    def _clean_budget_phrases(s: str) -> str:
        s2 = re.sub(
            r"\b(?:under|below|within|upto|up\s+to|less\s+than|budget(?:\s+of)?)\s*(?:₹|\bRs\.?|\bINR|\$|\bUSD|€|\bEUR)?\s*\d[\d,]*(?:\.\d{1,2})?\s*(?:per\s+night|/night)?\b",
            " ",
            s,
            flags=re.I,
        )
        return re.sub(r"\b\d[\d,]*(?:\.\d+)?\s*(?:per\s+night\s+)?ke\s+andar\b", " ", s2, flags=re.I)

    # Split into line/heading segments so each hotel's price/rating stays bound to it
    segments = [seg.strip() for seg in re.split(r"\n+|(?=#{1,3}\s+)", text) if seg.strip()]
    # Also consider the whole title+text if it's a single-property listing page
    if source_title and not re.search(r"\b(?:top\s+\d+|best\s+hotels|\d+\s+best|hotels\s+in)\b", source_title, flags=re.I) and not re.fullmatch(
        r"[A-Za-z\s-]{2,30}\s+(?:hotels?|resorts?|stays?|hostels?)",
        source_title.strip(),
        flags=re.I,
    ):
        segments.insert(0, f"{source_title} — {text[:450]}")

    seen_names = set()
    for seg in segments:
        c = " ".join(seg.split()).strip()
        if len(c) < 15 or len(c) > 500:
            continue
        c_price = _clean_budget_phrases(c)
        m_pr = re.search(r"((?:₹|\bRs\.?|\bINR|\$|\bUSD|€|\bEUR)\s*\d[\d,]*(?:\.\d{1,2})?)", c_price, flags=re.I)
        if not m_pr:
            continue
        # Extract hotel property name
        m_name = re.search(
            r"(?:^\d{1,2}\.\s*|^#+\s*)?([A-Z][A-Za-z0-9&'.\-]+(?:\s+[A-Za-z0-9&'.\-]+){0,6}\s+(?:Hotel|Resort|Palace|Inn|Suites|Hostel|Haveli|Villa|Lodge|Homestay|Retreat|Residency|Regency|Marriott|Hyatt|Taj|Oberoi|Radisson|Lemon\s+Tree|Ginger|Ibis|Novotel|Zostel|Treebo|FabHotel|OYO|Sterling|Clarks|Holiday\s+Inn))",
            c,
        )
        if not m_name:
            m_name = re.search(
                r"(?:^\d{1,2}\.\s*|^#+\s*)?((?:Hotel|The|Taj|OYO|Treebo|FabHotel|Zostel|Lemon\s+Tree)\s+[A-Z][A-Za-z0-9&'.\-]+(?:\s+[A-Za-z0-9&'.\-]+){0,5})",
                c,
            )
        if not m_name:
            continue
        h_name = " ".join(m_name.group(1).split()).strip(" .,:-–—")
        if len(h_name) < 5 or h_name.lower() in seen_names:
            continue
        seen_names.add(h_name.lower())

        price_str = m_pr.group(1).strip()
        total_price = ""
        m_num = re.search(r"([\d,]+(?:\.\d{1,2})?)", price_str)
        if m_num and nights > 1:
            try:
                p_val = float(m_num.group(1).replace(",", ""))
                sym = price_str[: m_num.start()].strip() or "₹"
                total_price = f"{sym}{int(round(p_val * nights)):,}"
            except Exception:
                total_price = ""

        m_rat = re.search(r"\b(\d\.\d)\s*(?:/\s*(?:5|10)|stars?\s+guest|rating|out\s+of\s+(?:5|10))\b", c, flags=re.I)
        if not m_rat:
            m_rat = re.search(r"\b(?:rated|rating[:\s]+)\s*(\d\.\d)\b", c, flags=re.I)
        guest_rating = m_rat.group(1) if m_rat else ""

        m_star = re.search(r"\b([1-5][- ]star)\b", c, flags=re.I)
        star_cat = m_star.group(1) if m_star else ""

        m_rev = re.search(r"\b([\d,]+)\s+reviews?\b", c, flags=re.I)
        rev_cnt = m_rev.group(1) if m_rev else ""

        amenities = [label for label, pat in _AMENITY_PATTERNS if re.search(pat, c, flags=re.I)]

        breakfast_status = "Unverified"
        if re.search(r"\b(?:free\s+breakfast|breakfast\s+included|complimentary\s+breakfast|with\s+breakfast)\b", c, flags=re.I):
            breakfast_status = "Included"
        elif re.search(r"\bbreakfast\s+(?:available|extra|paid|at\s+additional|charges)\b", c, flags=re.I):
            breakfast_status = "Paid add-on"
        elif re.search(r"\b(?:no\s+breakfast|breakfast\s+not\s+included)\b", c, flags=re.I):
            breakfast_status = "Not included"

        cancellation_policy = ""
        if re.search(r"\bfree\s+cancellation\b", c, flags=re.I):
            cancellation_policy = "Free cancellation"
        elif re.search(r"\bnon[- ]?refundable\b", c, flags=re.I):
            cancellation_policy = "Non-refundable"

        taxes_status = ""
        if re.search(r"\b(?:incl\.?|including|inclusive\s+of)\s+taxes\b", c, flags=re.I):
            taxes_status = "Incl. taxes"
        elif re.search(r"\b(?:excl\.?|excluding|plus)\s+taxes\b", c, flags=re.I):
            taxes_status = "Excl. taxes"

        m_room = re.search(r"\b((?:deluxe|standard|superior|executive|luxury|family|classic|twin|king|queen)\s+room|suite|dormitory|dorm)\b", c, flags=re.I)
        room_type = m_room.group(1).strip() if m_room else ""

        m_dist = re.search(r"\b(\d+(?:\.\d+)?\s*(?:km|m)\s+from\s+[A-Za-z0-9\s]{2,25}?)(?=[,.|]|$)", c, flags=re.I)
        landmark_distance = m_dist.group(1).strip() if m_dist else ""

        candidates.append({
            "entity_type": "hotel",
            "name": h_name,
            "location": dest or "",
            "price": price_str,
            "total_price": total_price,
            "guest_rating": guest_rating,
            "star_category": star_cat,
            "review_count": rev_cnt,
            "amenities": amenities,
            "breakfast_status": breakfast_status,
            "cancellation_policy": cancellation_policy,
            "taxes_status": taxes_status,
            "room_type": room_type,
            "landmark_distance": landmark_distance,
            "image": image_url,
            "price_indicative": not bool(hp.get("check_in")),
            "raw_text": c,
            "attribution": f"{dest} • {price_str}/night" + (f" • Rating {guest_rating}" if guest_rating else ""),
            "link": source_url,
            "source_url": source_url,
            "source_title": source_title or source_url,
            "retrieved_at": now_iso,
        })
    return candidates


def build_hotel_deliverable(
    hotels: List[Dict[str, Any]],
    intent_contract: Dict[str, Any],
    external_links: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Build structured hotel_results deliverable with comparison & trade-off recommendation."""
    hp = intent_contract.get("hotel_params") or {}
    stay = {
        "destination": hp.get("destination") or "",
        "check_in": hp.get("check_in") or "Flexible (indicative rates)",
        "check_out": hp.get("check_out") or "",
        "nights": hp.get("nights") or 1,
        "guests": hp.get("guests") or 2,
        "rooms": hp.get("rooms") or 1,
        "is_default_guests": bool(hp.get("is_default_guests", not bool(hp.get("guests")))),
        "is_default_nights": not bool(hp.get("nights")),
        "price_indicative": not bool(hp.get("check_in")),
        "max_budget": intent_contract.get("max_budget"),
        "budget_scope": hp.get("budget_scope") or "per_night",
        "currency": intent_contract.get("currency") or "INR",
        "required_amenities": hp.get("required_amenities") or [],
    }

    def _p_num(h: Dict[str, Any]) -> float:
        m = re.search(r"([\d,]+(?:\.\d{1,2})?)", str(h.get("price") or ""))
        return float(m.group(1).replace(",", "")) if m else 1e12

    def _r_num(h: Dict[str, Any]) -> float:
        m = re.search(r"(\d+(?:\.\d+)?)", str(h.get("guest_rating") or ""))
        return float(m.group(1)) if m else 0.0

    req_curr = str(stay["currency"]).upper()
    same_curr = [h for h in hotels if (not h.get("currency") or str(h.get("currency")).upper() == req_curr)]
    cheapest = min(same_curr, key=_p_num) if same_curr else None
    rated_hotels = [h for h in hotels if _r_num(h) > 0]
    top_rated = max(rated_hotels, key=_r_num) if rated_hotels else None

    raw_low = str(intent_contract.get("original_request") or "").lower()
    priority = "balanced"
    if any(k in raw_low for k in ("highest rated", "best rated", "top rated", "rating")):
        priority = "rating"
    elif hp.get("required_amenities") or any(k in raw_low for k in ("wi-fi", "wifi", "breakfast", "pool", "parking", "gym", "spa")):
        priority = "amenity"
    elif hp.get("hotel_category") in ("5-star", "5 star", "luxury", "resort", "boutique"):
        priority = "luxury"
    elif any(k in raw_low for k in ("near ", "close to", "distance", "airport")):
        priority = "landmark"
    elif hp.get("check_in"):
        priority = "date_specific"
    elif any(k in raw_low for k in ("cheapest", "budget", "under ", "ke andar")):
        priority = "budget"

    recommendation = None
    if hotels:
        rec_pool = same_curr or hotels
        best_h = None
        if priority == "rating" and rated_hotels:
            r_pool = [h for h in rated_hotels if h in rec_pool] or rated_hotels
            best_h = max(r_pool, key=_r_num)
        elif priority == "budget" and cheapest:
            best_h = cheapest
        else:
            best_h = max(
                rec_pool,
                key=lambda h: (_r_num(h) * 2.0) + len(h.get("amenities") or []) * 0.5 - (_p_num(h) / 5000.0),
            )
        if best_h is not None:
            bits = [str(best_h.get("price") or "verified rate")]
            if best_h.get("guest_rating"):
                bits.append(f"guest rating {best_h['guest_rating']}")
            if best_h.get("amenities"):
                bits.append(", ".join((best_h.get("amenities") or [])[:3]))
            recommendation = (
                f"Recommended: {best_h.get('name')} ({priority.replace('_', ' ')} priority • {' • '.join(bits)}). "
                f"Verify exact date availability and taxes on the listing page."
            )

    wants_breakfast = "breakfast" in raw_low
    wants_cancel = any(k in raw_low for k in ("cancellation", "refundable", "cancel"))
    has_rating = any(bool(h.get("guest_rating")) for h in hotels) or priority == "rating"
    has_total = any(bool(h.get("total_price")) for h in hotels)
    has_cancel = any(bool(h.get("cancellation_policy")) for h in hotels) or wants_cancel
    has_amens = any(bool(h.get("amenities")) for h in hotels) or bool(hp.get("required_amenities"))

    comp_cols: List[str] = ["Hotel", "Location", "Price / Night"]
    if has_total:
        comp_cols.append("Est. Total")
    if has_rating:
        comp_cols.append("Guest Rating")
    if wants_breakfast:
        comp_cols.append("Breakfast")
    if has_cancel:
        comp_cols.append("Cancellation")
    if has_amens:
        comp_cols.append("Amenities")
    comp_cols.append("Source")

    comp_table = None
    if len(hotels) >= 2:
        rows_h: List[List[str]] = []
        for h in hotels:
            row_vals: List[str] = [
                h.get("name") or "—",
                h.get("location") or stay["destination"] or "—",
                h.get("price") or "—",
            ]
            if "Est. Total" in comp_cols:
                row_vals.append(h.get("total_price") or "—")
            if "Guest Rating" in comp_cols:
                row_vals.append(h.get("guest_rating") or "Unverified")
            if "Breakfast" in comp_cols:
                row_vals.append(h.get("breakfast_status") or "Unverified")
            if "Cancellation" in comp_cols:
                row_vals.append(h.get("cancellation_policy") or "Unverified")
            if "Amenities" in comp_cols:
                row_vals.append(", ".join(h.get("amenities") or []) or "Unverified")
            row_vals.append(h.get("platform") or h.get("source_title") or "Listing")
            rows_h.append(row_vals)
        comp_table = {"headers": comp_cols, "rows": rows_h}

    amens_avail = sorted(set(a for h in hotels for a in (h.get("amenities") or [])))
    cats_avail = sorted(set(str(h.get("star_category") or "") for h in hotels if h.get("star_category")))
    presentation = {
        "result_type": "hotel_results",
        "priority": priority,
        "primary_fields": ["price", "location", "guest_rating"] if priority in ("budget", "rating") else [priority, "price", "location"],
        "comparison_columns": comp_cols,
        "filters": {
            "amenities": amens_avail,
            "categories": cats_avail if len(cats_avail) >= 2 else [],
        },
        "sort_options": (["price_asc"] if cheapest else []) + (["rating_desc"] if rated_hotels else []),
        "recommendation_criteria": priority,
    }

    return {
        "type": "hotel_results",
        "format": "hotel_results",
        "entity_type": "hotel",
        "stay": stay,
        "hotels": hotels,
        "items": hotels,
        "cheapest_name": (best_h.get("name") if (hotels and best_h) else (cheapest.get("name") if cheapest else None)),
        "cheapest_price": (best_h.get("price") if (hotels and best_h) else (cheapest.get("price") if cheapest else None)),
        "top_rated_name": top_rated.get("name") if (top_rated and _r_num(top_rated) > 0) else None,
        "top_rated_score": top_rated.get("guest_rating") if (top_rated and _r_num(top_rated) > 0) else None,
        "comparison_table": comp_table,
        "recommendation": recommendation,
        "presentation": presentation,
        "disclaimer": "Prices are read-only observations; confirm exact dates, taxes, and availability on the booking site.",
        "external_search_links": external_links or [],
        "sources": list(dict.fromkeys(h.get("source_url") or h.get("link") for h in hotels if h.get("source_url") or h.get("link"))),
    }
