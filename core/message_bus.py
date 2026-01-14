"""
Redis Pub/Sub Message Bus for Agent Communication.

Implements async publish/subscribe pattern with type-safe message schemas,
retry logic, and structured logging.
"""

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, Optional, TypeVar

import redis.asyncio as aioredis
import structlog
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = structlog.get_logger(__name__)

T = TypeVar("T")


class Channel(str, Enum):
    """Redis Pub/Sub channel names."""
    
    PRICE_RAW = "price.raw"
    ARBITRAGE_SIGNAL = "arbitrage.signal"
    EXECUTION_ORDER = "execution.order"
    RISK_UPDATE = "risk.update"
    HEALTH_CHECK = "health.check"


@dataclass
class Message:
    """Base message structure for all agent communications."""
    
    channel: str
    timestamp: str
    correlation_id: str
    payload: Dict[str, Any]
    
    def to_json(self) -> str:
        """Serialize message to JSON."""
        return json.dumps(asdict(self))
    
    @classmethod
    def from_json(cls, data: str) -> "Message":
        """Deserialize message from JSON."""
        return cls(**json.loads(data))


@dataclass
class PriceMessage(Message):
    """Price data from scraping agent."""
    
    @property
    def sku(self) -> str:
        return self.payload["sku"]
    
    @property
    def platform(self) -> str:
        return self.payload["platform"]
    
    @property
    def price(self) -> float:
        return self.payload["price"]
    
    @property
    def currency(self) -> str:
        return self.payload.get("currency", "USD")


@dataclass
class ArbitrageMessage(Message):
    """Arbitrage opportunity signal from pricing agent."""
    
    @property
    def sku(self) -> str:
        return self.payload["sku"]
    
    @property
    def buy_platform(self) -> str:
        return self.payload["buy_platform"]
    
    @property
    def sell_platform(self) -> str:
        return self.payload["sell_platform"]
    
    @property
    def expected_profit(self) -> float:
        return self.payload["expected_profit"]
    
    @property
    def confidence(self) -> float:
        return self.payload["confidence"]


@dataclass
class ExecutionMessage(Message):
    """Order execution status from execution agent."""
    
    @property
    def order_id(self) -> str:
        return self.payload["order_id"]
    
    @property
    def status(self) -> str:
        return self.payload["status"]
    
    @property
    def executed_price(self) -> Optional[float]:
        return self.payload.get("executed_price")


@dataclass
class RiskMessage(Message):
    """Risk metrics update from risk agent."""
    
    @property
    def var_95(self) -> float:
        return self.payload["var_95"]
    
    @property
    def kelly_fraction(self) -> float:
        return self.payload["kelly_fraction"]
    
    @property
    def max_position_size(self) -> float:
        return self.payload["max_position_size"]


