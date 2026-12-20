"""
Tests for Chat Mode (Task 10).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.agents.chat_agent import ChatAgent, ChatMessage, ChatSession, get_chat_agent
from backend.models.provider import LocalHeuristicProvider


class TestChatMessage:
    """Test ChatMessage dataclass."""

    def test_chat_message_creation(self):
        """Test ChatMessage creation with defaults."""
        msg = ChatMessage(role="user", content="Hello")
        assert msg.role == "user"
        assert msg.content == "Hello"
        assert msg.timestamp is not None
        assert msg.metadata == {}

    def test_chat_message_with_metadata(self):
        """Test ChatMessage with custom metadata."""
        msg = ChatMessage(role="assistant", content="Hi there", metadata={"tokens": 10})
        assert msg.metadata == {"tokens": 10}


class TestChatSession:
    """Test ChatSession dataclass."""

    def test_chat_session_creation(self):
        """Test ChatSession creation with defaults."""
        session = ChatSession(session_id="test_123")
        assert session.session_id == "test_123"
        assert session.messages == []
        assert session.created_at is not None
        assert session.updated_at is not None
        assert session.metadata == {}


class TestChatAgent:
    """Test ChatAgent functionality."""

    def setup_method(self):
        """Set up test agent with local heuristic provider."""
        self.agent = ChatAgent(model_provider=LocalHeuristicProvider(), max_history=5)

    def test_create_session(self):
        """Test creating a new chat session."""
        session = self.agent.create_session("test_session")
        assert session.session_id == "test_session"
        assert session in self.agent._sessions.values()

    def test_create_session_auto_id(self):
        """Test creating session with auto-generated ID."""
        session = self.agent.create_session()
        assert session.session_id.startswith("chat_")
        assert len(session.session_id) > 5

    def test_get_session(self):
        """Test getting an existing session."""
        created = self.agent.create_session("test_get")
        retrieved = self.agent.get_session("test_get")
        assert retrieved is created

    def test_get_nonexistent_session(self):
        """Test getting non-existent session returns None."""
        assert self.agent.get_session("nonexistent") is None

    def test_delete_session(self):
        """Test deleting a session."""
        self.agent.create_session("to_delete")
        assert self.agent.delete_session("to_delete") is True
        assert self.agent.get_session("to_delete") is None

    def test_delete_nonexistent_session(self):
        """Test deleting non-existent session returns False."""
        assert self.agent.delete_session("nonexistent") is False

    def test_list_sessions(self):
        """Test listing sessions."""
        self.agent.create_session("session_1")
        self.agent.create_session("session_2")
        sessions = self.agent.list_sessions()
        assert len(sessions) == 2
        ids = [s["session_id"] for s in sessions]
        assert "session_1" in ids
        assert "session_2" in ids

    def test_add_message(self):
        """Test adding messages to a session."""
        self.agent.create_session("msg_test")
        msg = self.agent.add_message("msg_test", "user", "Hello", metadata={"source": "test"})
        assert msg.role == "user"
        assert msg.content == "Hello"
        assert msg.metadata == {"source": "test"}

        session = self.agent.get_session("msg_test")
        assert len(session.messages) == 1
        assert session.messages[0].content == "Hello"

    def test_add_message_creates_session(self):
        """Test add_message creates session if not exists."""
        msg = self.agent.add_message("new_session", "user", "First message")
        session = self.agent.get_session("new_session")
        assert session is not None
        assert len(session.messages) == 1

    def test_get_history(self):
        """Test getting conversation history."""
        self.agent.create_session("hist_test")
        self.agent.add_message("hist_test", "user", "Message 1")
        self.agent.add_message("hist_test", "assistant", "Response 1")
        self.agent.add_message("hist_test", "user", "Message 2")

        history = self.agent.get_history("hist_test")
        assert len(history) == 3
        assert history[0].content == "Message 1"
        assert history[2].content == "Message 2"

    def test_get_history_with_limit(self):
        """Test getting history with limit."""
        self.agent.create_session("hist_limit")
        for i in range(5):
            self.agent.add_message("hist_limit", "user", f"Message {i}")

        history = self.agent.get_history("hist_limit", limit=2)
        assert len(history) == 2
        assert history[0].content == "Message 3"
        assert history[1].content == "Message 4"

    def test_max_history_trimming(self):
        """Test that history is trimmed to max_history."""
        agent = ChatAgent(model_provider=LocalHeuristicProvider(), max_history=3)
        agent.create_session("trim_test")
        for i in range(5):
            agent.add_message("trim_test", "user", f"Message {i}")

        session = agent.get_session("trim_test")
        assert len(session.messages) == 3
        assert session.messages[0].content == "Message 2"
        assert session.messages[2].content == "Message 4"

    @pytest.mark.asyncio
    async def test_respond_greeting(self):
        """Test response to greeting."""
        self.agent.create_session("greet_test")
        response = await self.agent.respond("greet_test", "Hello!")
        assert "Hello" in response or "help" in response.lower()
        session = self.agent.get_session("greet_test")
        assert len(session.messages) == 2  # user + assistant

    @pytest.mark.asyncio
    async def test_respond_help(self):
        """Test response to help request."""
        self.agent.create_session("help_test")
        response = await self.agent.respond("help_test", "What can you do?")
        assert "help" in response.lower() or "can" in response.lower()
        assert "Work Mode" in response or "work mode" in response.lower()

    @pytest.mark.asyncio
    async def test_respond_work_mode(self):
        """Test response about work mode."""
        self.agent.create_session("wm_test")
        response = await self.agent.respond("wm_test", "How do I use Work Mode?")
        assert "Work Mode" in response or "work mode" in response.lower()

    @pytest.mark.asyncio
    async def test_respond_planning(self):
        """Test response to planning request."""
        self.agent.create_session("plan_test")
        response = await self.agent.respond("plan_test", "Help me plan a research task")
        assert "plan" in response.lower() or "goal" in response.lower()

    @pytest.mark.asyncio
    async def test_respond_memory(self):
        """Test response to memory question."""
        self.agent.create_session("mem_test")
        response = await self.agent.respond("mem_test", "What do you know about biology?")
        assert "domain" in response.lower() or "knowledge" in response.lower()

    @pytest.mark.asyncio
    async def test_respond_default(self):
        """Test default fallback response."""
        self.agent.create_session("default_test")
        response = await self.agent.respond("default_test", "Random query xyz123")
        assert "help" in response.lower() or "automation" in response.lower()

    @pytest.mark.asyncio
    async def test_conversation_context(self):
        """Test that conversation context is maintained."""
        self.agent.create_session("ctx_test")
        await self.agent.respond("ctx_test", "My name is Alice")
        response = await self.agent.respond("ctx_test", "What's my name?")
        # Local heuristic doesn't track context, but messages are stored
        session = self.agent.get_session("ctx_test")
        assert len(session.messages) == 4  # 2 user + 2 assistant


class TestChatAgentAPI:
    """Test Chat Mode API endpoints."""

    @pytest.mark.asyncio
    async def test_create_chat_session_endpoint(self):
        """Test POST /chat/sessions endpoint logic."""
        from backend.agents.chat_agent import get_chat_agent
        agent = get_chat_agent()
        session = agent.create_session()
        assert session.session_id is not None
        assert session.session_id.startswith("chat_")

    @pytest.mark.asyncio
    async def test_chat_message_endpoint_logic(self):
        """Test chat message processing logic."""
        from backend.agents.chat_agent import get_chat_agent
        agent = get_chat_agent()

        # Create session
        session = agent.create_session("api_test")
        session_id = session.session_id

        # Send message
        response = await agent.respond(session_id, "Hello")
        assert response is not None
        assert len(response) > 0

        # Verify session updated
        session = agent.get_session(session_id)
        assert len(session.messages) == 2


class TestGetChatAgent:
    """Test global chat agent singleton."""

    def test_get_chat_agent_singleton(self):
        """Test get_chat_agent returns singleton."""
        agent1 = get_chat_agent()
        agent2 = get_chat_agent()
        assert agent1 is agent2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])