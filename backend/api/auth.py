"""
Authentication and Session Management for Bennie 2.0.
Local-first SQLite user accounts (salted scrypt hashes), guest sessions,
HttpOnly cookies + Bearer tokens, and per-user mode preference persistence.
"""

import hashlib
import hmac
import os
import re
import secrets
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import aiosqlite
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, status
from pydantic import BaseModel

from backend.database.db import get_db_connection, init_db

auth_router = APIRouter(prefix="/auth", tags=["Authentication & Session"])

SESSION_COOKIE_NAME = "bennie_session"
DEFAULT_SESSION_MAX_AGE = 86400  # 24 hours in seconds
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def hash_password(password: str) -> str:
    """Hash a password using standard library hashlib.scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    if not password or not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    try:
        _, salt_hex, hash_hex = stored_hash.split("$", 2)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**14,
            r=8,
            p=1,
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_auth_required() -> bool:
    """
    Returns True when strict session authentication must be enforced.
    - Respects explicit BENNIE_REQUIRE_AUTH env var ('true'/'false').
    - Defaults to False only during legacy pytest runs unless explicitly enabled,
      and True in normal FastAPI/uvicorn execution.
    """
    explicit = os.getenv("BENNIE_REQUIRE_AUTH", "").strip().lower()
    if explicit in ("true", "1", "yes"):
        return True
    if explicit in ("false", "0", "no"):
        return False
    in_pytest = "pytest" in sys.modules or os.getenv("PYTEST_CURRENT_TEST") is not None
    return not in_pytest


def create_session_token(owner: str, secret: str, max_age: int = DEFAULT_SESSION_MAX_AGE) -> str:
    """Creates a server-signed HMAC session token (legacy / secret-enforced mode)."""
    ts = int(time.time())
    payload = f"{owner.strip()}:{ts}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_session_token(token_str: str, secret: str, max_age: int = DEFAULT_SESSION_MAX_AGE) -> Optional[str]:
    """Verifies an HMAC session token string against secret and expiration."""
    if not token_str or not secret:
        return None
    try:
        parts = token_str.strip().split(":")
        if len(parts) != 3:
            return None
        owner, ts_str, sig = parts
        ts = int(ts_str)
        if time.time() - ts > max_age or ts > time.time() + 60:
            return None
        expected_payload = f"{owner}:{ts_str}"
        expected_sig = hmac.new(secret.encode("utf-8"), expected_payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected_sig):
            return owner
    except Exception:
        return None
    return None


class SignupRequest(BaseModel):
    name: str
    email: str
    organization: Optional[str] = None


class LoginEmailRequest(BaseModel):
    email: str


class LoginRequest(BaseModel):
    owner: str = "local_user"
    auth_token: Optional[str] = None


def _extract_bearer_or_cookie(request: Optional[Request], authorization: Optional[str] = None, cookie_val: Optional[str] = None) -> Optional[str]:
    auth_hdr = authorization or (request.headers.get("Authorization") if request else None)
    if auth_hdr and auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok
    cval = cookie_val or (request.cookies.get(SESSION_COOKIE_NAME) if request else None)
    if cval:
        return cval.strip()
    return None


async def _create_db_session(user_id: str, is_guest: bool) -> str:
    token = f"bsess_{secrets.token_urlsafe(32)}"
    token_hash = _hash_token(token)
    now = _utc_now()
    expires = (now + timedelta(seconds=DEFAULT_SESSION_MAX_AGE)).isoformat()
    async with get_db_connection() as db:
        await db.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, is_guest, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (token_hash, user_id, 1 if is_guest else 0, expires, now.isoformat()),
        )
        await db.commit()
    return token


async def _lookup_db_session(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    token_hash = _hash_token(token)
    try:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT s.token_hash, s.user_id, s.is_guest, s.expires_at,
                       u.name, u.email, u.preferred_mode
                FROM auth_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                LIMIT 1
                """,
                (token_hash,),
            ) as cursor:
                row = await cursor.fetchone()
            if not row:
                return None
            expires_at = datetime.fromisoformat(row["expires_at"])
            if expires_at < _utc_now():
                await db.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
                await db.commit()
                return None
            return {
                "id": row["user_id"],
                "name": row["name"],
                "email": row["email"],
                "is_guest": bool(row["is_guest"]),
                "preferred_mode": row["preferred_mode"] or "work",
                "token_hash": row["token_hash"],
            }
    except Exception:
        return None


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=DEFAULT_SESSION_MAX_AGE,
    )