class MessageBus:
    """
    Async Redis Pub/Sub wrapper with retry logic and structured logging.
    
    Features:
    - Type-safe message publishing/subscription
    - Automatic reconnection with exponential backoff
    - Correlation ID tracking for distributed tracing
    - Structured logging with context
    
    Example:
        >>> bus = MessageBus("redis://localhost:6379")
        >>> await bus.connect()
        >>> 
        >>> # Publish a message
        >>> await bus.publish(Channel.PRICE_RAW, {
        ...     "sku": "B08N5WRWNW",
        ...     "platform": "amazon",
        ...     "price": 299.99
        ... })
        >>> 
        >>> # Subscribe to messages
        >>> async def handle_price(msg: Message):
        ...     print(f"Received: {msg.payload}")
        >>> 
        >>> await bus.subscribe(Channel.PRICE_RAW, handle_price)
    """
    
    def __init__(
        self,
        redis_url: str = "redis://localhost:6379",
        max_retries: int = 5,
        retry_delay: float = 1.0,
    ):
        """
        Initialize message bus.
        
        Args:
            redis_url: Redis connection URL
            max_retries: Maximum retry attempts for transient failures
            retry_delay: Base delay for exponential backoff (seconds)
        """
        self.redis_url = redis_url
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self._client: Optional[aioredis.Redis] = None
        self._pubsub: Optional[aioredis.client.PubSub] = None
        self._handlers: Dict[str, Callable[[Message], Any]] = {}
        self._running = False
        self.logger = logger.bind(component="MessageBus")
    
    async def connect(self) -> None:
        """Establish connection to Redis."""
        try:
            self._client = await aioredis.from_url(
                self.redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
            await self._client.ping()
            self.logger.info("Connected to Redis", url=self.redis_url)
        except Exception as e:
            self.logger.error("Failed to connect to Redis", error=str(e))
            raise
    
    async def disconnect(self) -> None:
        """Close Redis connection."""
        self._running = False
        if self._pubsub:
            await self._pubsub.unsubscribe()
            await self._pubsub.close()
        if self._client:
            await self._client.close()
        self.logger.info("Disconnected from Redis")
    
    @retry(
        retry=retry_if_exception_type((aioredis.ConnectionError, aioredis.TimeoutError)),
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=10),
    )
    async def publish(
        self,
        channel: Channel,
        payload: Dict[str, Any],
        correlation_id: Optional[str] = None,
    ) -> None:
        """
        Publish message to Redis channel with retry logic.
        
        Args:
            channel: Target channel
            payload: Message payload dictionary
            correlation_id: Optional correlation ID for tracing
        
        Raises:
            RuntimeError: If not connected to Redis
        """
        if not self._client:
            raise RuntimeError("Not connected to Redis. Call connect() first.")
        
        if correlation_id is None:
            correlation_id = f"{channel.value}_{datetime.utcnow().timestamp()}"
        
        message = Message(
            channel=channel.value,
            timestamp=datetime.utcnow().isoformat(),
            correlation_id=correlation_id,
            payload=payload,
        )
        
        try:
            await self._client.publish(channel.value, message.to_json())
            self.logger.debug(
                "Published message",
                channel=channel.value,
                correlation_id=correlation_id,
            )
        except Exception as e:
            self.logger.error(
                "Failed to publish message",
                channel=channel.value,
                error=str(e),
            )
            raise
    
    async def subscribe(
        self,
        channel: Channel,
        handler: Callable[[Message], Any],
    ) -> None:
        """
        Subscribe to channel and register message handler.
        
        Args:
            channel: Channel to subscribe to
            handler: Async callback function for message processing
        """
        if not self._client:
            raise RuntimeError("Not connected to Redis. Call connect() first.")
        
        self._handlers[channel.value] = handler
        
        if not self._pubsub:
            self._pubsub = self._client.pubsub()
        
        await self._pubsub.subscribe(channel.value)
        self.logger.info("Subscribed to channel", channel=channel.value)
    
    async def start_listening(self) -> None:
        """
        Start async message processing loop.
        
        Continuously listens for messages and dispatches to registered handlers.
        Runs until disconnect() is called.
        """
        if not self._pubsub:
            raise RuntimeError("No active subscriptions. Call subscribe() first.")
        
        self._running = True
        self.logger.info("Starting message listener")
        
        try:
            async for raw_message in self._pubsub.listen():
                if not self._running:
                    break
                
                if raw_message["type"] != "message":
                    continue
                
                channel = raw_message["channel"]
                data = raw_message["data"]
                
                try:
                    message = Message.from_json(data)
                    handler = self._handlers.get(channel)
                    
                    if handler:
                        if asyncio.iscoroutinefunction(handler):
                            await handler(message)
                        else:
                            handler(message)
                    else:
                        self.logger.warning("No handler for channel", channel=channel)
                
                except Exception as e:
                    self.logger.error(
                        "Error processing message",
                        channel=channel,
                        error=str(e),
                    )
        
        except asyncio.CancelledError:
            self.logger.info("Message listener cancelled")
        except Exception as e:
            self.logger.error("Message listener error", error=str(e))
            raise
    
    async def health_check(self) -> bool:
        """
        Check Redis connection health.
        
        Returns:
            True if connected and responsive, False otherwise
        """
        try:
            if self._client:
                await self._client.ping()
                return True
        except Exception as e:
            self.logger.error("Health check failed", error=str(e))
        return False
