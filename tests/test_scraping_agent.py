"""Unit tests for Scraping Agent."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime

from agents.scraping_agent import (
    ScrapingAgent,
    ScrapingTarget,
    UserAgentRotator,
    RateLimiter,
)
from core.message_bus import MessageBus
from core.knowledge_graph import KnowledgeGraph


@pytest.fixture
async def mock_message_bus():
    """Create mock message bus."""
    bus = AsyncMock(spec=MessageBus)
    bus.connect = AsyncMock()
    bus.disconnect = AsyncMock()
    bus.publish = AsyncMock()
    bus.health_check = AsyncMock(return_value=True)
    return bus


@pytest.fixture
async def mock_knowledge_graph():
    """Create mock knowledge graph."""
    kg = AsyncMock(spec=KnowledgeGraph)
    kg.connect = AsyncMock()
    kg.disconnect = AsyncMock()
    kg.create_listing = AsyncMock()
    return kg


class TestUserAgentRotator:
    """Test user agent rotation."""
    
    def test_get_random_user_agent(self):
        """Test random user agent selection."""
        ua1 = UserAgentRotator.get_random()
        ua2 = UserAgentRotator.get_random()
        
        assert isinstance(ua1, str)
        assert len(ua1) > 0
        assert "Mozilla" in ua1


class TestRateLimiter:
    """Test rate limiting functionality."""
    
    @pytest.mark.asyncio
    async def test_rate_limiter_enforces_delay(self):
        """Test that rate limiter enforces minimum delay."""
        limiter = RateLimiter(max_requests_per_sec=2.0)
        
        import time
        start = time.time()
        
        await limiter.wait("example.com")
        await limiter.wait("example.com")
        
        elapsed = time.time() - start
        
        # Should take at least 0.5 seconds (1/2 req/sec)
        assert elapsed >= 0.4  # Allow some tolerance


@pytest.mark.asyncio
class TestScrapingAgent:
    """Test scraping agent."""
    
    async def test_agent_initialization(self, mock_message_bus, mock_knowledge_graph):
        """Test agent initialization."""
        agent = ScrapingAgent(
            message_bus=mock_message_bus,
            knowledge_graph=mock_knowledge_graph,
        )
        
        assert agent.message_bus == mock_message_bus
        assert agent.knowledge_graph == mock_knowledge_graph
        assert len(agent._targets) == 0
    
    async def test_add_target(self, mock_message_bus, mock_knowledge_graph):
        """Test adding scraping targets."""
        agent = ScrapingAgent(
            message_bus=mock_message_bus,
            knowledge_graph=mock_knowledge_graph,
        )
        
        target = ScrapingTarget(
            sku="TEST123",
            platform="amazon",
            url="https://www.amazon.com/dp/TEST123",
            selectors={"price": "#price"},
        )
        
        agent.add_target(target)
        
        assert len(agent._targets) == 1
        assert agent._targets[0].sku == "TEST123"
    
    async def test_parse_price(self):
        """Test price parsing."""
        from agents.scraping_agent import ScrapingAgent
        
        assert ScrapingAgent._parse_price("$299.99") == 299.99
        assert ScrapingAgent._parse_price("299,99 €") == 299.99
        assert ScrapingAgent._parse_price("Price: $1,234.56") == 1234.56
    
    async def test_health_check(self, mock_message_bus, mock_knowledge_graph):
        """Test health check."""
        agent = ScrapingAgent(
            message_bus=mock_message_bus,
            knowledge_graph=mock_knowledge_graph,
        )
        
        # Without browser, should return False
        healthy = await agent.health_check()
        assert healthy is False