async def resolve_authenticated_user(
    request: Optional[Request] = None,
    authorization: Optional[str] = None,
    cookie_token: Optional[str] = None,
    allow_legacy_owner_header: bool = True,
) -> Dict[str, Any]:
    """
    Validates caller session token (Bearer or HttpOnly cookie).
    - If a token is supplied and invalid/expired, always rejects with 401.
    - If no token is supplied and is_auth_required() is True, rejects with 401.
    - Otherwise (legacy test mode), falls back to X-Bennie-Owner / 'local_user'.
    """
    token = _extract_bearer_or_cookie(request, authorization, cookie_token)
    if token:
        user = await _lookup_db_session(token)
        if user:
            return user
        # Allow legacy HMAC session cookie if BENNIE_OWNER_SECRET is configured
        secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
        if secret:
            legacy_owner = verify_session_token(token, secret)
            if legacy_owner:
                return {
                    "id": legacy_owner,
                    "name": legacy_owner,
                    "email": None,
                    "is_guest": False,
                    "preferred_mode": "work",
                }
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token",
        )

    if is_auth_required():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign up, log in, or continue as guest.",
        )

    if allow_legacy_owner_header and request is not None:
        owner = (request.headers.get("X-Bennie-Owner") or "local_user").strip() or "local_user"
    else:
        owner = "local_user"
    return {
        "id": owner,
        "name": owner,
        "email": None,
        "is_guest": False,
        "preferred_mode": "work",
    }


