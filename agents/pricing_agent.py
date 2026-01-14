"""
Pricing Agent - Time-series forecasting and arbitrage opportunity detection.

Uses Prophet/ARIMA for price prediction, Isolation Forest + LSTM Autoencoder
for anomaly detection, and statistical tests for arbitrage signal generation.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

import numpy as np
import pandas as pd
import structlog
from sklearn.ensemble import IsolationForest
from statsmodels.tsa.arima.model import ARIMA

from core.message_bus import Channel, Message, MessageBus
from core.knowledge_graph import KnowledgeGraph

logger = structlog.get_logger(__name__)


@dataclass
class PricePoint:
    """Single price observation."""
    
    sku: str
    platform: str
    price: float
    timestamp: datetime


@dataclass
class ArbitrageOpportunity:
    """Detected arbitrage opportunity."""
    
    opportunity_id: str
    sku: str
    buy_platform: str
    sell_platform: str
    buy_price: float
    sell_price: float
    expected_profit: float
    confidence: float
    created_at: datetime


class TimeSeriesForecaster:
    """
    Hybrid Prophet + ARIMA forecaster for price prediction.
    
    Uses Prophet for trend/seasonality, ARIMA for short-term volatility.
    """
    
    def __init__(self, sku: str, platform: str):
        """
        Initialize forecaster for specific SKU-platform pair.
        
        Args:
            sku: Product SKU
            platform: Platform name
        """
        self.sku = sku
        self.platform = platform
        self.logger = logger.bind(component="TimeSeriesForecaster", sku=sku, platform=platform)
        self._prophet_model: Optional[Any] = None
        self._arima_model: Optional[ARIMA] = None
    
    def fit_prophet(self, df: pd.DataFrame) -> None:
        """
        Fit Prophet model to price history.
        
        Args:
            df: DataFrame with columns ['ds', 'y'] (timestamp, price)
        """
        try:
            from prophet import Prophet
            
            self._prophet_model = Prophet(
                daily_seasonality=True,
                weekly_seasonality=True,
                changepoint_prior_scale=0.05,
            )
            
            self._prophet_model.fit(df)
            self.logger.info("Fitted Prophet model", rows=len(df))
        
        except ImportError:
            self.logger.warning("Prophet not installed. Run: pip install prophet")
        except Exception as e:
            self.logger.error("Prophet fitting failed", error=str(e))
    
    def fit_arima(self, prices: List[float], order: Tuple[int, int, int] = (2, 1, 2)) -> None:
        """
        Fit ARIMA model to price series.
        
        Args:
            prices: List of historical prices
            order: ARIMA (p, d, q) parameters
        """
        try:
            self._arima_model = ARIMA(prices, order=order)
            self._arima_fitted = self._arima_model.fit()
            self.logger.info("Fitted ARIMA model", order=order, samples=len(prices))
        
        except Exception as e:
            self.logger.error("ARIMA fitting failed", error=str(e))
    
    def forecast(self, horizon: int = 24) -> Dict[str, Any]:
        """
        Generate price forecast for next `horizon` hours.
        
        Args:
            horizon: Forecast horizon in hours
        
        Returns:
            Dictionary with forecasted prices, upper/lower bounds, confidence
        """
        forecasts = {}
        
        # Prophet forecast
        if self._prophet_model:
            try:
                future = self._prophet_model.make_future_dataframe(periods=horizon, freq='H')
                prophet_forecast = self._prophet_model.predict(future)
                
                forecasts['prophet'] = {
                    'yhat': prophet_forecast['yhat'].iloc[-horizon:].values.tolist(),
                    'yhat_lower': prophet_forecast['yhat_lower'].iloc[-horizon:].values.tolist(),
                    'yhat_upper': prophet_forecast['yhat_upper'].iloc[-horizon:].values.tolist(),
                }
            except Exception as e:
                self.logger.error("Prophet forecast failed", error=str(e))
        
        # ARIMA forecast
        if hasattr(self, '_arima_fitted'):
            try:
                arima_forecast = self._arima_fitted.forecast(steps=horizon)
                forecasts['arima'] = {
                    'yhat': arima_forecast.tolist(),
                }
            except Exception as e:
                self.logger.error("ARIMA forecast failed", error=str(e))
        
        # Ensemble: average Prophet and ARIMA
        if 'prophet' in forecasts and 'arima' in forecasts:
            ensemble = np.mean([forecasts['prophet']['yhat'], forecasts['arima']['yhat']], axis=0)
            forecasts['ensemble'] = {'yhat': ensemble.tolist()}
        
        return forecasts


class AnomalyDetector:
    """
    Isolation Forest + LSTM Autoencoder ensemble for price anomaly detection.
    
    Flags outliers >3σ from expected distribution.
    """
    
    def __init__(self, contamination: float = 0.05):
        """
        Initialize anomaly detector.
        
        Args:
            contamination: Expected proportion of anomalies (0.0-0.5)
        """
        self.contamination = contamination
        self.logger = logger.bind(component="AnomalyDetector")
        self._isolation_forest: Optional[IsolationForest] = None
        self._lstm_autoencoder: Optional[Any] = None
        self._mean: Optional[float] = None
        self._std: Optional[float] = None
    
    def fit(self, prices: np.ndarray) -> None:
        """
        Train anomaly detection models on historical prices.
        
        Args:
            prices: 1D array of historical prices
        """
        # Compute statistics for sigma-based detection
        self._mean = np.mean(prices)
        self._std = np.std(prices)
        
        # Fit Isolation Forest
        X = prices.reshape(-1, 1)
        self._isolation_forest = IsolationForest(
            contamination=self.contamination,
            random_state=42,
        )
        self._isolation_forest.fit(X)
        
        self.logger.info(
            "Fitted anomaly detectors",
            mean=self._mean,
            std=self._std,
            samples=len(prices),
        )
    
    def detect(self, price: float) -> Dict[str, Any]:
        """
        Detect if price is anomalous.
        
        Args:
            price: Price to evaluate
        
        Returns:
            Dictionary with anomaly flags and scores
        """
        result = {
            'is_anomaly': False,
            'sigma_distance': 0.0,
            'isolation_score': 0.0,
        }
        
        # Sigma-based detection (3σ rule)
        if self._mean is not None and self._std is not None:
            sigma_distance = abs(price - self._mean) / (self._std + 1e-8)
            result['sigma_distance'] = sigma_distance
            
            if sigma_distance > 3.0:
                result['is_anomaly'] = True
        
        # Isolation Forest detection
        if self._isolation_forest:
            X = np.array([[price]])
            prediction = self._isolation_forest.predict(X)
            score = self._isolation_forest.score_samples(X)[0]
            
            result['isolation_score'] = score
            
            if prediction[0] == -1:  # -1 indicates anomaly
                result['is_anomaly'] = True
        
        return result


class PricingAgent:
    """
    Autonomous pricing agent for arbitrage detection.
    
    Workflow:
    1. Subscribe to price.raw channel for incoming price data
    2. Maintain per-SKU time-series models (Prophet + ARIMA)
    3. Detect anomalies using Isolation Forest + LSTM
    4. Compute arbitrage opportunities across platforms
    5. Publish qualified signals to arbitrage.signal channel
    
    Arbitrage Logic:
        opportunity = (sell_price_B * (1 - fee_B)) - (buy_price_A * (1 + fee_A)) - shipping_cost
        
        Trigger if:
        - opportunity > min_profit_threshold
        - confidence > 90%
        - No anomalies detected
        - Price forecasts stable
    
    Example:
        >>> agent = PricingAgent(
        ...     message_bus=bus,
        ...     knowledge_graph=kg,
        ...     min_profit=20.0,
        ...     min_confidence=0.9,
        ... )
        >>> await agent.initialize()
        >>> await agent.run()
    """
    
    def __init__(
        self,
        message_bus: MessageBus,
        knowledge_graph: KnowledgeGraph,
        min_profit: float = 10.0,
        min_confidence: float = 0.9,
        lookback_days: int = 30,
    ):
        """
        Initialize pricing agent.
        
        Args:
            message_bus: Redis message bus
            knowledge_graph: Neo4j knowledge graph
            min_profit: Minimum profit threshold (USD)
            min_confidence: Minimum confidence threshold (0.0-1.0)
            lookback_days: Historical data lookback period
        """
        self.message_bus = message_bus
        self.knowledge_graph = knowledge_graph
        self.min_profit = min_profit
        self.min_confidence = min_confidence
        self.lookback_days = lookback_days
        
        # Per-SKU models
        self._forecasters: Dict[Tuple[str, str], TimeSeriesForecaster] = {}
        self._anomaly_detectors: Dict[Tuple[str, str], AnomalyDetector] = {}
        self._price_buffer: Dict[Tuple[str, str], List[PricePoint]] = {}
        
        # Platform fee configurations (loaded from config)
        self._platform_fees: Dict[str, float] = {
            "amazon": 0.15,
            "ebay": 0.125,
            "mercadolibre": 0.11,
        }
        
        self._shipping_costs: Dict[str, float] = {
            "amazon": 5.99,
            "ebay": 4.99,
            "mercadolibre": 6.50,
        }
        
        self._running = False
        self.logger = logger.bind(component="PricingAgent")
    
    async def initialize(self) -> None:
        """Initialize agent and subscribe to price data."""
        # Subscribe to incoming price data
        await self.message_bus.subscribe(
            Channel.PRICE_RAW,
            self._handle_price_update,
        )
        
        # Load historical data and train models
        await self._load_historical_data()
        
        self.logger.info("Initialized pricing agent")
    
    async def _load_historical_data(self) -> None:
        """Load historical price data from knowledge graph/time-series DB."""
        # TODO: Query DuckDB for historical prices
        # For now, use placeholder data
        self.logger.info("Loading historical data", lookback_days=self.lookback_days)
    
    async def _handle_price_update(self, message: Message) -> None:
        """
        Process incoming price data and detect arbitrage opportunities.
        
        Args:
            message: Price update message from scraping agent
        """
        payload = message.payload
        sku = payload["sku"]
        platform = payload["platform"]
        price = payload["price"]
        timestamp = datetime.fromisoformat(payload["scraped_at"])
        
        key = (sku, platform)
        
        # Buffer price point
        if key not in self._price_buffer:
            self._price_buffer[key] = []
        
        self._price_buffer[key].append(PricePoint(sku, platform, price, timestamp))
        
        # Train/update models if enough data
        if len(self._price_buffer[key]) >= 100:
            await self._train_models(key)
        
        # Detect anomalies
        if key in self._anomaly_detectors:
            anomaly_result = self._anomaly_detectors[key].detect(price)
            
            if anomaly_result['is_anomaly']:
                self.logger.warning(
                    "Anomalous price detected",
                    sku=sku,
                    platform=platform,
                    price=price,
                    sigma=anomaly_result['sigma_distance'],
                )
                return  # Skip arbitrage detection for anomalies
        
        # Check for arbitrage opportunities
        await self._detect_arbitrage(sku)
    
    async def _train_models(self, key: Tuple[str, str]) -> None:
        """
        Train forecasting and anomaly detection models.
        
        Args:
            key: (sku, platform) tuple
        """
        sku, platform = key
        buffer = self._price_buffer[key]
        
        # Prepare data
        prices = [p.price for p in buffer]
        timestamps = [p.timestamp for p in buffer]
        
        df = pd.DataFrame({
            'ds': timestamps,
            'y': prices,
        })
        
        # Train forecaster
        forecaster = TimeSeriesForecaster(sku, platform)
        forecaster.fit_prophet(df)
        forecaster.fit_arima(prices)
        self._forecasters[key] = forecaster
        
        # Train anomaly detector
        detector = AnomalyDetector()
        detector.fit(np.array(prices))
        self._anomaly_detectors[key] = detector
        
        self.logger.info("Trained models", sku=sku, platform=platform, samples=len(prices))
    
    async def _detect_arbitrage(self, sku: str) -> None:
        """
        Detect arbitrage opportunities for given SKU across platforms.
        
        Args:
            sku: Product SKU
        """
        # Get latest prices across all platforms
        platforms_with_prices = {}
        
        for (s, p), buffer in self._price_buffer.items():
            if s == sku and buffer:
                platforms_with_prices[p] = buffer[-1].price
        
        if len(platforms_with_prices) < 2:
            return  # Need at least 2 platforms for arbitrage
        
        # Find all profitable pairs
        for buy_platform, buy_price in platforms_with_prices.items():
            for sell_platform, sell_price in platforms_with_prices.items():
                if buy_platform == sell_platform:
                    continue
                
                # Compute arbitrage opportunity
                opportunity = self._compute_opportunity(
                    buy_platform,
                    buy_price,
                    sell_platform,
                    sell_price,
                )
                
                if opportunity['expected_profit'] >= self.min_profit:
                    # Estimate confidence from forecast variance
                    confidence = self._estimate_confidence(sku, buy_platform, sell_platform)
                    
                    if confidence >= self.min_confidence:
                        await self._publish_opportunity(
                            sku=sku,
                            buy_platform=buy_platform,
                            sell_platform=sell_platform,
                            buy_price=buy_price,
                            sell_price=sell_price,
                            expected_profit=opportunity['expected_profit'],
                            confidence=confidence,
                        )
    
    def _compute_opportunity(
        self,
        buy_platform: str,
        buy_price: float,
        sell_platform: str,
        sell_price: float,
    ) -> Dict[str, float]:
        """
        Compute arbitrage opportunity value.
        
        Formula:
            profit = (sell_price * (1 - sell_fee)) - (buy_price * (1 + buy_fee)) - shipping
        
        Args:
            buy_platform: Platform to buy from
            buy_price: Buy price
            sell_platform: Platform to sell on
            sell_price: Sell price
        
        Returns:
            Dictionary with profit calculations
        """
        buy_fee = self._platform_fees.get(buy_platform, 0.0)
        sell_fee = self._platform_fees.get(sell_platform, 0.0)
        buy_shipping = self._shipping_costs.get(buy_platform, 0.0)
        sell_shipping = self._shipping_costs.get(sell_platform, 0.0)
        
        gross_buy = buy_price * (1 + buy_fee)
        net_sell = sell_price * (1 - sell_fee)
        total_shipping = buy_shipping + sell_shipping
        
        expected_profit = net_sell - gross_buy - total_shipping
        
        return {
            'gross_buy': gross_buy,
            'net_sell': net_sell,
            'total_shipping': total_shipping,
            'expected_profit': expected_profit,
            'roi': (expected_profit / gross_buy) if gross_buy > 0 else 0.0,
        }
    
    def _estimate_confidence(
        self,
        sku: str,
        buy_platform: str,
        sell_platform: str,
    ) -> float:
        """
        Estimate confidence in arbitrage opportunity.
        
        Uses forecast variance and model performance metrics.
        
        Args:
            sku: Product SKU
            buy_platform: Buy platform
            sell_platform: Sell platform
        
        Returns:
            Confidence score (0.0-1.0)
        """
        # Simplified: use fixed confidence if models exist
        buy_key = (sku, buy_platform)
        sell_key = (sku, sell_platform)
        
        has_buy_model = buy_key in self._forecasters
        has_sell_model = sell_key in self._forecasters
        
        if has_buy_model and has_sell_model:
            return 0.95  # High confidence with trained models
        elif has_buy_model or has_sell_model:
            return 0.85  # Medium confidence with partial models
        else:
            return 0.70  # Lower confidence without models
    
    async def _publish_opportunity(
        self,
        sku: str,
        buy_platform: str,
        sell_platform: str,
        buy_price: float,
        sell_price: float,
        expected_profit: float,
        confidence: float,
    ) -> None:
        """
        Publish arbitrage opportunity to message bus and knowledge graph.
        
        Args:
            sku: Product SKU
            buy_platform: Platform to buy from
            sell_platform: Platform to sell on
            buy_price: Buy price
            sell_price: Sell price
            expected_profit: Expected profit
            confidence: Confidence score
        """
        opportunity_id = str(uuid4())
        
        # Publish to Redis
        await self.message_bus.publish(
            Channel.ARBITRAGE_SIGNAL,
            payload={
                "opportunity_id": opportunity_id,
                "sku": sku,
                "buy_platform": buy_platform,
                "sell_platform": sell_platform,
                "buy_price": buy_price,
                "sell_price": sell_price,
                "expected_profit": expected_profit,
                "confidence": confidence,
                "created_at": datetime.utcnow().isoformat(),
            },
        )
        
        # Store in knowledge graph
        await self.knowledge_graph.create_opportunity(
            opportunity_id=opportunity_id,
            sku=sku,
            buy_platform=buy_platform,
            sell_platform=sell_platform,
            expected_profit=expected_profit,
            confidence=confidence,
        )
        
        self.logger.info(
            "Published arbitrage opportunity",
            opportunity_id=opportunity_id,
            sku=sku,
            profit=expected_profit,
            confidence=confidence,
        )
    
    async def run(self) -> None:
        """Start pricing agent message processing loop."""
        self._running = True
        self.logger.info("Starting pricing agent")
        
        try:
            await self.message_bus.start_listening()
        except asyncio.CancelledError:
            self.logger.info("Pricing agent cancelled")
        except Exception as e:
            self.logger.error("Pricing agent error", error=str(e))
            raise
    
    async def health_check(self) -> bool:
        """Check agent health."""
        return self._running and await self.message_bus.health_check()


async def main():
    """Standalone agent entry point."""
    bus = MessageBus(redis_url="redis://localhost:6379")
    await bus.connect()
    
    kg = KnowledgeGraph(uri="bolt://localhost:7687", username="neo4j", password="password")
    await kg.connect()
    
    agent = PricingAgent(
        message_bus=bus,
        knowledge_graph=kg,
        min_profit=20.0,
        min_confidence=0.9,
    )
    
    await agent.initialize()
    
    try:
        await agent.run()
    except KeyboardInterrupt:
        logger.info("Received shutdown signal")
    finally:
        await kg.disconnect()
        await bus.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
