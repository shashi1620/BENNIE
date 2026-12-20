"""
SerpApi Provider Adapter for structured Shopping, Flight, and Hotel discovery.
Supports google_shopping, google_flights, and google_hotels with:
- Secret redaction (never logs or returns SERPAPI_API_KEY)
- Persistent caching & request deduplication
- Hourly (50/hr) and monthly (250/mo) quota + exhibition reserve enforcement
- Circuit breaker & sanitized health/usage telemetry
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

_ROOT_DIR = Path(__file__).resolve().parents[2]
_DATA_DIR = _ROOT_DIR / "data"
_CACHE_PATH = _DATA_DIR / "serpapi_cache.json"
_USAGE_PATH = _DATA_DIR / "serpapi_usage.json"

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
SERPAPI_ACCOUNT_ENDPOINT = "https://serpapi.com/account.json"

MONTHLY_LIMIT = 250
HOURLY_LIMIT = 50
EXHIBITION_RESERVE = 100
CACHE_TTL_SECONDS = 86400  # 24h


class SerpApiProvider:
    """Async SerpApi client with persistent cache, quota accounting, and circuit breaker."""

    _inflight: Dict[str, asyncio.Task] = {}
    _consecutive_failures: int = 0
    _circuit_open_until: float = 0.0
    _account_quota_cache: Optional[Dict[str, Any]] = None
    _account_quota_ts: float = 0.0

    @classmethod
    def _get_api_key(cls) -> str:
        load_dotenv(override=False)
        return os.environ.get("SERPAPI_API_KEY", "").strip()

    @classmethod
    def is_configured(cls) -> bool:
        return bool(cls._get_api_key())

    @classmethod
    def sanitize(cls, text: Any) -> str:
        s = str(text or "")
        key = cls._get_api_key()
        if key:
            s = s.replace(key, "[REDACTED]")
        s = re.sub(r"(api_key=)[^&\s\"']+", r"\1[REDACTED]", s, flags=re.IGNORECASE)
        return s

    @classmethod
    def _load_json(cls, path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return dict(default)

    @classmethod
    def _save_json(cls, path: Path, data: Dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def _load_usage(cls) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        cur_m = now.strftime("%Y-%m")
        cur_h = now.strftime("%Y-%m-%dT%H")
        u = cls._load_json(
            _USAGE_PATH,
            {
                "month": cur_m,
                "monthly_used": 0,
                "hour": cur_h,
                "hourly_used": 0,
                "cache_hits": 0,
                "failed_requests": 0,
                "by_engine": {},
                "last_success_at": None,
                "recent_errors": [],
            },
        )
        if u.get("month") != cur_m:
            u["month"] = cur_m
            u["monthly_used"] = 0
            u["by_engine"] = {}
        if u.get("hour") != cur_h:
            u["hour"] = cur_h
            u["hourly_used"] = 0
        return u

    @classmethod
    def _record_usage(cls, engine: str, *, cached: bool = False, failed: bool = False, error: str = "") -> None:
        u = cls._load_usage()
        if cached:
            u["cache_hits"] = int(u.get("cache_hits") or 0) + 1
        elif failed:
            u["failed_requests"] = int(u.get("failed_requests") or 0) + 1
            if error:
                errs = list(u.get("recent_errors") or [])
                errs.append({"at": datetime.now(timezone.utc).isoformat(), "engine": engine, "error": cls.sanitize(error)[:180]})
                u["recent_errors"] = errs[-8:]
        else:
            u["monthly_used"] = int(u.get("monthly_used") or 0) + 1
            u["hourly_used"] = int(u.get("hourly_used") or 0) + 1
            by_eng = dict(u.get("by_engine") or {})
            by_eng[engine] = int(by_eng.get(engine) or 0) + 1
            u["by_engine"] = by_eng
            u["last_success_at"] = datetime.now(timezone.utc).isoformat()
        cls._save_json(_USAGE_PATH, u)

    @classmethod
    def get_usage_stats(cls) -> Dict[str, Any]:
        u = cls._load_usage()
        monthly_used = int(u.get("monthly_used") or 0)
        hourly_used = int(u.get("hourly_used") or 0)
        remaining = max(0, MONTHLY_LIMIT - monthly_used)
        now_ts = time.monotonic()
        circuit_open = now_ts < cls._circuit_open_until
        health = "unconfigured"
        if cls.is_configured():
            health = "degraded" if circuit_open else "healthy"
        return {
            "configured": cls.is_configured(),
            "health": health,
            "circuit_open": circuit_open,
            "supported_domains": ["shopping", "flight", "hotel"],
            "engines": ["google_shopping", "google_flights", "google_hotels"],
            "monthly_limit": MONTHLY_LIMIT,
            "monthly_used": monthly_used,
            "hourly_limit": HOURLY_LIMIT,
            "hourly_used": hourly_used,
            "remaining_quota_estimate": remaining,
            "exhibition_reserve": EXHIBITION_RESERVE,
            "cache_hits": int(u.get("cache_hits") or 0),
            "failed_requests": int(u.get("failed_requests") or 0),
            "by_engine": u.get("by_engine") or {},
            "last_success_at": u.get("last_success_at"),
            "recent_errors": u.get("recent_errors") or [],
            "account_quota": cls._account_quota_cache,
        }

    @classmethod
    async def fetch_account_quota(cls) -> Optional[Dict[str, Any]]:
        key = cls._get_api_key()
        if not key:
            return None
        if cls._account_quota_cache and (time.monotonic() - cls._account_quota_ts) < 300:
            return cls._account_quota_cache
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(SERPAPI_ACCOUNT_ENDPOINT, params={"api_key": key})
                if r.status_code == 200:
                    d = r.json()
                    q = {
                        "plan_name": d.get("plan_name"),
                        "searches_per_month": d.get("searches_per_month"),
                        "this_month_usage": d.get("this_month_usage"),
                        "plan_searches_left": d.get("plan_searches_left"),
                        "total_searches_left": d.get("total_searches_left"),
                        "this_hour_searches": d.get("this_hour_searches"),
                    }
                    cls._account_quota_cache = q
                    cls._account_quota_ts = time.monotonic()
                    return q
        except Exception:
            pass
        return cls._account_quota_cache

    @classmethod
    def _cache_key(cls, engine: str, params: Dict[str, Any]) -> str:
        clean = {k: v for k, v in sorted(params.items()) if k != "api_key" and v is not None and v != ""}
        blob = json.dumps({"engine": engine, "params": clean}, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    @classmethod
    async def _request(cls, engine: str, params: Dict[str, Any], *, protect_reserve: bool = False) -> Dict[str, Any]:
        key = cls._get_api_key()
        if not key:
            return {"success": False, "error": "SERPAPI_API_KEY is not configured in .env.", "results": {}}

        ck = cls._cache_key(engine, params)
        cache = cls._load_json(_CACHE_PATH, {})
        entry = cache.get(ck)
        if isinstance(entry, dict) and (time.time() - float(entry.get("ts") or 0)) < CACHE_TTL_SECONDS:
            cls._record_usage(engine, cached=True)
            data = dict(entry.get("data") or {})
            data["_cached"] = True
            data["_retrieved_at"] = entry.get("retrieved_at")
            return {"success": True, "cached": True, "data": data}

        if time.monotonic() < cls._circuit_open_until:
            return {"success": False, "error": "SerpApi circuit breaker is temporarily open after repeated failures.", "data": {}}

        u = cls._load_usage()
        m_used = int(u.get("monthly_used") or 0)
        h_used = int(u.get("hourly_used") or 0)
        if h_used >= HOURLY_LIMIT:
            return {"success": False, "error": f"SerpApi hourly limit reached ({h_used}/{HOURLY_LIMIT}).", "data": {}}
        if m_used >= MONTHLY_LIMIT or (protect_reserve and (MONTHLY_LIMIT - m_used) <= EXHIBITION_RESERVE):
            return {"success": False, "error": "SerpApi monthly quota or exhibition reserve limit reached.", "data": {}}

        if ck in cls._inflight:
            return await cls._inflight[ck]

        async def _do_call() -> Dict[str, Any]:
            req_params = {k: v for k, v in params.items() if v is not None and v != ""}
            req_params["engine"] = engine
            req_params["api_key"] = key
            try:
                async with httpx.AsyncClient(timeout=18.0) as client:
                    resp = await client.get(SERPAPI_ENDPOINT, params=req_params)
                if resp.status_code == 401 or resp.status_code == 403:
                    cls._consecutive_failures += 1
                    cls._record_usage(engine, failed=True, error=f"Authentication failed (HTTP {resp.status_code})")
                    return {"success": False, "error": "SerpApi authentication failed. Verify SERPAPI_API_KEY.", "data": {}}
                if resp.status_code == 429:
                    cls._consecutive_failures += 1
                    cls._record_usage(engine, failed=True, error="Rate limit exceeded (HTTP 429)")
                    return {"success": False, "error": "SerpApi rate limit reached (HTTP 429).", "data": {}}
                if resp.status_code != 200:
                    cls._consecutive_failures += 1
                    msg = f"HTTP {resp.status_code}"
                    cls._record_usage(engine, failed=True, error=msg)
                    return {"success": False, "error": f"SerpApi request failed ({msg}).", "data": {}}

                payload = resp.json()
                if payload.get("error"):
                    err_s = cls.sanitize(payload.get("error"))
                    cls._consecutive_failures += 1
                    cls._record_usage(engine, failed=True, error=err_s)
                    return {"success": False, "error": err_s, "data": {}}

                cls._consecutive_failures = 0
                cls._circuit_open_until = 0.0
                cls._record_usage(engine, cached=False, failed=False)

                # Redact any key echoes inside search_metadata URLs before caching/returning
                sm = payload.get("search_metadata")
                if isinstance(sm, dict):
                    for mk in list(sm.keys()):
                        if isinstance(sm[mk], str):
                            sm[mk] = cls.sanitize(sm[mk])

                now_iso = datetime.now(timezone.utc).isoformat()
                cache[ck] = {"ts": time.time(), "retrieved_at": now_iso, "data": payload}
                if len(cache) > 120:
                    oldest = sorted(cache.keys(), key=lambda x: float(cache[x].get("ts") or 0))[:-100]
                    for ok_k in oldest:
                        cache.pop(ok_k, None)
                cls._save_json(_CACHE_PATH, cache)
                payload["_cached"] = False
                payload["_retrieved_at"] = now_iso
                return {"success": True, "cached": False, "data": payload}
            except Exception as exc:
                cls._consecutive_failures += 1
                if cls._consecutive_failures >= 3:
                    cls._circuit_open_until = time.monotonic() + 120.0
                err_s = cls.sanitize(f"{type(exc).__name__}: {exc}")
                cls._record_usage(engine, failed=True, error=err_s)
                return {"success": False, "error": err_s, "data": {}}
            finally:
                cls._inflight.pop(ck, None)

        task = asyncio.create_task(_do_call())
        cls._inflight[ck] = task
        return await task

    @classmethod
    async def search_shopping(
        cls,
        query: str,
        *,
        gl: str = "in",
        hl: str = "en",
        max_price: Optional[float] = None,
        min_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean_q = re.sub(
            r"\b(?:under|below|within|upto|up\s+to)\s+(?:₹|rs\.?|inr|\$|usd|€)?\s*\d[\d,]*(?:\.\d+)?\s*(?:k|hazaar|lakh)?\b",
            " ",
            str(query or ""),
            flags=re.IGNORECASE,
        )
        clean_q = re.sub(r"\b(?:inr|india|price|buy(?:\s+online)?)\b", " ", clean_q, flags=re.IGNORECASE)
        clean_q = re.sub(r"\s+", " ", clean_q).strip() or str(query or "").strip()

        def _extract_shopping_items(data: Dict[str, Any], cached_flag: bool) -> List[Dict[str, Any]]:
            raw_list = list(data.get("shopping_results") or [])
            if not raw_list:
                raw_list = list(data.get("inline_shopping_results") or [])
            if not raw_list:
                for cat_blk in (data.get("categorized_shopping_results") or []):
                    if isinstance(cat_blk, dict):
                        raw_list.extend(list(cat_blk.get("shopping_results") or []))
            now_iso = data.get("_retrieved_at") or datetime.now(timezone.utc).isoformat()
            out_items: List[Dict[str, Any]] = []
            for it in raw_list[:20]:
                link = cls.sanitize(it.get("product_link") or it.get("link") or "")
                if not link.startswith("http"):
                    continue
                price_str = str(it.get("price") or "").strip()
                if not price_str and it.get("extracted_price") is not None:
                    price_str = f"₹{it['extracted_price']}" if gl == "in" else f"${it['extracted_price']}"
                exts = [str(e).strip() for e in (it.get("extensions") or []) if str(e).strip()]
                out_items.append({
                    "entity_type": "product",
                    "name": str(it.get("title") or "").strip(),
                    "text": str(it.get("title") or "").strip(),
                    "price": price_str,
                    "extracted_price": it.get("extracted_price"),
                    "seller": str(it.get("source") or "").strip(),
                    "platform": str(it.get("source") or "").strip(),
                    "image": str(it.get("thumbnail") or "").strip(),
                    "rating": str(it.get("rating") or "").strip(),
                    "review_count": str(it.get("reviews") or "").strip(),
                    "delivery": str(it.get("delivery") or "").strip(),
                    "specs": " • ".join(exts[:5]),
                    "link": link,
                    "source_url": link,
                    "raw_text": f"{it.get('title') or ''} {price_str} {it.get('source') or ''} {' '.join(exts)}".strip(),
                    "retrieved_at": now_iso,
                    "cached": cached_flag,
                })
            return out_items

        params: Dict[str, Any] = {"q": clean_q, "gl": gl, "hl": hl}
        if min_price is not None:
            params["min_price"] = int(min_price)
        if max_price is not None:
            params["max_price"] = int(max_price)
        res = await cls._request("google_shopping", params)
        if not res.get("success"):
            return res
        data = res["data"]
        items = _extract_shopping_items(data, bool(res.get("cached")))
        if not items and max_price is not None:
            # Google Shopping max_price filter can return empty localized results; retry once without max_price and filter locally
            params_unfiltered = {"q": clean_q, "gl": gl, "hl": hl}
            res2 = await cls._request("google_shopping", params_unfiltered)
            if res2.get("success"):
                data = res2["data"]
                items = _extract_shopping_items(data, bool(res2.get("cached")))
                res = res2
        return {"success": True, "cached": bool(res.get("cached")), "items": items, "search_url": cls.sanitize((data.get("search_metadata") or {}).get("google_shopping_url") or "")}

    @classmethod
    async def search_flights(
        cls,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
        *,
        return_date: Optional[str] = None,
        trip_type: int = 2,
        travel_class: int = 1,
        adults: int = 1,
        currency: str = "INR",
        gl: str = "in",
        hl: str = "en",
        stops: Optional[int] = None,
        max_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "departure_id": departure_id,
            "arrival_id": arrival_id,
            "outbound_date": outbound_date,
            "type": trip_type,
            "travel_class": travel_class,
            "adults": max(1, int(adults)),
            "currency": currency,
            "gl": gl,
            "hl": hl,
        }
        if trip_type == 1 and return_date:
            params["return_date"] = return_date
        if stops is not None:
            params["stops"] = stops
        if max_price is not None:
            params["max_price"] = int(max_price)

        res = await cls._request("google_flights", params)
        if not res.get("success"):
            return res
        data = res["data"]
        now_iso = data.get("_retrieved_at") or datetime.now(timezone.utc).isoformat()
        gf_url = cls.sanitize((data.get("search_metadata") or {}).get("google_flights_url") or "https://www.google.com/travel/flights")
        raw_itins = list(data.get("best_flights") or []) + list(data.get("other_flights") or [])
        flights: List[Dict[str, Any]] = []
        class_names = {1: "Economy", 2: "Premium Economy", 3: "Business", 4: "First"}

        for itin in raw_itins[:12]:
            segs = list(itin.get("flights") or [])
            if not segs:
                continue
            first_seg = segs[0]
            last_seg = segs[-1]
            dep_ap = first_seg.get("departure_airport") or {}
            arr_ap = last_seg.get("arrival_airport") or {}
            airline = str(first_seg.get("airline") or "").strip()
            fnum = str(first_seg.get("flight_number") or "").strip()
            dep_time_full = str(dep_ap.get("time") or "").strip()
            arr_time_full = str(arr_ap.get("time") or "").strip()
            dep_t = dep_time_full.split()[-1] if dep_time_full else ""
            arr_t = arr_time_full.split()[-1] if arr_time_full else ""
            timing = f"{dep_t} - {arr_t}" if (dep_t and arr_t) else dep_t

            tot_mins = itin.get("total_duration")
            dur_str = ""
            if isinstance(tot_mins, (int, float)) and tot_mins > 0:
                hrs, mins = divmod(int(tot_mins), 60)
                dur_str = f"{hrs}h {mins}m" if mins else f"{hrs}h"

            layovers = list(itin.get("layovers") or [])
            stop_cnt = max(0, len(segs) - 1)
            stops_str = "Non-stop" if stop_cnt == 0 else f"{stop_cnt} stop{'s' if stop_cnt > 1 else ''}"
            lay_str = ", ".join(
                f"{lv.get('id') or lv.get('name') or ''} ({lv.get('duration')}m)"
                for lv in layovers if lv.get("id") or lv.get("name")
            )

            price_val = itin.get("price")
            sym = "₹" if currency.upper() == "INR" else ("$" if currency.upper() == "USD" else f"{currency} ")
            price_str = f"{sym}{int(round(float(price_val))):,}" if price_val is not None else ""
            total_fare = ""
            if adults > 1 and price_val is not None:
                total_fare = f"{sym}{int(round(float(price_val) * adults)):,} (for {adults} pax)"

            return_leg = None
            dep_tok = itin.get("departure_token")
            if trip_type == 1 and dep_tok and len(flights) < 3:
                try:
                    ret_params = dict(params)
                    ret_params["departure_token"] = dep_tok
                    ret_res = await cls._request("google_flights", ret_params)
                    if ret_res.get("success"):
                        ret_data = ret_res["data"]
                        ret_itins = list(ret_data.get("best_flights") or []) + list(ret_data.get("other_flights") or [])
                        if ret_itins:
                            r_it = ret_itins[0]
                            r_segs = list(r_it.get("flights") or [])
                            if r_segs:
                                r_f, r_l = r_segs[0], r_segs[-1]
                                r_dep_ap = r_f.get("departure_airport") or {}
                                r_arr_ap = r_l.get("arrival_airport") or {}
                                r_dep_t = str(r_dep_ap.get("time") or "").split()[-1] if r_dep_ap.get("time") else ""
                                r_arr_t = str(r_arr_ap.get("time") or "").split()[-1] if r_arr_ap.get("time") else ""
                                r_tot = r_it.get("total_duration")
                                r_dur = f"{int(r_tot)//60}h {int(r_tot)%60}m" if isinstance(r_tot, (int, float)) and r_tot > 0 else ""
                                r_stops = max(0, len(r_segs) - 1)
                                return_leg = {
                                    "airline": str(r_f.get("airline") or "").strip(),
                                    "flight_number": str(r_f.get("flight_number") or "").strip(),
                                    "origin_code": str(r_dep_ap.get("id") or arrival_id).strip(),
                                    "dest_code": str(r_arr_ap.get("id") or departure_id).strip(),
                                    "departure_time": r_dep_t,
                                    "arrival_time": r_arr_t,
                                    "timing": f"{r_dep_t} - {r_arr_t}" if (r_dep_t and r_arr_t) else r_dep_t,
                                    "duration": r_dur,
                                    "stops": "Non-stop" if r_stops == 0 else f"{r_stops} stop{'s' if r_stops > 1 else ''}",
                                    "return_date": return_date or "",
                                }
                                if r_it.get("price") is not None:
                                    price_val = r_it["price"]
                except Exception:
                    return_leg = None

            flights.append({
                "entity_type": "flight",
                "name": f"{airline} {fnum}".strip() or airline,
                "airline": airline,
                "airline_logo": str(itin.get("airline_logo") or first_seg.get("airline_logo") or "").strip(),
                "flight_number": fnum,
                "origin_code": str(dep_ap.get("id") or departure_id).strip(),
                "dest_code": str(arr_ap.get("id") or arrival_id).strip(),
                "departure_time": dep_t,
                "arrival_time": arr_t,
                "timing": timing,
                "duration": dur_str,
                "stops": stops_str,
                "layover": lay_str,
                "trip_type": "round-trip" if trip_type == 1 else "one-way",
                "return_leg": return_leg,
                "price": price_str,
                "total_fare": total_fare,
                "currency": currency.upper(),
                "cabin_class": str(first_seg.get("travel_class") or class_names.get(travel_class, "Economy")),
                "travel_date": outbound_date,
                "link": gf_url,
                "source_url": gf_url,
                "platform": "Google Flights",
                "raw_text": f"{airline} {fnum} {dep_ap.get('id', '')} to {arr_ap.get('id', '')} {timing} {dur_str} {stops_str} {price_str} {currency}",
                "retrieved_at": now_iso,
                "cached": bool(res.get("cached")),
            })
        return {"success": True, "cached": bool(res.get("cached")), "items": flights, "search_url": gf_url}

    @classmethod
    async def search_hotels(
        cls,
        query: str,
        check_in_date: str,
        check_out_date: str,
        *,
        adults: int = 2,
        currency: str = "INR",
        gl: str = "in",
        hl: str = "en",
        min_price: Optional[float] = None,
        max_price: Optional[float] = None,
        is_default_dates: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "q": query,
            "check_in_date": check_in_date,
            "check_out_date": check_out_date,
            "adults": max(1, int(adults)),
            "currency": currency,
            "gl": gl,
            "hl": hl,
        }
        if min_price is not None:
            params["min_price"] = int(min_price)
        if max_price is not None:
            params["max_price"] = int(max_price)

        res = await cls._request("google_hotels", params)
        if not res.get("success"):
            return res
        data = res["data"]
        now_iso = data.get("_retrieved_at") or datetime.now(timezone.utc).isoformat()
        gh_url = cls.sanitize((data.get("search_metadata") or {}).get("google_hotels_url") or "https://www.google.com/travel/hotels")
        props = list(data.get("properties") or [])
        hotels: List[Dict[str, Any]] = []

        for p in props[:12]:
            name = str(p.get("name") or "").strip()
            if not name:
                continue
            rpn = p.get("rate_per_night") or {}
            tr = p.get("total_rate") or {}
            price_str = str(rpn.get("lowest") or rpn.get("before_taxes_fees") or "").strip()
            if not price_str and rpn.get("extracted_lowest") is not None:
                sym = "₹" if currency.upper() == "INR" else "$"
                price_str = f"{sym}{int(round(float(rpn['extracted_lowest']))):,}"
            total_str = str(tr.get("lowest") or "").strip()
            imgs = list(p.get("images") or [])
            img_url = ""
            if imgs and isinstance(imgs[0], dict):
                img_url = str(imgs[0].get("thumbnail") or imgs[0].get("original_image") or "").strip()
            amens = [str(a).strip() for a in (p.get("amenities") or []) if str(a).strip()]
            link = cls.sanitize(p.get("link") or gh_url)
            if not link.startswith("http"):
                link = gh_url

            breakfast_status = "Unverified"
            if any("free breakfast" in a.lower() for a in amens):
                breakfast_status = "Included"
            elif any("breakfast" in a.lower() for a in amens):
                breakfast_status = "Available (check room rate)"

            cancellation = "Free cancellation" if any("free cancellation" in a.lower() for a in amens) else ""
            taxes_status = "Before taxes & fees" if rpn.get("before_taxes_fees") and not rpn.get("lowest") else "Taxes per listing"

            clean_dest = re.sub(r"\s+", " ", re.sub(r"\b(?:hotels?|resorts?|stays?|hostels?|budget|luxury|boutique)\b", " ", query, flags=re.I)).strip(" ,")
            prop_loc = str(p.get("neighborhood") or p.get("address") or clean_dest or query).strip(" ,")
            hotels.append({
                "entity_type": "hotel",
                "name": name,
                "location": prop_loc,
                "price": price_str,
                "total_price": total_str,
                "currency": currency.upper(),
                "guest_rating": str(p.get("overall_rating") or "").strip(),
                "review_count": str(p.get("reviews") or "").strip(),
                "star_category": str(p.get("hotel_class") or "").strip(),
                "amenities": amens[:8],
                "breakfast_status": breakfast_status,
                "cancellation_policy": cancellation,
                "taxes_status": taxes_status,
                "image": img_url,
                "price_indicative": is_default_dates,
                "property_token": str(p.get("property_token") or "").strip(),
                "gps_coordinates": p.get("gps_coordinates"),
                "link": link,
                "source_url": link,
                "platform": "Google Hotels",
                "raw_text": f"{name} {query} {price_str} {p.get('hotel_class') or ''} {' '.join(amens[:8])}".strip(),
                "retrieved_at": now_iso,
                "cached": bool(res.get("cached")),
            })
        return {"success": True, "cached": bool(res.get("cached")), "items": hotels, "search_url": gh_url}
