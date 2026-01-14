"""
Neo4j Knowledge Graph interface for tracking SKUs, platforms, and arbitrage relationships.

Maintains graph of (SKU)-[:LISTED_ON]->(Platform), (Opportunity)-[:TRIGGERS]->(Order)
for real-time query optimization and historical pattern analysis.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

logger = structlog.get_logger(__name__)


@dataclass
class SKUNode:
    """Product SKU node in knowledge graph."""
    
    sku: str
    category: Optional[str] = None
    brand: Optional[str] = None
    title: Optional[str] = None
    created_at: Optional[str] = None


@dataclass
class PlatformNode:
    """Marketplace platform node."""
    
    platform: str
    fee_percentage: float
    avg_shipping_cost: float
    avg_fulfillment_days: int
    rate_limit_per_sec: float


@dataclass
class ListingRelationship:
    """SKU listing relationship on platform."""
    
    sku: str
    platform: str
    current_price: float
    currency: str
    in_stock: bool
    last_updated: str


@dataclass
class OpportunityNode:
    """Arbitrage opportunity node."""
    
    opportunity_id: str
    sku: str
    buy_platform: str
    sell_platform: str
    expected_profit: float
    confidence: float
    created_at: str
    status: str  # "detected", "executed", "expired"


@dataclass
class OrderNode:
    """Order execution node."""
    
    order_id: str
    opportunity_id: str
    side: str  # "buy" or "sell"
    platform: str
    executed_price: Optional[float] = None
    status: str = "pending"
    created_at: Optional[str] = None
    completed_at: Optional[str] = None


class KnowledgeGraph:
    """
    Neo4j knowledge graph interface for arbitrage engine state management.
    
    Schema:
        Nodes:
            - SKU: Product identifiers with metadata
            - Platform: Marketplace configurations
            - Opportunity: Detected arbitrage signals
            - Order: Executed buy/sell transactions
        
        Relationships:
            - (SKU)-[:LISTED_ON {price, stock}]->(Platform)
            - (Opportunity)-[:TARGETS]->(SKU)
            - (Opportunity)-[:TRIGGERS]->(Order)
            - (Order)-[:EXECUTED_ON]->(Platform)
    
    Example:
        >>> kg = KnowledgeGraph(uri="bolt://localhost:7687")
        >>> await kg.connect()
        >>> 
        >>> # Create SKU and platform nodes
        >>> await kg.create_sku("B08N5WRWNW", category="Electronics")
        >>> await kg.create_platform("amazon", fee=0.15, shipping=5.99)
        >>> 
        >>> # Record listing
        >>> await kg.create_listing("B08N5WRWNW", "amazon", 299.99, "USD")
        >>> 
        >>> # Find cross-platform arbitrage
        >>> opps = await kg.find_arbitrage_opportunities(min_profit=20.0)
    """
    
    def __init__(
        self,
        uri: str = "bolt://localhost:7687",
        username: str = "neo4j",
        password: str = "password",
        database: str = "neo4j",
    ):
        """
        Initialize Neo4j connection.
        
        Args:
            uri: Neo4j bolt URI
            username: Database username
            password: Database password
            database: Target database name
        """
        self.uri = uri
        self.username = username
        self.password = password
        self.database = database
        self._driver: Optional[Any] = None
        self.logger = logger.bind(component="KnowledgeGraph")
    
    async def connect(self) -> None:
        """Establish connection to Neo4j."""
        try:
            from neo4j import AsyncGraphDatabase
            
            self._driver = AsyncGraphDatabase.driver(
                self.uri,
                auth=(self.username, self.password),
            )
            
            # Verify connectivity
            await self._driver.verify_connectivity()
            
            # Create indexes for performance
            await self._create_indexes()
            
            self.logger.info("Connected to Neo4j", uri=self.uri)
        
        except ImportError:
            self.logger.error("neo4j library not installed. Run: pip install neo4j")
            raise
        except Exception as e:
            self.logger.error("Failed to connect to Neo4j", error=str(e))
            raise
    
    async def disconnect(self) -> None:
        """Close Neo4j connection."""
        if self._driver:
            await self._driver.close()
            self.logger.info("Disconnected from Neo4j")
    
    async def _create_indexes(self) -> None:
        """Create indexes and constraints for optimal query performance."""
        async with self._driver.session(database=self.database) as session:
            indexes = [
                "CREATE CONSTRAINT sku_unique IF NOT EXISTS FOR (s:SKU) REQUIRE s.sku IS UNIQUE",
                "CREATE CONSTRAINT platform_unique IF NOT EXISTS FOR (p:Platform) REQUIRE p.name IS UNIQUE",
                "CREATE CONSTRAINT opportunity_unique IF NOT EXISTS FOR (o:Opportunity) REQUIRE o.opportunity_id IS UNIQUE",
                "CREATE CONSTRAINT order_unique IF NOT EXISTS FOR (o:Order) REQUIRE o.order_id IS UNIQUE",
                "CREATE INDEX sku_category IF NOT EXISTS FOR (s:SKU) ON (s.category)",
                "CREATE INDEX opportunity_status IF NOT EXISTS FOR (o:Opportunity) ON (o.status)",
                "CREATE INDEX opportunity_created IF NOT EXISTS FOR (o:Opportunity) ON (o.created_at)",
            ]
            
            for index_query in indexes:
                try:
                    await session.run(index_query)
                except Exception as e:
                    self.logger.debug("Index creation skipped", query=index_query, error=str(e))
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def create_sku(
        self,
        sku: str,
        category: Optional[str] = None,
        brand: Optional[str] = None,
        title: Optional[str] = None,
    ) -> None:
        """
        Create or update SKU node.
        
        Args:
            sku: Product SKU identifier
            category: Product category
            brand: Brand name
            title: Product title
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MERGE (s:SKU {sku: $sku})
            SET s.category = $category,
                s.brand = $brand,
                s.title = $title,
                s.updated_at = datetime()
            ON CREATE SET s.created_at = datetime()
            RETURN s
            """
            
            await session.run(
                query,
                sku=sku,
                category=category,
                brand=brand,
                title=title,
            )
            
            self.logger.debug("Created SKU node", sku=sku)
    
    async def create_platform(
        self,
        platform: str,
        fee_percentage: float,
        avg_shipping_cost: float,
        avg_fulfillment_days: int = 3,
        rate_limit_per_sec: float = 1.0,
    ) -> None:
        """
        Create or update platform node.
        
        Args:
            platform: Platform name (e.g., "amazon", "ebay")
            fee_percentage: Transaction fee as decimal (0.15 = 15%)
            avg_shipping_cost: Average shipping cost in USD
            avg_fulfillment_days: Average fulfillment time
            rate_limit_per_sec: API rate limit (requests/second)
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MERGE (p:Platform {name: $platform})
            SET p.fee_percentage = $fee_percentage,
                p.avg_shipping_cost = $avg_shipping_cost,
                p.avg_fulfillment_days = $avg_fulfillment_days,
                p.rate_limit_per_sec = $rate_limit_per_sec,
                p.updated_at = datetime()
            ON CREATE SET p.created_at = datetime()
            RETURN p
            """
            
            await session.run(
                query,
                platform=platform,
                fee_percentage=fee_percentage,
                avg_shipping_cost=avg_shipping_cost,
                avg_fulfillment_days=avg_fulfillment_days,
                rate_limit_per_sec=rate_limit_per_sec,
            )
            
            self.logger.debug("Created platform node", platform=platform)
    
    async def create_listing(
        self,
        sku: str,
        platform: str,
        price: float,
        currency: str = "USD",
        in_stock: bool = True,
    ) -> None:
        """
        Create or update SKU listing relationship.
        
        Args:
            sku: Product SKU
            platform: Platform name
            price: Current price
            currency: Price currency
            in_stock: Stock availability
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MATCH (s:SKU {sku: $sku})
            MATCH (p:Platform {name: $platform})
            MERGE (s)-[r:LISTED_ON]->(p)
            SET r.current_price = $price,
                r.currency = $currency,
                r.in_stock = $in_stock,
                r.last_updated = datetime()
            RETURN r
            """
            
            await session.run(
                query,
                sku=sku,
                platform=platform,
                price=price,
                currency=currency,
                in_stock=in_stock,
            )
            
            self.logger.debug("Created listing", sku=sku, platform=platform, price=price)
    
    async def create_opportunity(
        self,
        opportunity_id: str,
        sku: str,
        buy_platform: str,
        sell_platform: str,
        expected_profit: float,
        confidence: float,
    ) -> None:
        """
        Record arbitrage opportunity.
        
        Args:
            opportunity_id: Unique opportunity identifier
            sku: Target SKU
            buy_platform: Platform to buy from
            sell_platform: Platform to sell on
            expected_profit: Expected profit in USD
            confidence: Confidence score (0.0-1.0)
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MATCH (s:SKU {sku: $sku})
            MATCH (buy:Platform {name: $buy_platform})
            MATCH (sell:Platform {name: $sell_platform})
            CREATE (o:Opportunity {
                opportunity_id: $opportunity_id,
                sku: $sku,
                buy_platform: $buy_platform,
                sell_platform: $sell_platform,
                expected_profit: $expected_profit,
                confidence: $confidence,
                status: 'detected',
                created_at: datetime()
            })
            CREATE (o)-[:TARGETS]->(s)
            CREATE (o)-[:BUYS_FROM]->(buy)
            CREATE (o)-[:SELLS_ON]->(sell)
            RETURN o
            """
            
            await session.run(
                query,
                opportunity_id=opportunity_id,
                sku=sku,
                buy_platform=buy_platform,
                sell_platform=sell_platform,
                expected_profit=expected_profit,
                confidence=confidence,
            )
            
            self.logger.info(
                "Created opportunity",
                opportunity_id=opportunity_id,
                profit=expected_profit,
            )
    
    async def create_order(
        self,
        order_id: str,
        opportunity_id: str,
        side: str,
        platform: str,
        executed_price: Optional[float] = None,
    ) -> None:
        """
        Record order execution.
        
        Args:
            order_id: Unique order identifier
            opportunity_id: Parent opportunity ID
            side: "buy" or "sell"
            platform: Execution platform
            executed_price: Actual execution price
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MATCH (opp:Opportunity {opportunity_id: $opportunity_id})
            MATCH (p:Platform {name: $platform})
            CREATE (o:Order {
                order_id: $order_id,
                opportunity_id: $opportunity_id,
                side: $side,
                platform: $platform,
                executed_price: $executed_price,
                status: 'pending',
                created_at: datetime()
            })
            CREATE (opp)-[:TRIGGERS]->(o)
            CREATE (o)-[:EXECUTED_ON]->(p)
            RETURN o
            """
            
            await session.run(
                query,
                order_id=order_id,
                opportunity_id=opportunity_id,
                side=side,
                platform=platform,
                executed_price=executed_price,
            )
            
            self.logger.info("Created order", order_id=order_id, side=side)
    
    async def find_arbitrage_opportunities(
        self,
        min_profit: float = 10.0,
        min_confidence: float = 0.9,
    ) -> List[Dict[str, Any]]:
        """
        Query for active arbitrage opportunities meeting criteria.
        
        Args:
            min_profit: Minimum expected profit threshold
            min_confidence: Minimum confidence threshold
        
        Returns:
            List of opportunity dictionaries
        """
        async with self._driver.session(database=self.database) as session:
            query = """
            MATCH (s:SKU)-[lb:LISTED_ON]->(buy:Platform)
            MATCH (s)-[ls:LISTED_ON]->(sell:Platform)
            WHERE buy <> sell
              AND lb.in_stock = true
              AND ls.in_stock = true
            WITH s, buy, sell, lb, ls,
                 (ls.current_price * (1 - sell.fee_percentage)) - 
                 (lb.current_price * (1 + buy.fee_percentage)) - 
                 (buy.avg_shipping_cost + sell.avg_shipping_cost) AS profit
            WHERE profit >= $min_profit
            RETURN s.sku AS sku,
                   buy.name AS buy_platform,
                   sell.name AS sell_platform,
                   lb.current_price AS buy_price,
                   ls.current_price AS sell_price,
                   profit AS expected_profit
            ORDER BY profit DESC
            LIMIT 100
            """
            
            result = await session.run(query, min_profit=min_profit)
            records = await result.data()
            
            self.logger.info("Found opportunities", count=len(records))
            return records
    
    async def get_sku_price_history(
        self,
        sku: str,
        platform: str,
        days: int = 30,
    ) -> List[Dict[str, Any]]:
        """
        Get historical price data for SKU on platform.
        
        Note: Requires price history to be stored separately in time-series DB.
        This is a placeholder for graph-based queries.
        
        Args:
            sku: Product SKU
            platform: Platform name
            days: Lookback period
        
        Returns:
            List of price records
        """
        # In production, this would query DuckDB/InfluxDB
        # Here we return current price from graph
        async with self._driver.session(database=self.database) as session:
            query = """
            MATCH (s:SKU {sku: $sku})-[r:LISTED_ON]->(p:Platform {name: $platform})
            RETURN r.current_price AS price,
                   r.currency AS currency,
                   r.last_updated AS timestamp
            """
            
            result = await session.run(query, sku=sku, platform=platform)
            records = await result.data()
            
            return records
    
    async def health_check(self) -> bool:
        """
        Verify Neo4j connectivity.
        
        Returns:
            True if connected, False otherwise
        """
        try:
            if self._driver:
                await self._driver.verify_connectivity()
                return True
        except Exception as e:
            self.logger.error("Health check failed", error=str(e))
        return False
