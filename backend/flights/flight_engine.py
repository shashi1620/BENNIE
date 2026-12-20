"""General-purpose Flight Search extraction, airport code resolution, and comparison helpers."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

_CITY_IATA: Dict[str, str] = {
    # India
    "bengaluru": "BLR", "bangalore": "BLR", "blr": "BLR",
    "delhi": "DEL", "new delhi": "DEL", "del": "DEL",
    "mumbai": "BOM", "bombay": "BOM", "bom": "BOM",
    "ranchi": "IXR", "ixr": "IXR",
    "goa": "GOI", "goi": "GOI", "mopa": "GOX", "gox": "GOX",
    "hyderabad": "HYD", "hyd": "HYD",
    "chennai": "MAA", "madras": "MAA", "maa": "MAA",
    "kolkata": "CCU", "calcutta": "CCU", "ccu": "CCU",
    "pune": "PNQ", "pnq": "PNQ",
    "ahmedabad": "AMD", "amd": "AMD",
    "jaipur": "JAI", "jai": "JAI",
    "kochi": "COK", "cochin": "COK", "cok": "COK",
    "lucknow": "LKO", "lko": "LKO",
    "patna": "PAT", "pat": "PAT",
    "chandigarh": "IXC", "ixc": "IXC",
    "varanasi": "VNS", "vns": "VNS",
    "indore": "IDR", "idr": "IDR",
    "bhopal": "BHO", "bho": "BHO",
    "bhubaneswar": "BBI", "bbi": "BBI",
    "guwahati": "GAU", "gau": "GAU",
    "srinagar": "SXR", "sxr": "SXR",
    "leh": "IXL", "ixl": "IXL",
    "amritsar": "ATQ", "atq": "ATQ",
    "nagpur": "NAG", "nag": "NAG",
    "coimbatore": "CJB", "cjb": "CJB",
    "thiruvananthapuram": "TRV", "trivandrum": "TRV", "trv": "TRV",
    "kozhikode": "CCJ", "calicut": "CCJ", "ccj": "CCJ",
    "mangaluru": "IXE", "mangalore": "IXE", "ixe": "IXE",
    "madurai": "IXM", "ixm": "IXM",
    "visakhapatnam": "VTZ", "vizag": "VTZ", "vtz": "VTZ",
    "udaipur": "UDR", "udr": "UDR",
    "jodhpur": "JDH", "jdh": "JDH",
    "dehradun": "DED", "ded": "DED",
    "bagdogra": "IXB", "darjeeling": "IXB", "ixb": "IXB",
    "port blair": "IXZ", "andaman": "IXZ", "ixz": "IXZ",
    "surat": "STV", "stv": "STV",
    "vadodara": "BDQ", "baroda": "BDQ", "bdq": "BDQ",
    "raipur": "RPR", "rpr": "RPR",
    "tirupati": "TIR", "tir": "TIR",
    # International
    "dubai": "DXB", "dxb": "DXB",
    "abu dhabi": "AUH", "auh": "AUH",
    "doha": "DOH", "doh": "DOH",
    "riyadh": "RUH", "ruh": "RUH",
    "jeddah": "JED", "jed": "JED",
    "muscat": "MCT", "mct": "MCT",
    "singapore": "SIN", "sin": "SIN",
    "bangkok": "BKK", "bkk": "BKK", "dmk": "DMK",
    "phuket": "HKT", "hkt": "HKT",
    "kuala lumpur": "KUL", "kul": "KUL",
    "bali": "DPS", "denpasar": "DPS", "dps": "DPS",
    "hanoi": "HAN", "han": "HAN",
    "ho chi minh": "SGN", "saigon": "SGN", "sgn": "SGN",
    "kathmandu": "KTM", "ktm": "KTM",
    "colombo": "CMB", "cmb": "CMB",
    "male": "MLE", "maldives": "MLE", "mle": "MLE",
    "hong kong": "HKG", "hkg": "HKG",
    "tokyo": "HND", "hnd": "HND", "nrt": "NRT",
    "osaka": "KIX", "kix": "KIX",
    "seoul": "ICN", "icn": "ICN",
    "london": "LHR", "lhr": "LHR", "lgw": "LGW", "stn": "STN",
    "paris": "CDG", "cdg": "CDG", "ory": "ORY",
    "frankfurt": "FRA", "fra": "FRA",
    "munich": "MUC", "muc": "MUC",
    "amsterdam": "AMS", "ams": "AMS",
    "zurich": "ZRH", "zrh": "ZRH",
    "rome": "FCO", "fco": "FCO",
    "milan": "MXP", "mxp": "MXP",
    "madrid": "MAD", "mad": "MAD",
    "barcelona": "BCN", "bcn": "BCN",
    "istanbul": "IST", "ist": "IST",
    "new york": "JFK", "jfk": "JFK", "ewr": "EWR", "lga": "LGA",
    "san francisco": "SFO", "sfo": "SFO",
    "los angeles": "LAX", "lax": "LAX",
    "chicago": "ORD", "ord": "ORD",
    "seattle": "SEA", "sea": "SEA",
    "boston": "BOS", "bos": "BOS",
    "toronto": "YYZ", "yyz": "YYZ",
    "vancouver": "YVR", "yvr": "YVR",
    "sydney": "SYD", "syd": "SYD",
    "melbourne": "MEL", "mel": "MEL",
    "auckland": "AKL", "akl": "AKL",
    "cairo": "CAI", "cai": "CAI",
    "nairobi": "NBO", "nbo": "NBO",
}

_MULTI_AIRPORT_CITIES: Dict[str, List[str]] = {
    "goa": ["GOI", "GOX"],
    "london": ["LHR", "LGW", "STN"],
    "new york": ["JFK", "EWR", "LGA"],
    "tokyo": ["HND", "NRT"],
    "paris": ["CDG", "ORY"],
    "bangkok": ["BKK", "DMK"],
    "milan": ["MXP", "LIN"],
    "chicago": ["ORD", "MDW"],
}


def resolve_city_airports(place: str) -> List[str]:
    """Return all known IATA codes for a multi-airport city, or [primary_code]."""
    low = " ".join(str(place or "").split()).strip().lower()
    if low in _MULTI_AIRPORT_CITIES:
        return list(_MULTI_AIRPORT_CITIES[low])
    code = resolve_airport_code(place)
    return [code] if code else []

_AIRLINE_PAT = (
    r"IndiGo|Air\s+India\s+Express|Air\s+India|Akasa\s+Air|SpiceJet|Vistara|"
    r"Alliance\s+Air|Star\s+Air|Emirates|Singapore\s+Airlines|Qatar\s+Airways|"
    r"Etihad(?:\s+Airways)?|Lufthansa|British\s+Airways|Air\s+France|KLM|"
    r"Thai\s+Airways|Malaysia\s+Airlines|ANA|JAL|United(?:\s+Airlines)?|Delta|American\s+Airlines|"
    r"flydubai|AirAsia|Scoot|Cathay\s+Pacific|Turkish\s+Airlines"
)


def resolve_airport_code(place: str) -> str:
    """Resolve city/airport string to a 3-letter IATA code when known, else uppercase abbreviation."""
    p = " ".join(str(place or "").split()).strip()
    if not p:
        return ""
    if re.fullmatch(r"[A-Z]{3}", p):
        return p
    low = p.lower()
    if low in _CITY_IATA:
        return _CITY_IATA[low]
    for k, code in _CITY_IATA.items():
        if k in low:
            return code
    return re.sub(r"[^A-Z]", "", p.upper())[:3] or p[:3].upper()


def parse_duration_minutes(dur_str: str) -> Optional[int]:
    if not dur_str:
        return None
    m = re.search(r"(\d+)\s*h(?:ours?|rs?)?\s*(?:(\d+)\s*m)?", dur_str, flags=re.I)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m2 = re.search(r"(\d+)\s*m(?:ins?|inutes?)?", dur_str, flags=re.I)
    if m2:
        return int(m2.group(1))
    return None


def extract_flights_from_text(
    text: str,
    source_url: str,
    source_title: str = "",
    travel_params: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Extract individual flight candidate records from observed DOM or provider text."""
    if not text or not source_url.startswith("http"):
        return []
    tp = travel_params or {}
    orig_code = resolve_airport_code(tp.get("origin") or "")
    dest_code = resolve_airport_code(tp.get("destination") or "")
    now_iso = datetime.now(timezone.utc).isoformat()
    candidates: List[Dict[str, Any]] = []

    # Split into line/segment windows so attributes stay bound to the same flight
    chunks = re.split(r"\n+|(?=\b(?:" + _AIRLINE_PAT + r")\b)", text, flags=re.I)
    for chunk in chunks:
        c = " ".join(chunk.split()).strip()
        if len(c) < 18 or len(c) > 420:
            continue
        m_air = re.search(rf"\b({_AIRLINE_PAT})\b", c, flags=re.I)
        m_fnum = re.search(r"\b([A-Z0-9]{2}[-\s]?\d{3,4})\b", c)
        m_times = re.findall(r"\b(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)\b", c, flags=re.I)
        m_price = re.search(r"((?:₹|\bRs\.?|\bINR|\$|\bUSD|€|\bEUR)\s*\d[\d,]*(?:\.\d{1,2})?)", c, flags=re.I)
        if not (m_air and m_price and (len(m_times) >= 2 or m_fnum)):
            continue

        airline = m_air.group(1).strip()
        fnum = m_fnum.group(1).strip() if m_fnum else ""
        dep_t = m_times[0] if len(m_times) >= 1 else ""
        arr_t = m_times[1] if len(m_times) >= 2 else ""
        timing = f"{dep_t} - {arr_t}" if (dep_t and arr_t) else dep_t

        m_dur = re.search(r"\b(\d{1,2}\s*h(?:ours?|rs?)?(?:\s*\d{1,2}\s*m(?:ins?)?)?)\b", c, flags=re.I)
        duration = m_dur.group(1).strip() if m_dur else ""

        stops = ""
        if re.search(r"\b(?:non[- ]?stop|direct)\b", c, flags=re.I):
            stops = "Non-stop"
        else:
            m_st = re.search(r"\b(\d+\s*stops?)\b", c, flags=re.I)
            if m_st:
                stops = m_st.group(1).strip()

        m_bag = re.search(r"\b(\d+\s*kg\s*(?:check-?in|cabin|baggage)?)\b", c, flags=re.I)
        baggage = m_bag.group(1).strip() if m_bag else ""

        refundability = ""
        if re.search(r"\bnon[- ]?refundable\b", c, flags=re.I):
            refundability = "Non-refundable"
        elif re.search(r"\brefundable\b", c, flags=re.I):
            refundability = "Refundable"

        layover = ""
        m_via = re.search(r"\bvia\s+([A-Z]{3}|[A-Za-z][A-Za-z\s]{2,18})(?=\s|$|,)", c)
        if m_via:
            layover = m_via.group(1).strip()

        pax = int(tp.get("passengers") or 1)
        price_str = m_price.group(1).strip()
        total_fare = ""
        if pax > 1:
            m_pnum = re.search(r"([\d,]+(?:\.\d{1,2})?)", price_str)
            if m_pnum:
                try:
                    pv = float(m_pnum.group(1).replace(",", ""))
                    sym = price_str[: m_pnum.start()].strip() or "₹"
                    total_fare = f"{sym}{int(round(pv * pax)):,} (for {pax} pax)"
                except Exception:
                    total_fare = ""

        name = f"{airline} {fnum}".strip() if fnum else airline
        candidates.append({
            "entity_type": "flight",
            "name": name,
            "airline": airline,
            "flight_number": fnum,
            "origin_code": orig_code,
            "dest_code": dest_code,
            "departure_time": dep_t,
            "arrival_time": arr_t,
            "timing": timing,
            "duration": duration,
            "stops": stops or "Unverified",
            "layover": layover,
            "price": price_str,
            "total_fare": total_fare,
            "cabin_class": tp.get("cabin_class") or "Economy",
            "baggage": baggage,
            "refundability": refundability,
            "travel_date": tp.get("date") or "",
            "raw_text": c,
            "attribution": f"{timing} • {duration} • {stops}".strip(" •"),
            "link": source_url,
            "source_url": source_url,
            "source_title": source_title or source_url,
            "retrieved_at": now_iso,
        })
    return candidates


