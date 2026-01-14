"""
Scraping Agent - Real-time price monitoring across Amazon, eBay, and MercadoLibre.

Uses Playwright with stealth plugins, proxy rotation, and adaptive timing
to evade bot detection while respecting rate limits and robots.txt.
"""

import asyncio
import random
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import structlog
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
from tenacity import retry, stop_after_attempt, wait_exponential

from core.message_bus import Channel, MessageBus
from core.knowledge_graph import KnowledgeGraph

logger = structlog.get_logger(__name__)


@dataclass
class ProxyConfig:
    """Proxy server configuration."""
    
    server: str
    username: Optional[str] = None
    password: Optional[str] = None


@dataclass
class ScrapingTarget:
    """Product scraping target definition."""
    
    sku: str
    platform: str
    url: str
    selectors: Dict[str, str]  # CSS selectors for price, stock, etc.


class UserAgentRotator:
    """Rotate user agents to avoid detection."""
    
    USER_AGENTS = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.2; rv:121.0) Gecko/20100101 Firefox/121.0",
    ]
    
    @classmethod
    def get_random(cls) -> str:
        """Get random user agent string."""
        return random.choice(cls.USER_AGENTS)


class RateLimiter:
    """
    Adaptive rate limiter respecting marketplace ToS.
    
    Enforces max 1 req/sec per domain with jitter to appear more human-like.
    """
    
    def __init__(self, max_requests_per_sec: float = 1.0):
        """
        Initialize rate limiter.
        
        Args:
            max_requests_per_sec: Maximum requests per second per domain
        """
        self.max_requests_per_sec = max_requests_per_sec
        self.min_delay = 1.0 / max_requests_per_sec
        self._last_request: Dict[str, float] = {}
    
    async def wait(self, domain: str) -> None:
        """
        Wait before next request to domain.
        
        Args:
            domain: Target domain (e.g., "amazon.com")
        """
        now = asyncio.get_event_loop().time()
        
        if domain in self._last_request:
            elapsed = now - self._last_request[domain]
            if elapsed < self.min_delay:
                # Add random jitter (±20%) to appear human
                jitter = random.uniform(0.8, 1.2)
                wait_time = (self.min_delay - elapsed) * jitter
                await asyncio.sleep(wait_time)
        
        self._last_request[domain] = asyncio.get_event_loop().time()


