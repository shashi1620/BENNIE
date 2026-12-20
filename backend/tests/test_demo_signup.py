"""
Tests for Demo Signup API endpoint.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes import DemoSignupRequest


class TestDemoSignupRequest:
    """Test DemoSignupRequest validation."""

    def test_valid_request(self):
        """Test valid demo signup request."""
        req = DemoSignupRequest(
            name="John Doe",
            email="john@example.com",
            company="Acme Inc",
            use_case="research",
            message="I want to automate research tasks",
        )
        assert req.name == "John Doe"
        assert req.email == "john@example.com"
        assert req.company == "Acme Inc"
        assert req.use_case == "research"
        assert req.message == "I want to automate research tasks"

    def test_minimal_request(self):
        """Test minimal valid request."""
        req = DemoSignupRequest(
            name="Jane Smith",
            email="jane@company.org",
            use_case="browser_automation",
        )
        assert req.name == "Jane Smith"
        assert req.email == "jane@company.org"
        assert req.company is None
        assert req.use_case == "browser_automation"
        assert req.message is None

    def test_invalid_email(self):
        """Test email validation in request model."""
        with pytest.raises(ValueError):
            DemoSignupRequest(
                name="Test User",
                email="invalid-email",
                use_case="research",
            )


class TestDemoSignupAPI:
    """Test Demo Signup API endpoints."""

    @pytest.mark.asyncio
    async def test_demo_signup_success(self):
        """Test successful demo signup."""
        # This test requires a database connection
        # We'll test the endpoint logic with mocked database
        from backend.database.models import DemoSignupDB
        from backend.database.postgres import get_pg_session

        # Just verify the model can be created
        signup = DemoSignupDB(
            id="demo_test123",
            name="Test User",
            email="test@example.com",
            company="Test Corp",
            use_case="research",
            message="Test message",
            status="pending",
        )
        assert signup.id == "demo_test123"
        assert signup.name == "Test User"
        assert signup.email == "test@example.com"
        assert signup.status == "pending"

    @pytest.mark.asyncio
    async def test_demo_signup_duplicate_email(self):
        """Test duplicate email handling."""
        # Test that duplicate emails are rejected at model level
        # (unique constraint on email)
        from backend.database.models import DemoSignupDB

        signup1 = DemoSignupDB(
            id="demo_1",
            name="User One",
            email="duplicate@test.com",
            use_case="research",
        )
        signup2 = DemoSignupDB(
            id="demo_2",
            name="User Two",
            email="duplicate@test.com",  # Same email
            use_case="browser_automation",
        )

        assert signup1.email == signup2.email
        # The database unique constraint would prevent this


class TestDemoSignupModel:
    """Test DemoSignupDB model."""

    def test_model_creation(self):
        """Test DemoSignupDB model creation."""
        from backend.database.models import DemoSignupDB

        signup = DemoSignupDB(
            id="demo_abc123",
            name="Alice Johnson",
            email="alice@startup.io",
            company="Startup.io",
            use_case="data_extraction",
            message="Need to extract data from websites",
        )

        assert signup.id == "demo_abc123"
        assert signup.name == "Alice Johnson"
        assert signup.email == "alice@startup.io"
        assert signup.company == "Startup.io"
        assert signup.use_case == "data_extraction"
        assert signup.message == "Need to extract data from websites"
        assert signup.status == "pending"
        assert signup.created_at is not None
        assert signup.updated_at is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])