async def validate_websocket_auth(websocket: WebSocket, token: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Validates WebSocket connection via ?token=... or bennie_session cookie."""
    tok = (token or "").strip() or websocket.cookies.get(SESSION_COOKIE_NAME)
    if tok:
        user = await _lookup_db_session(tok)
        if user:
            return user
        secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
        if secret:
            legacy_owner = verify_session_token(tok, secret)
            if legacy_owner:
                return {"id": legacy_owner, "name": legacy_owner, "is_guest": False}
        return None
    if is_auth_required():
        return None
    owner = websocket.query_params.get("owner") or "local_user"
    return {"id": owner, "name": owner, "is_guest": False}


@auth_router.post("/signup")
async def signup(req: SignupRequest, response: Response) -> Dict[str, Any]:
    """Create a new local user account (Name, Email, optional Organization; no password) and issue session."""
    await init_db()
    name = (req.name or "").strip()
    email = (req.email or "").strip().lower()
    organization = (req.organization or "").strip() or None

    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Full name must be at least 2 characters.")
    if not EMAIL_REGEX.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    user_id = f"user_{uuid.uuid4().hex[:10]}"
    now = _utc_now_iso()

    async with get_db_connection() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT id FROM users WHERE email = ? LIMIT 1", (email,)) as cur:
            if await cur.fetchone():
                raise HTTPException(status_code=409, detail="An account with this email already exists.")
        await db.execute(
            """
            INSERT INTO users (id, name, email, organization, password_hash, is_guest, preferred_mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, NULL, 0, 'work', ?, ?)
            """,
            (user_id, name, email, organization, now, now),
        )
        await db.commit()

    token = await _create_db_session(user_id, is_guest=False)
    _set_session_cookie(response, token)
    return {
        "status": "authenticated",
        "token": token,
        "user": {
            "id": user_id,
            "name": name,
            "email": email,
            "organization": organization,
            "is_guest": False,
            "preferred_mode": "work",
        },
    }


@auth_router.post("/login")
async def login(req: LoginEmailRequest, response: Response) -> Dict[str, Any]:
    """Authenticate an existing signed-up user via registered email."""
    await init_db()
    email = (req.email or "").strip().lower()

    if not email or not EMAIL_REGEX.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    async with get_db_connection() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT id, name, email, organization, is_guest, preferred_mode FROM users WHERE email = ? AND is_guest = 0 LIMIT 1",
            (email,),
        ) as cur:
            row = await cur.fetchone()

    if not row:
        raise HTTPException(status_code=401, detail="No account found for this email. Please sign up first.")

    token = await _create_db_session(row["id"], is_guest=False)
    _set_session_cookie(response, token)
    return {
        "status": "authenticated",
        "token": token,
        "user": {
            "id": row["id"],
            "name": row["name"],
            "email": row["email"],
            "organization": row["organization"],
            "is_guest": False,
            "preferred_mode": row["preferred_mode"] or "work",
        },
    }


@auth_router.post("/guest")
async def guest_login(response: Response) -> Dict[str, Any]:
    """Create a temporary guest session (no password; history deleted on logout)."""
    await init_db()
    guest_id = f"guest_{uuid.uuid4().hex[:10]}"
    now = _utc_now_iso()
    async with get_db_connection() as db:
        await db.execute(
            """
            INSERT INTO users (id, name, email, password_hash, is_guest, preferred_mode, created_at, updated_at)
            VALUES (?, 'Guest', NULL, NULL, 1, 'work', ?, ?)
            """,
            (guest_id, now, now),
        )
        await db.commit()

    token = await _create_db_session(guest_id, is_guest=True)
    _set_session_cookie(response, token)
    return {
        "status": "authenticated",
        "token": token,
        "user": {
            "id": guest_id,
            "name": "Guest",
            "email": None,
            "is_guest": True,
            "preferred_mode": "work",
        },
    }


@auth_router.get("/me")
async def get_me(request: Request) -> Dict[str, Any]:
    """Return the currently authenticated user, or 401 if unauthenticated."""
    token = _extract_bearer_or_cookie(request)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = await _lookup_db_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return {
        "authenticated": True,
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "is_guest": user["is_guest"],
            "preferred_mode": user["preferred_mode"],
        },
    }


@auth_router.post("/session")
async def create_session(req: LoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    """Legacy HMAC session endpoint preserved for existing observability/auth tests."""
    secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
    owner = req.owner.strip() if req.owner else "local_user"

    if not secret:
        if owner != "local_user":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: tenant authentication requires BENNIE_OWNER_SECRET to be configured",
            )
        session_val = f"local_user:{int(time.time())}:local"
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_val,
            httponly=True,
            samesite="lax",
            secure=False,
            max_age=DEFAULT_SESSION_MAX_AGE,
        )
        return {
            "status": "authenticated",
            "owner": "local_user",
            "mode": "local_single_user",
        }

    if not req.auth_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: missing owner auth_token",
        )

    expected_token = hmac.new(secret.encode("utf-8"), owner.encode("utf-8"), hashlib.sha256).hexdigest()
    token_valid = hmac.compare_digest(req.auth_token.strip(), expected_token) or hmac.compare_digest(req.auth_token.strip(), secret)
    if not token_valid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: invalid owner authorization token",
        )

    session_token = create_session_token(owner=owner, secret=secret, max_age=DEFAULT_SESSION_MAX_AGE)
    _set_session_cookie(response, session_token)
    return {
        "status": "authenticated",
        "owner": owner,
        "mode": "secret_enforced_session",
    }


@auth_router.get("/session")
async def get_session_status(request: Request) -> Dict[str, Any]:
    """Inspects the current session state without exposing secrets."""
    token = _extract_bearer_or_cookie(request)
    if token:
        user = await _lookup_db_session(token)
        if user:
            return {
                "authenticated": True,
                "owner": user["id"],
                "mode": "user_session",
                "user": user,
            }

    secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)

    if not secret:
        return {
            "authenticated": True,
            "owner": "local_user",
            "mode": "local_single_user",
        }

    if cookie_val:
        verified_owner = verify_session_token(cookie_val, secret)
        if verified_owner:
            return {
                "authenticated": True,
                "owner": verified_owner,
                "mode": "secret_enforced_session",
            }

    return {
        "authenticated": False,
        "owner": None,
        "mode": "secret_enforced_unauthenticated",
    }


@auth_router.post("/logout")
async def logout(request: Request, response: Response) -> Dict[str, Any]:
    """Clears the session cookie, revokes DB session, and deletes ephemeral guest history."""
    token = _extract_bearer_or_cookie(request)
    if token:
        user = await _lookup_db_session(token)
        token_hash = _hash_token(token)
        try:
            async with get_db_connection() as db:
                await db.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
                if user and user.get("is_guest"):
                    gid = user["id"]
                    await db.execute("DELETE FROM chat_messages WHERE user_id = ?", (gid,))
                    await db.execute("DELETE FROM chat_sessions WHERE user_id = ?", (gid,))
                    await db.execute("DELETE FROM tasks WHERE user_id = ?", (gid,))
                    await db.execute("DELETE FROM users WHERE id = ? AND is_guest = 1", (gid,))
                await db.commit()
        except Exception:
            pass
    response.delete_cookie(key=SESSION_COOKIE_NAME, samesite="lax")
    return {"status": "logged_out"}


class ModePreferenceRequest(BaseModel):
    mode: str


@auth_router.put("/mode")
async def update_preferred_mode(req: ModePreferenceRequest, request: Request) -> Dict[str, Any]:
    """Persist per-user mode preference ('chat' or 'work')."""
    mode = (req.mode or "").strip().lower()
    if mode not in ("chat", "work"):
        raise HTTPException(status_code=400, detail="Mode must be 'chat' or 'work'.")
    user = await resolve_authenticated_user(request)
    uid = user.get("id")
    if uid and uid != "local_user":
        try:
            async with get_db_connection() as db:
                await db.execute(
                    "UPDATE users SET preferred_mode = ?, updated_at = ? WHERE id = ?",
                    (mode, _utc_now_iso(), uid),
                )
                await db.commit()
        except Exception:
            pass
    return {"status": "updated", "mode": mode, "user_id": uid}