def build_flight_deliverable(
    flights: List[Dict[str, Any]],
    intent_contract: Dict[str, Any],
    external_links: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Build structured flight_results deliverable with comparison & trade-off recommendation."""
    tp = intent_contract.get("travel_params") or {}
    orig = tp.get("origin") or ""
    dest = tp.get("destination") or ""
    route_info = {
        "origin": orig,
        "origin_code": resolve_airport_code(orig),
        "destination": dest,
        "dest_code": resolve_airport_code(dest),
        "date": tp.get("date") or "Flexible",
        "return_date": tp.get("return_date") or "",
        "trip_type": tp.get("trip_type") or "one-way",
        "passengers": tp.get("passengers") or 1,
        "cabin_class": tp.get("cabin_class") or "Economy",
        "max_budget": intent_contract.get("max_budget"),
        "currency": intent_contract.get("currency") or "INR",
        "direct_only": bool(tp.get("direct_only")),
    }

    def _price_num(f: Dict[str, Any]) -> float:
        m = re.search(r"([\d,]+(?:\.\d{1,2})?)", str(f.get("price") or ""))
        return float(m.group(1).replace(",", "")) if m else 1e12

    def _dur_num(f: Dict[str, Any]) -> int:
        d = parse_duration_minutes(str(f.get("duration") or ""))
        return d if d is not None else 10**6

    req_curr = str(route_info.get("currency") or "INR").upper()
    same_curr_flights = [
        f for f in flights
        if (not f.get("currency") or str(f.get("currency")).upper() == req_curr)
    ]
    cheapest_pool = same_curr_flights or []
    cheapest = min(cheapest_pool, key=_price_num) if cheapest_pool else None
    with_dur = [f for f in flights if _dur_num(f) < 10**6]
    fastest = min(with_dur, key=_dur_num) if with_dur else None
    direct_flights = [f for f in flights if "non-stop" in str(f.get("stops") or "").lower() or "direct" in str(f.get("stops") or "").lower()]

    raw_low = str(intent_contract.get("original_request") or "").lower()
    priority = "balanced"
    if any(k in raw_low for k in ("fastest", "shortest", "quickest")):
        priority = "fastest"
    elif tp.get("direct_only") or any(k in raw_low for k in ("nonstop", "non-stop", "direct")):
        priority = "direct"
    elif any(k in raw_low for k in ("baggage", "luggage", "check-in bag")):
        priority = "baggage"
    elif any(k in raw_low for k in ("refundable", "cancellation", "flexible")):
        priority = "refundability"
    elif any(k in raw_low for k in ("cheapest", "lowest", "budget", "under ")):
        priority = "budget"

    recommendation = None
    if flights:
        rec_pool = cheapest_pool or flights
        best_f = None
        if priority == "fastest":
            if fastest and (not rec_pool or fastest in rec_pool):
                best_f = fastest
        elif priority == "direct" and direct_flights:
            d_pool = [f for f in direct_flights if f in rec_pool] or direct_flights
            best_f = min(d_pool, key=lambda f: _price_num(f) + (_dur_num(f) * 6 if _dur_num(f) < 10**6 else 0))
        elif priority == "baggage":
            bag_pool = [f for f in rec_pool if f.get("baggage")]
            if bag_pool:
                best_f = min(bag_pool, key=_price_num)
        elif priority == "refundability":
            ref_pool = [f for f in rec_pool if "refundable" in str(f.get("refundability") or "").lower() and "non" not in str(f.get("refundability") or "").lower()]
            if ref_pool:
                best_f = min(ref_pool, key=_price_num)

        if best_f is None and priority not in ("fastest", "baggage", "refundability"):
            best_f = min(
                rec_pool,
                key=lambda f: (
                    (0 if ("non-stop" in str(f.get("stops") or "").lower() or "direct" in str(f.get("stops") or "").lower()) else 1200)
                    + _price_num(f)
                    + (_dur_num(f) * 8 if _dur_num(f) < 10**6 else 0)
                ),
            )
        if best_f is not None:
            reasons = []
            if best_f.get("price"):
                reasons.append(f"fare {best_f['price']}")
            if best_f.get("duration"):
                reasons.append(f"duration {best_f['duration']}")
            if best_f.get("stops") and best_f.get("stops") != "Unverified":
                reasons.append(str(best_f["stops"]))
            if priority == "baggage" and best_f.get("baggage"):
                reasons.append(f"baggage {best_f['baggage']}")
            if priority == "refundability" and best_f.get("refundability"):
                reasons.append(str(best_f["refundability"]))
            recommendation = (
                f"Recommended: {best_f.get('name')} ({priority.replace('_', ' ')} priority • {', '.join(reasons)}). "
                f"Fares and seat availability are subject to change on the booking site."
            )

    has_dur = any(bool(f.get("duration")) for f in flights)
    has_bag = any(bool(f.get("baggage")) for f in flights) or priority == "baggage"
    has_ref = any(bool(f.get("refundability")) for f in flights) or priority == "refundability"
    has_stops = any(f.get("stops") and f.get("stops") != "Unverified" for f in flights) or priority == "direct"

    comp_cols: List[str] = ["Airline / Flight", "Timing"]
    if has_dur or priority == "fastest":
        comp_cols.append("Duration")
    if has_stops:
        comp_cols.append("Stops")
    if has_bag:
        comp_cols.append("Baggage")
    if has_ref:
        comp_cols.append("Refundability")
    comp_cols.extend(["Fare", "Source"])

    comp_table = None
    if len(flights) >= 2:
        rows_c: List[List[str]] = []
        for f in flights:
            row_vals: List[str] = [
                f.get("name") or f.get("airline") or "—",
                f.get("timing") or "—",
            ]
            if "Duration" in comp_cols:
                row_vals.append(f.get("duration") or "Unverified")
            if "Stops" in comp_cols:
                row_vals.append(f.get("stops") or "Unverified")
            if "Baggage" in comp_cols:
                row_vals.append(f.get("baggage") or "Unverified")
            if "Refundability" in comp_cols:
                row_vals.append(f.get("refundability") or "Unverified")
            row_vals.extend([
                f.get("price") or "—",
                f.get("platform") or f.get("source_title") or "Listing",
            ])
            rows_c.append(row_vals)
        comp_table = {"headers": comp_cols, "rows": rows_c}

    airlines_avail = sorted(set(str(f.get("airline") or "") for f in flights if f.get("airline")))
    stops_avail = sorted(set(str(f.get("stops") or "") for f in flights if f.get("stops") and f.get("stops") != "Unverified"))
    presentation = {
        "result_type": "flight_results",
        "priority": priority,
        "primary_fields": ["price", "timing", "duration"] if priority == "budget" else ([priority, "timing", "price"]),
        "comparison_columns": comp_cols,
        "filters": {
            "airlines": airlines_avail if len(airlines_avail) >= 2 else [],
            "stops": stops_avail if len(stops_avail) >= 2 else [],
        },
        "sort_options": (["price_asc"] if cheapest else []) + (["duration_asc"] if fastest else []),
        "recommendation_criteria": priority,
    }

    return {
        "type": "flight_results",
        "format": "flight_results",
        "entity_type": "flight",
        "route": route_info,
        "flights": flights,
        "items": flights,
        "cheapest_name": cheapest.get("name") if cheapest else None,
        "cheapest_price": cheapest.get("price") if cheapest else None,
        "fastest_name": fastest.get("name") if fastest else None,
        "fastest_duration": fastest.get("duration") if fastest else None,
        "direct_count": len(direct_flights),
        "comparison_table": comp_table,
        "recommendation": recommendation,
        "presentation": presentation,
        "disclaimer": "Fares and seat availability are read-only observations and may change at checkout.",
        "external_search_links": external_links or [],
        "sources": list(dict.fromkeys(f.get("source_url") or f.get("link") for f in flights if f.get("source_url") or f.get("link"))),
    }