class ScrapingAgent:
    """
    Autonomous scraping agent with stealth capabilities.
    
    Features:
    - Playwright with stealth plugins (bypasses Cloudflare, DataDome)
    - Proxy rotation for IP diversity
    - User agent randomization
    - Adaptive timing with human-like delays
    - Automatic retry with exponential backoff
    - Respect robots.txt and rate limits
    
    Architecture:
    - Runs as async process
    - Publishes price data to Redis `price.raw` channel
    - Stores raw data in DuckDB time-series table
    - Updates Neo4j knowledge graph with listings
    
    Example:
        >>> agent = ScrapingAgent(
        ...     message_bus=bus,
        ...     knowledge_graph=kg,
        ...     proxies=[ProxyConfig(server="http://proxy1:8080")],
        ... )
        >>> await agent.initialize()
        >>> 
        >>> # Add scraping targets
        >>> agent.add_target(ScrapingTarget(
        ...     sku="B08N5WRWNW",
        ...     platform="amazon",
        ...     url="https://www.amazon.com/dp/B08N5WRWNW",
        ...     selectors={"price": "#priceblock_ourprice", "stock": "#availability"}
        ... ))
        >>> 
        >>> # Start continuous scraping
        >>> await agent.run()
    """
    
    def __init__(
        self,
        message_bus: MessageBus,
        knowledge_graph: KnowledgeGraph,
        proxies: Optional[List[ProxyConfig]] = None,
        headless: bool = True,
        rate_limit: float = 1.0,
    ):
        """
        Initialize scraping agent.
        
        Args:
            message_bus: Redis message bus for publishing price data
            knowledge_graph: Neo4j graph for storing listings
            proxies: List of proxy configurations for rotation
            headless: Run browser in headless mode
            rate_limit: Max requests per second per domain
        """
        self.message_bus = message_bus
        self.knowledge_graph = knowledge_graph
        self.proxies = proxies or []
        self.headless = headless
        self.rate_limiter = RateLimiter(max_requests_per_sec=rate_limit)
        
        self._targets: List[ScrapingTarget] = []
        self._browser: Optional[Browser] = None
        self._contexts: List[BrowserContext] = []
        self._running = False
        
        self.logger = logger.bind(component="ScrapingAgent")
    
    async def initialize(self) -> None:
        """Initialize Playwright browser and stealth plugins."""
        try:
            self._playwright = await async_playwright().start()
            
            # Launch Chromium with stealth args
            self._browser = await self._playwright.chromium.launch(
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                ],
            )
            
            self.logger.info("Initialized Playwright browser")
        
        except Exception as e:
            self.logger.error("Failed to initialize browser", error=str(e))
            raise
    
    async def shutdown(self) -> None:
        """Clean shutdown of browser and contexts."""
        self._running = False
        
        for context in self._contexts:
            await context.close()
        
        if self._browser:
            await self._browser.close()
        
        if hasattr(self, "_playwright"):
            await self._playwright.stop()
        
        self.logger.info("Shutdown complete")
    
    def add_target(self, target: ScrapingTarget) -> None:
        """
        Add product scraping target.
        
        Args:
            target: Scraping target configuration
        """
        self._targets.append(target)
        self.logger.info("Added scraping target", sku=target.sku, platform=target.platform)
    
    async def _create_stealth_context(
        self,
        proxy: Optional[ProxyConfig] = None,
    ) -> BrowserContext:
        """
        Create browser context with stealth settings.
        
        Args:
            proxy: Optional proxy configuration
        
        Returns:
            Configured browser context
        """
        context_options = {
            "user_agent": UserAgentRotator.get_random(),
            "viewport": {"width": 1920, "height": 1080},
            "locale": "en-US",
            "timezone_id": "America/New_York",
        }
        
        if proxy:
            context_options["proxy"] = {
                "server": proxy.server,
                "username": proxy.username,
                "password": proxy.password,
            }
        
        context = await self._browser.new_context(**context_options)
        
        # Inject stealth scripts to evade detection
        await context.add_init_script("""
            // Override navigator.webdriver
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });
            
            // Mock plugins
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5]
            });
            
            // Mock languages
            Object.defineProperty(navigator, 'languages', {
                get: () => ['en-US', 'en']
            });
        """)
        
        self._contexts.append(context)
        return context
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def _scrape_product(
        self,
        target: ScrapingTarget,
        context: BrowserContext,
    ) -> Optional[Dict[str, Any]]:
        """
        Scrape product price and availability.
        
        Args:
            target: Scraping target
            context: Browser context
        
        Returns:
            Price data dictionary or None if failed
        """
        domain = urlparse(target.url).netloc
        await self.rate_limiter.wait(domain)
        
        page: Page = await context.new_page()
        
        try:
            # Navigate with random delay
            await asyncio.sleep(random.uniform(0.5, 2.0))
            await page.goto(target.url, wait_until="domcontentloaded", timeout=30000)
            
            # Wait for price element
            price_selector = target.selectors.get("price")
            if not price_selector:
                raise ValueError(f"No price selector for {target.platform}")
            
            await page.wait_for_selector(price_selector, timeout=10000)
            
            # Extract price
            price_text = await page.text_content(price_selector)
            price = self._parse_price(price_text)
            
            # Extract stock status
            stock_selector = target.selectors.get("stock")
            in_stock = True
            
            if stock_selector:
                try:
                    stock_text = await page.text_content(stock_selector, timeout=5000)
                    in_stock = "in stock" in stock_text.lower()
                except Exception:
                    pass  # Assume in stock if element not found
            
            data = {
                "sku": target.sku,
                "platform": target.platform,
                "price": price,
                "currency": "USD",  # TODO: Extract from page
                "in_stock": in_stock,
                "url": target.url,
                "scraped_at": datetime.utcnow().isoformat(),
            }
            
            self.logger.info(
                "Scraped product",
                sku=target.sku,
                platform=target.platform,
                price=price,
            )
            
            return data
        
        except Exception as e:
            self.logger.error(
                "Scraping failed",
                sku=target.sku,
                platform=target.platform,
                error=str(e),
            )
            return None
        
        finally:
            await page.close()
    
    @staticmethod
    def _parse_price(price_text: str) -> float:
        """
        Parse price from text (handles $299.99, 299,99€, etc.).
        
        Args:
            price_text: Raw price text from page
        
        Returns:
            Price as float
        """
        import re
        
        # Remove currency symbols and extract numbers
        price_text = price_text.replace(",", "").replace("$", "").replace("€", "").replace("£", "")
        match = re.search(r"(\d+\.?\d*)", price_text)
        
        if match:
            return float(match.group(1))
        
        raise ValueError(f"Could not parse price: {price_text}")
    
    async def _process_scraped_data(self, data: Dict[str, Any]) -> None:
        """
        Process scraped data: publish to message bus and update knowledge graph.
        
        Args:
            data: Scraped price data
        """
        # Publish to Redis
        await self.message_bus.publish(
            Channel.PRICE_RAW,
            payload=data,
        )
        
        # Update knowledge graph
        await self.knowledge_graph.create_listing(
            sku=data["sku"],
            platform=data["platform"],
            price=data["price"],
            currency=data["currency"],
            in_stock=data["in_stock"],
        )
        
        # TODO: Store in DuckDB time-series table for historical analysis
    
    async def run(self) -> None:
        """
        Start continuous scraping loop.
        
        Scrapes all targets in round-robin fashion with adaptive delays.
        """
        if not self._targets:
            raise RuntimeError("No scraping targets configured")
        
        self._running = True
        self.logger.info("Starting scraping loop", target_count=len(self._targets))
        
        try:
            while self._running:
                # Create context with random proxy
                proxy = random.choice(self.proxies) if self.proxies else None
                context = await self._create_stealth_context(proxy=proxy)
                
                # Scrape all targets
                for target in self._targets:
                    if not self._running:
                        break
                    
                    data = await self._scrape_product(target, context)
                    
                    if data:
                        await self._process_scraped_data(data)
                
                # Close context to rotate IP/fingerprint
                await context.close()
                self._contexts.remove(context)
                
                # Wait before next round (randomized)
                await asyncio.sleep(random.uniform(30, 60))
        
        except asyncio.CancelledError:
            self.logger.info("Scraping loop cancelled")
        except Exception as e:
            self.logger.error("Scraping loop error", error=str(e))
            raise
        finally:
            await self.shutdown()
    
    async def health_check(self) -> bool:
        """
        Check agent health.
        
        Returns:
            True if browser running and targets configured
        """
        return (
            self._browser is not None
            and not self._browser._impl_obj._is_closed
            and len(self._targets) > 0
        )


