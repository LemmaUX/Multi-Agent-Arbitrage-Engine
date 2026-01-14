"""Unit tests for core message bus."""

import pytest
from datetime import datetime

from core.message_bus import (
    MessageBus,
    Message,
    Channel,
    PriceMessage,
    ArbitrageMessage,
)


class TestMessage:
    """Test message serialization."""
    
    def test_message_to_json(self):
        """Test message JSON serialization."""
        msg = Message(
            channel="test.channel",
            timestamp=datetime.utcnow().isoformat(),
            correlation_id="test-123",
            payload={"key": "value"},
        )
        
        json_str = msg.to_json()
        assert isinstance(json_str, str)
        assert "test.channel" in json_str
    
    def test_message_from_json(self):
        """Test message JSON deserialization."""
        original = Message(
            channel="test.channel",
            timestamp="2026-01-12T10:00:00",
            correlation_id="test-123",
            payload={"key": "value"},
        )
        
        json_str = original.to_json()
        restored = Message.from_json(json_str)
        
        assert restored.channel == original.channel
        assert restored.correlation_id == original.correlation_id
        assert restored.payload == original.payload


class TestPriceMessage:
    """Test price message."""
    
    def test_price_message_properties(self):
        """Test price message property accessors."""
        msg = PriceMessage(
            channel=Channel.PRICE_RAW.value,
            timestamp=datetime.utcnow().isoformat(),
            correlation_id="price-123",
            payload={
                "sku": "TEST123",
                "platform": "amazon",
                "price": 99.99,
                "currency": "USD",
            },
        )
        
        assert msg.sku == "TEST123"
        assert msg.platform == "amazon"
        assert msg.price == 99.99
        assert msg.currency == "USD"


class TestArbitrageMessage:
    """Test arbitrage message."""
    
    def test_arbitrage_message_properties(self):
        """Test arbitrage message property accessors."""
        msg = ArbitrageMessage(
            channel=Channel.ARBITRAGE_SIGNAL.value,
            timestamp=datetime.utcnow().isoformat(),
            correlation_id="arb-123",
            payload={
                "sku": "TEST123",
                "buy_platform": "ebay",
                "sell_platform": "amazon",
                "expected_profit": 25.50,
                "confidence": 0.95,
            },
        )
        
        assert msg.sku == "TEST123"
        assert msg.buy_platform == "ebay"
        assert msg.sell_platform == "amazon"
        assert msg.expected_profit == 25.50
        assert msg.confidence == 0.95


@pytest.mark.asyncio
class TestMessageBus:
    """Test message bus integration."""
    
    async def test_message_bus_initialization(self):
        """Test message bus creation."""
        bus = MessageBus(redis_url="redis://localhost:6379")
        assert bus.redis_url == "redis://localhost:6379"
    
    async def test_channel_enum(self):
        """Test channel enumeration."""
        assert Channel.PRICE_RAW.value == "price.raw"
        assert Channel.ARBITRAGE_SIGNAL.value == "arbitrage.signal"
        assert Channel.EXECUTION_ORDER.value == "execution.order"
        assert Channel.RISK_UPDATE.value == "risk.update"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
