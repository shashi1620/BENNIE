"""
Chat Agent - Local-first conversational agent for BENNIE 2.0.

Handles general conversation, Q&A, and planning discussion WITHOUT browser,
Playwright, Cortex planner, or TaskRunner execution. Uses local LLM (Ollama)
with token streaming and SQLite persistence for signed-up users.
"""

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

import aiosqlite
import httpx

from backend.database.db import get_db_connection
from backend.models.provider import (
    APIModelProvider,
    BaseModelProvider,
    LocalHeuristicProvider,
    OllamaProvider,
    acquire_ollama_slot,
    get_model_provider,
)

logger = logging.getLogger("bennie.agents.chat_agent")


@dataclass
class ChatMessage:
    """A single message in a chat conversation."""
    role: str  # "user", "assistant", "system"
    content: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatSession:
    """A chat conversation session."""
    session_id: str
    messages: List[ChatMessage] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)
    user_id: str = "local_user"
    is_guest: bool = False


class ChatAgent:
    """
    Local-first conversational agent.

    Supports:
    - General Q&A without browser or task execution
    - Streaming Ollama responses with last-10 message context window
    - Honest error reporting when Ollama is unavailable (no fake canned fallback)
    - SQLite persistence for signed-up users; session-only memory for guests
    """

    def __init__(
        self,
        model_provider: Optional[BaseModelProvider] = None,
        max_history: int = 10,
        system_prompt: Optional[str] = None,
    ):
        self.model_provider = model_provider or get_model_provider()
        self.max_history = max_history
        self.system_prompt = system_prompt or self._default_system_prompt()
        self._sessions: Dict[str, ChatSession] = {}

    def _default_system_prompt(self) -> str:
        return (
            "You are Bennie, a helpful local-first AI assistant.\n"
            "You are currently in Chat Mode — a normal conversational assistant.\n"
            "You do NOT have browser access, cannot open websites, and cannot execute web tasks in Chat Mode.\n"
            "If the user asks you to perform a web task (browsing, clicking, extracting from a URL, filling forms, etc.), "
            "reply conversationally and suggest switching to Work Mode using the Chat | Work switch. "
            "Never pretend you executed a web task.\n"
            "Keep answers clear, accurate, and concise."
        )

    def create_session(
        self,
        session_id: Optional[str] = None,
        user_id: str = "local_user",
        is_guest: bool = False,
    ) -> ChatSession:
        """Create a new chat session."""
        sid = session_id or f"chat_{uuid.uuid4().hex[:8]}"
        session = ChatSession(session_id=sid, user_id=user_id or "local_user", is_guest=is_guest)
        self._sessions[sid] = session
        return session

    def get_session(self, session_id: str) -> Optional[ChatSession]:
        """Get an existing session from memory."""
        return self._sessions.get(session_id)

    async def get_or_load_session(
        self,
        session_id: str,
        user_id: str = "local_user",
        is_guest: bool = False,
    ) -> Optional[ChatSession]:
        """Get session from memory or load from SQLite."""
        sess = self._sessions.get(session_id)
        if sess:
            if sess.user_id and user_id and sess.user_id != user_id and sess.user_id != "local_user":
                return None
            return sess
        try:
            async with get_db_connection() as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    "SELECT id, user_id, title, created_at, updated_at FROM chat_sessions WHERE id = ? AND user_id = ? LIMIT 1",
                    (session_id, user_id),
                ) as cur:
                    srow = await cur.fetchone()
                if not srow:
                    return None
                async with db.execute(
                    "SELECT role, content, metadata_json, timestamp FROM chat_messages WHERE session_id = ? ORDER BY timestamp ASC",
                    (session_id,),
                ) as mcur:
                    mrows = await mcur.fetchall()
            msgs: List[ChatMessage] = []
            for mr in mrows:
                meta = {}
                if mr["metadata_json"]:
                    try:
                        meta = json.loads(mr["metadata_json"])
                    except Exception:
                        meta = {}
                msgs.append(ChatMessage(role=mr["role"], content=mr["content"], timestamp=mr["timestamp"], metadata=meta))
            sess = ChatSession(
                session_id=srow["id"],
                messages=msgs[-self.max_history:],
                created_at=srow["created_at"],
                updated_at=srow["updated_at"],
                user_id=srow["user_id"],
                is_guest=is_guest,
            )
            self._sessions[session_id] = sess
            return sess
        except Exception:
            return None

    def delete_session(self, session_id: str) -> bool:
        """Delete a session from memory."""
        if session_id in self._sessions:
            del self._sessions[session_id]
            return True
        return False

    async def delete_session_persistent(self, session_id: str, user_id: str = "local_user", is_guest: bool = False) -> bool:
        """Delete session from memory and SQLite."""
        mem_deleted = self.delete_session(session_id)
        db_deleted = False
        try:
            async with get_db_connection() as db:
                cur = await db.execute(
                    "DELETE FROM chat_sessions WHERE id = ? AND user_id = ?",
                    (session_id, user_id),
                )
                await db.commit()
                db_deleted = (cur.rowcount or 0) > 0
        except Exception:
            pass
        return mem_deleted or db_deleted

    def list_sessions(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """List in-memory sessions (optionally filtered by user_id)."""
        return [
            {
                "session_id": s.session_id,
                "message_count": len(s.messages),
                "created_at": s.created_at,
                "updated_at": s.updated_at,
                "last_message": s.messages[-1].content[:100] if s.messages else "",
            }
            for s in self._sessions.values()
            if user_id is None or s.user_id == user_id
        ]

    async def list_sessions_persistent(self, user_id: str, is_guest: bool = False) -> List[Dict[str, Any]]:
        """List sessions from SQLite merged with memory."""
        by_id: Dict[str, Dict[str, Any]] = {
            s["session_id"]: s for s in self.list_sessions(user_id=user_id)
        }
        try:
            async with get_db_connection() as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    """
                    SELECT s.id, s.created_at, s.updated_at,
                           (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS msg_count,
                           (SELECT content FROM chat_messages m WHERE m.session_id = s.id ORDER BY m.timestamp DESC LIMIT 1) AS last_msg
                    FROM chat_sessions s
                    WHERE s.user_id = ?
                    ORDER BY s.updated_at DESC
                    LIMIT 50
                    """,
                    (user_id,),
                ) as cur:
                    rows = await cur.fetchall()
            for r in rows:
                sid = r["id"]
                if sid not in by_id:
                    by_id[sid] = {
                        "session_id": sid,
                        "message_count": r["msg_count"] or 0,
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "last_message": (r["last_msg"] or "")[:100],
                    }
        except Exception:
            pass
        return sorted(by_id.values(), key=lambda x: x.get("updated_at", ""), reverse=True)

    async def _persist_message(self, session: ChatSession, msg: ChatMessage) -> None:
        """Persist session and message to SQLite."""
        try:
            title = ""
            for m in session.messages:
                if m.role == "user":
                    title = m.content[:60]
                    break
            async with get_db_connection() as db:
                await db.execute(
                    """
                    INSERT INTO chat_sessions (id, user_id, title, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = COALESCE(NULLIF(excluded.title, ''), chat_sessions.title),
                        updated_at = excluded.updated_at
                    """,
                    (session.session_id, session.user_id, title, session.created_at, session.updated_at),
                )
                await db.execute(
                    """
                    INSERT INTO chat_messages (id, session_id, user_id, role, content, metadata_json, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"cmsg_{uuid.uuid4().hex[:10]}",
                        session.session_id,
                        session.user_id,
                        msg.role,
                        msg.content,
                        json.dumps(msg.metadata or {}),
                        msg.timestamp,
                    ),
                )
                await db.commit()
        except Exception as exc:
            logger.debug(f"SQLite chat persistence skipped: {exc}")

    def add_message(self, session_id: str, role: str, content: str, metadata: Optional[Dict] = None) -> ChatMessage:
        """Add a message to a session (trimmed to max_history ~10 messages)."""
        session = self._sessions.get(session_id)
        if not session:
            session = self.create_session(session_id)

        msg = ChatMessage(role=role, content=content, metadata=metadata or {})
        session.messages.append(msg)
        session.updated_at = datetime.now(timezone.utc).isoformat()

        if len(session.messages) > self.max_history:
            session.messages = session.messages[-self.max_history:]

        return msg

    def get_history(self, session_id: str, limit: Optional[int] = None) -> List[ChatMessage]:
        """Get conversation history for a session."""
        session = self._sessions.get(session_id)
        if not session:
            return []
        msgs = session.messages
        if limit:
            msgs = msgs[-limit:]
        return msgs

    def _build_context(self, session_id: str) -> List[Dict[str, str]]:
        """Build message context (last ~10 messages) for LLM."""
        session = self._sessions.get(session_id)
        if not session:
            return []

        messages = [{"role": "system", "content": self.system_prompt}]
        for msg in session.messages[-self.max_history:]:
            messages.append({"role": msg.role, "content": msg.content})
        return messages

    @staticmethod
    def _is_execution_request(user_message: str) -> bool:
        """Detect live web/browser/execution requests that belong in Work Mode rather than Chat Mode."""
        import re as _re
        msg = (user_message or "").strip()
        low = msg.lower()
        if not msg:
            return False
        # Conceptual / explanatory questions belong in Chat Mode
        if _re.match(r"^(?:how\s+(?:does|do|to)|what\s+(?:is|are)\s+(?!today'?s\s+weather|the\s+current\s+weather|the\s+latest)|why\s+(?:does|do|is)|explain\b|help\s+me\s+understand\b|give\s+me\s+.*ideas\b)", low):
            return False
        if _re.search(r"https?://|\b[a-z0-9-]+\.(?:com|org|net|io|dev|in|edu|gov)\b", low):
            return True
        if _re.search(
            r"\b(extract\s+\d+|open\s+(?:a\s+|the\s+)?website|visit\s+|download\s+(?:a\s+|the\s+)?(?:report|file|csv|pdf)|"
            r"(?:today'?s|current)\s+weather|weather\s+in\s+[a-z]+|search\s+for\s+(?:the\s+)?latest|latest\s+[a-z]+\s+version|"
            r"find\s+(?:a\s+|the\s+)?(?:github\s+repo|cheapest\s+flight|hotel|flight)|"
            r"book\s+(?:a\s+)?(?:flight|hotel|ticket)|add\s+to\s+cart|fill\s+(?:out\s+)?(?:the\s+)?form|"
            r"compare\s+(?:the\s+)?latest\s+prices)\b",
            low,
        ):
            return True
        from backend.schemas.task import build_intent_contract
        contract = build_intent_contract(msg)
        if contract.get("objective_type") in ("cart", "booking", "form_filling", "extraction", "travel_search", "weather"):
            return True
        return False

    async def respond(
        self,
        session_id: str,
        user_message: str,
        user_id: str = "local_user",
        is_guest: bool = False,
    ) -> str:
        """Generate a response to a user message and persist for signed-up users."""
        if session_id not in self._sessions:
            await self.get_or_load_session(session_id, user_id=user_id, is_guest=is_guest)
        session = self._sessions.get(session_id) or self.create_session(session_id, user_id=user_id, is_guest=is_guest)

        user_msg = self.add_message(session_id, "user", user_message)
        await self._persist_message(session, user_msg)

        if self._is_execution_request(user_message):
            response = (
                "This request requires live web execution or browser automation, which is disabled in **Chat Mode**. "
                "Please switch to **Work Mode** using the Chat | Work toggle and submit your request there so I can "
                "execute it and verify the results."
            )
            assistant_msg = self.add_message(session_id, "assistant", response, metadata={"mode_redirect": "work"})
            await self._persist_message(session, assistant_msg)
            return response

        context = self._build_context(session_id)

        if isinstance(self.model_provider, LocalHeuristicProvider):
            response = await self._respond_local_heuristic(context, user_message)
            meta = {"provider": "local_heuristic"}
        else:
            response, err = await self._respond_llm(context)
            meta = {"provider": "ollama", "error": err} if err else {"provider": "ollama"}

        assistant_msg = self.add_message(session_id, "assistant", response, metadata=meta)
        await self._persist_message(session, assistant_msg)
        return response

    def _format_provider_error(self, exc: Exception) -> str:
        detail = str(exc).strip()
        if isinstance(exc, httpx.TimeoutException):
            return f"{type(exc).__name__}: {detail}" if detail else f"{type(exc).__name__}: timed out waiting for Ollama response"
        return detail or type(exc).__name__

    def _build_http_timeout(self) -> httpx.Timeout:
        read_timeout = max(float(getattr(self.model_provider, "timeout_s", 45.0) or 45.0), 30.0)
        return httpx.Timeout(connect=5.0, read=read_timeout, write=15.0, pool=10.0)

    async def stream_tokens(
        self,
        session_id: str,
        user_message: str,
        user_id: str = "local_user",
        is_guest: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Stream chat tokens from local Ollama (/api/chat stream=true).
        Yields dicts: {'token': str} or {'error': str} or {'done': True, 'response': str, 'session_id': str, 'messages': list}.
        """
        if session_id not in self._sessions:
            await self.get_or_load_session(session_id, user_id=user_id, is_guest=is_guest)
        session = self._sessions.get(session_id) or self.create_session(session_id, user_id=user_id, is_guest=is_guest)

        user_msg = self.add_message(session_id, "user", user_message)
        await self._persist_message(session, user_msg)

        if self._is_execution_request(user_message):
            redirect_msg = (
                "This request requires live web execution or browser automation, which is disabled in **Chat Mode**. "
                "Please switch to **Work Mode** using the Chat | Work toggle and submit your request there so I can "
                "execute it and verify the results."
            )
            yield {"token": redirect_msg}
            assistant_msg = self.add_message(session_id, "assistant", redirect_msg, metadata={"mode_redirect": "work"})
            await self._persist_message(session, assistant_msg)
            yield {
                "done": True,
                "session_id": session_id,
                "response": redirect_msg,
                "messages": [{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
            }
            return

        context = self._build_context(session_id)

        if isinstance(self.model_provider, LocalHeuristicProvider):
            full_text = await self._respond_local_heuristic(context, user_message)
            yield {"token": full_text}
            assistant_msg = self.add_message(session_id, "assistant", full_text, metadata={"provider": "local_heuristic"})
            await self._persist_message(session, assistant_msg)
            yield {
                "done": True,
                "session_id": session_id,
                "response": full_text,
                "messages": [{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
            }
            return

        if not isinstance(self.model_provider, (APIModelProvider, OllamaProvider)):
            err_msg = "Local language model provider is not configured."
            yield {"error": err_msg, "token": err_msg}
            assistant_msg = self.add_message(session_id, "assistant", err_msg, metadata={"error": True})
            await self._persist_message(session, assistant_msg)
            yield {"done": True, "session_id": session_id, "response": err_msg, "error": True}
            return

        accumulated: List[str] = []
        try:
            if isinstance(self.model_provider, OllamaProvider):
                url = f"{self.model_provider.api_base}/api/chat"
                payload = {
                    "model": self.model_provider.model_name,
                    "messages": context,
                    "stream": True,
                    "keep_alive": "5m",
                    "options": {"temperature": 0.3, "num_predict": 700, "num_ctx": 2048},
                }
            else:
                url = f"{self.model_provider.api_base}/chat/completions"
                payload = {
                    "model": self.model_provider.model_name,
                    "messages": context,
                    "temperature": 0.3,
                    "max_tokens": 700,
                    "stream": True,
                }

            headers = {"Content-Type": "application/json"}
            if self.model_provider.api_key:
                headers["Authorization"] = f"Bearer {self.model_provider.api_key}"

            client_timeout = self._build_http_timeout()
            async with acquire_ollama_slot(priority=0):
                async with httpx.AsyncClient(timeout=client_timeout) as client:
                    async with client.stream("POST", url, headers=headers, json=payload) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if not line:
                                continue
                            raw = line.strip()
                            if raw.startswith("data: "):
                                raw = raw[6:].strip()
                            if raw == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw)
                            except Exception:
                                continue
                            tok = ""
                            if isinstance(self.model_provider, OllamaProvider):
                                tok = (chunk.get("message") or {}).get("content", "")
                            else:
                                choices = chunk.get("choices") or []
                                if choices:
                                    tok = (choices[0].get("delta") or {}).get("content", "")
                            if tok:
                                accumulated.append(tok)
                                yield {"token": tok}

            full_text = "".join(accumulated).strip()
            if not full_text:
                full_text = "Local model returned an empty response."
            assistant_msg = self.add_message(session_id, "assistant", full_text, metadata={"provider": "ollama"})
            await self._persist_message(session, assistant_msg)
            yield {
                "done": True,
                "session_id": session_id,
                "response": full_text,
                "messages": [{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
            }
        except Exception as exc:
            err_detail = self._format_provider_error(exc)
            err_msg = f"Local Ollama model is unavailable ({err_detail}). Please ensure Ollama is running and try again."
            logger.warning(f"Chat streaming error ({type(exc).__name__}): {err_detail}")
            assistant_msg = self.add_message(session_id, "assistant", err_msg, metadata={"error": True})
            await self._persist_message(session, assistant_msg)
            yield {"error": err_msg, "token": err_msg}
            yield {
                "done": True,
                "session_id": session_id,
                "response": err_msg,
                "error": True,
                "messages": [{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
            }

    async def _respond_local_heuristic(self, context: List[Dict[str, str]], user_message: str) -> str:
        """Explicit LocalHeuristicProvider response (used only when LocalHeuristicProvider is intentionally configured)."""
        msg_lower = user_message.lower()
        if any(w in msg_lower for w in ["hello", "hi ", "hey", "greetings"]):
            return "Hello! I'm Bennie, your web automation assistant. How can I help you today? You can ask me questions, get help planning tasks, or switch to Work Mode to execute web tasks."
        if any(w in msg_lower for w in ["help", "what can you do", "capabilities", "features"]):
            return (
                "I can help you with:\n"
                "• **Chat Mode** (this): General Q&A, planning assistance, clarification\n"
                "• **Work Mode**: Execute web research, extraction, and automation tasks\n"
                "• **Task Planning**: Break down complex goals into executable steps\n"
                "• **Domain Knowledge**: Answer questions about 150+ domains\n\n"
                "For web tasks, use Work Mode. For questions and planning, chat with me here!"
            )
        if any(w in msg_lower for w in ["work mode", "browser", "execute", "run task", "automate"]):
            return (
                "I'm currently in **Chat Mode**, which doesn't launch a browser or execute web tasks. "
                "Switch to **Work Mode** using the Chat | Work toggle when you'd like me to run a task."
            )
        if any(w in msg_lower for w in ["plan", "how to", "steps", "approach", "strategy"]):
            return (
                "I'd be happy to help plan that! Could you tell me more about:\n"
                "1. What's the specific goal or question?\n"
                "2. Any particular websites or sources you have in mind?\n"
                "3. What format would you like the output in?\n\n"
                "Once I understand better, I can outline a step-by-step approach."
            )
        if any(w in msg_lower for w in ["remember", "memory", "know about", "domain", "topic"]):
            return (
                "I have access to a knowledge base covering 150+ domains across 15 categories. "
                "In Work Mode, I can automatically expand my knowledge for specific topics. "
                "What domain or topic are you interested in?"
            )
        return (
            "I'm here to help with web automation and research tasks. "
            "You can ask me questions, get planning help, or switch to Work Mode for execution. "
            "What would you like to do?"
        )

    async def _respond_llm(self, context: List[Dict[str, str]]) -> tuple[str, Optional[str]]:
        """Generate response using Ollama/API LLM provider. Never fabricates a canned reply on failure."""
        try:
            if isinstance(self.model_provider, (APIModelProvider, OllamaProvider)):
                if isinstance(self.model_provider, OllamaProvider):
                    url = f"{self.model_provider.api_base}/api/chat"
                    payload = {
                        "model": self.model_provider.model_name,
                        "messages": context,
                        "stream": False,
                        "options": {"temperature": 0.3, "num_predict": 700},
                    }
                else:
                    url = f"{self.model_provider.api_base}/chat/completions"
                    payload = {
                        "model": self.model_provider.model_name,
                        "messages": context,
                        "temperature": 0.3,
                        "max_tokens": 700,
                    }

                headers = {"Content-Type": "application/json"}
                if self.model_provider.api_key:
                    headers["Authorization"] = f"Bearer {self.model_provider.api_key}"

                client_timeout = self._build_http_timeout()
                async with acquire_ollama_slot(priority=0):
                    async with httpx.AsyncClient(timeout=client_timeout) as client:
                        resp = await client.post(url, headers=headers, json=payload)
                        resp.raise_for_status()
                        data = resp.json()

                    if isinstance(self.model_provider, OllamaProvider):
                        return data["message"]["content"].strip(), None
                    return data["choices"][0]["message"]["content"].strip(), None

            return "Local language model provider is not configured.", "provider_unconfigured"

        except Exception as exc:
            err_detail = self._format_provider_error(exc)
            logger.warning(f"Ollama chat request failed ({type(exc).__name__}): {err_detail}")
            return (
                f"Local Ollama model is unavailable ({err_detail}). Please ensure Ollama is running and try again.",
                err_detail,
            )

    async def stream_respond(self, session_id: str, user_message: str):
        """Stream response tokens (backwards-compatible generator)."""
        async for chunk in self.stream_tokens(session_id, user_message):
            if "token" in chunk:
                yield chunk["token"]


_chat_agent: Optional[ChatAgent] = None


def get_chat_agent() -> ChatAgent:
    """Get or create the global chat agent instance."""
    global _chat_agent
    if _chat_agent is None:
        _chat_agent = ChatAgent()
    return _chat_agent