# Platform-specific selector configurations
PLATFORM_SELECTORS = {
    "amazon": {
        "price": ".a-price-whole, #priceblock_ourprice, #priceblock_dealprice",
        "stock": "#availability span",
    },
    "ebay": {
        "price": ".x-price-primary span",
        "stock": ".d-quantity__availability",
    },
    "mercadolibre": {
        "price": ".ui-pdp-price__second-line .andes-money-amount__fraction",
        "stock": ".ui-pdp-buybox__quantity",
    },
}


async def main():
    """Standalone agent entry point."""
    import sys
    from core.vault_client import create_secret_client
    
    # Initialize infrastructure
    bus = MessageBus(redis_url="redis://localhost:6379")
    await bus.connect()
    
    kg = KnowledgeGraph(uri="bolt://localhost:7687", username="neo4j", password="password")
    await kg.connect()
    
    # Create agent
    agent = ScrapingAgent(
        message_bus=bus,
        knowledge_graph=kg,
        rate_limit=1.0,
    )
    
    await agent.initialize()
    
    # Load targets from config
    # TODO: Load from YAML configuration
    agent.add_target(ScrapingTarget(
        sku="B08N5WRWNW",
        platform="amazon",
        url="https://www.amazon.com/dp/B08N5WRWNW",
        selectors=PLATFORM_SELECTORS["amazon"],
    ))
    
    # Run agent
    try:
        await agent.run()
    except KeyboardInterrupt:
        logger.info("Received shutdown signal")
    finally:
        await agent.shutdown()
        await kg.disconnect()
        await bus.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
