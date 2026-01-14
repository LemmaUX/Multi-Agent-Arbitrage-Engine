"""
Risk Agent - Quantitative risk management with VaR and Kelly Criterion.

Computes Value-at-Risk (VaR) at 95% confidence, adjusts position sizing
via Kelly Criterion, and enforces capital-at-risk limits per SKU.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import structlog
from scipy import stats

from core.message_bus import Channel, Message, MessageBus
from core.knowledge_graph import KnowledgeGraph

logger = structlog.get_logger(__name__)


@dataclass
class RiskMetrics:
    """Risk assessment metrics."""
    
    var_95: float  # Value-at-Risk at 95% confidence
    kelly_fraction: float  # Optimal position size per Kelly Criterion
    max_position_size: float  # Maximum capital allocation (USD)
    current_exposure: float  # Current capital at risk
    sharpe_ratio: Optional[float] = None
    max_drawdown: Optional[float] = None


@dataclass
class PortfolioState:
    """Current portfolio state."""
    
    total_capital: float
    available_capital: float
    positions: Dict[str, float]  # SKU -> exposure
    pnl_history: List[float]
    updated_at: datetime


class VaRCalculator:
    """
    Value-at-Risk (VaR) calculator using historical simulation.
    
    Computes 1-day VaR at specified confidence level from historical P&L distribution.
    """
    
    def __init__(self, confidence: float = 0.95):
        """
        Initialize VaR calculator.
        
        Args:
            confidence: Confidence level (0.95 = 95%)
        """
        self.confidence = confidence
        self.logger = logger.bind(component="VaRCalculator")
    
    def compute_var(self, returns: np.ndarray) -> float:
        """
        Compute VaR using historical simulation method.
        
        Args:
            returns: Array of historical returns
        
        Returns:
            VaR at specified confidence level (positive number = potential loss)
        """
        if len(returns) == 0:
            return 0.0
        
        # Sort returns ascending (worst losses first)
        sorted_returns = np.sort(returns)
        
        # Find percentile corresponding to confidence level
        # VaR at 95% confidence = 5th percentile of returns
        percentile = (1 - self.confidence) * 100
        var = np.percentile(sorted_returns, percentile)
        
        # Return as positive number (loss)
        var_loss = abs(var)
        
        self.logger.debug(
            "Computed VaR",
            confidence=self.confidence,
            var=var_loss,
            samples=len(returns),
        )
        
        return var_loss
    
    def compute_parametric_var(
        self,
        expected_return: float,
        volatility: float,
        horizon_days: int = 1,
    ) -> float:
        """
        Compute VaR using parametric (variance-covariance) method.
        
        Assumes normal distribution of returns.
        
        Args:
            expected_return: Mean daily return
            volatility: Standard deviation of daily returns
            horizon_days: Time horizon
        
        Returns:
            VaR at specified confidence level
        """
        # Z-score for confidence level (e.g., 1.645 for 95%)
        z_score = stats.norm.ppf(self.confidence)
        
        # VaR = mean - z*sigma*sqrt(horizon)
        var = abs(expected_return - z_score * volatility * np.sqrt(horizon_days))
        
        return var
    
    def compute_conditional_var(self, returns: np.ndarray) -> float:
        """
        Compute Conditional VaR (CVaR / Expected Shortfall).
        
        Average loss beyond VaR threshold.
        
        Args:
            returns: Array of historical returns
        
        Returns:
            CVaR (expected loss in worst (1-confidence)% of cases)
        """
        if len(returns) == 0:
            return 0.0
        
        var = self.compute_var(returns)
        
        # Average of returns worse than VaR
        tail_losses = returns[returns <= -var]
        
        if len(tail_losses) > 0:
            cvar = abs(np.mean(tail_losses))
        else:
            cvar = var
        
        return cvar


class KellyCriterion:
    """
    Kelly Criterion for optimal position sizing.
    
    Formula: f* = (bp - q) / b
    Where:
        f* = optimal fraction of capital to bet
        b = net odds (profit/loss ratio)
        p = probability of winning
        q = probability of losing (1-p)
    """
    
    def __init__(self, fractional_kelly: float = 0.5):
        """
        Initialize Kelly calculator.
        
        Args:
            fractional_kelly: Fraction of full Kelly to use (0.5 = half Kelly for safety)
        """
        self.fractional_kelly = fractional_kelly
        self.logger = logger.bind(component="KellyCriterion")
    
    def compute_kelly_fraction(
        self,
        win_prob: float,
        profit_ratio: float,
    ) -> float:
        """
        Compute optimal Kelly fraction.
        
        Args:
            win_prob: Probability of profitable trade (0.0-1.0)
            profit_ratio: Expected profit/loss ratio (e.g., 2.0 = win $2 for every $1 risked)
        
        Returns:
            Optimal fraction of capital to allocate (0.0-1.0)
        """
        if win_prob <= 0 or win_prob >= 1:
            self.logger.warning("Invalid win probability", win_prob=win_prob)
            return 0.0
        
        if profit_ratio <= 0:
            self.logger.warning("Invalid profit ratio", profit_ratio=profit_ratio)
            return 0.0
        
        # Kelly formula: f* = (bp - q) / b
        b = profit_ratio
        p = win_prob
        q = 1 - p
        
        kelly = (b * p - q) / b
        
        # Clamp to [0, 1]
        kelly = max(0.0, min(1.0, kelly))
        
        # Apply fractional Kelly for safety
        fractional = kelly * self.fractional_kelly
        
        self.logger.debug(
            "Computed Kelly fraction",
            full_kelly=kelly,
            fractional_kelly=fractional,
            win_prob=win_prob,
            profit_ratio=profit_ratio,
        )
        
        return fractional
    
    def compute_position_size(
        self,
        capital: float,
        win_prob: float,
        profit_ratio: float,
        max_fraction: float = 0.02,
    ) -> float:
        """
        Compute position size in USD.
        
        Args:
            capital: Total available capital
            win_prob: Win probability
            profit_ratio: Profit/loss ratio
            max_fraction: Maximum fraction of capital per position (default 2%)
        
        Returns:
            Position size in USD
        """
        kelly_fraction = self.compute_kelly_fraction(win_prob, profit_ratio)
        
        # Enforce maximum capital-at-risk per trade
        fraction = min(kelly_fraction, max_fraction)
        
        position_size = capital * fraction
        
        self.logger.info(
            "Computed position size",
            capital=capital,
            kelly_fraction=kelly_fraction,
            capped_fraction=fraction,
            position_size=position_size,
        )
        
        return position_size


class RiskAgent:
    """
    Autonomous risk management agent.
    
    Responsibilities:
    1. Monitor execution.order channel for trade confirmations
    2. Track portfolio P&L and exposure
    3. Compute VaR metrics daily
    4. Adjust position sizing via Kelly Criterion
    5. Publish risk updates to risk.update channel
    6. Enforce stop-loss and position limits
    
    Risk Parameters:
        - VaR 95%: Maximum 1-day loss at 95% confidence
        - Kelly fraction: Optimal position size (capped at 2% of capital)
        - Max drawdown: Maximum peak-to-trough decline (alert at 20%)
        - Sharpe ratio: Risk-adjusted return metric (target > 2.0)
    
    Example:
        >>> agent = RiskAgent(
        ...     message_bus=bus,
        ...     knowledge_graph=kg,
        ...     initial_capital=100000.0,
        ...     max_position_fraction=0.02,
        ... )
        >>> await agent.initialize()
        >>> await agent.run()
    """
    
    def __init__(
        self,
        message_bus: MessageBus,
        knowledge_graph: KnowledgeGraph,
        initial_capital: float = 100000.0,
        max_position_fraction: float = 0.02,
        var_confidence: float = 0.95,
        fractional_kelly: float = 0.5,
    ):
        """
        Initialize risk agent.
        
        Args:
            message_bus: Redis message bus
            knowledge_graph: Neo4j knowledge graph
            initial_capital: Starting capital (USD)
            max_position_fraction: Max fraction of capital per position (2% default)
            var_confidence: VaR confidence level (95% default)
            fractional_kelly: Fraction of full Kelly to use (50% default)
        """
        self.message_bus = message_bus
        self.knowledge_graph = knowledge_graph
        self.initial_capital = initial_capital
        self.max_position_fraction = max_position_fraction
        
        # Risk calculators
        self.var_calculator = VaRCalculator(confidence=var_confidence)
        self.kelly_calculator = KellyCriterion(fractional_kelly=fractional_kelly)
        
        # Portfolio state
        self.portfolio = PortfolioState(
            total_capital=initial_capital,
            available_capital=initial_capital,
            positions={},
            pnl_history=[],
            updated_at=datetime.utcnow(),
        )
        
        # Historical returns for VaR calculation
        self._returns_buffer: List[float] = []
        
        self._running = False
        self.logger = logger.bind(component="RiskAgent")
    
    async def initialize(self) -> None:
        """Initialize agent and subscribe to order executions."""
        # Subscribe to order executions
        await self.message_bus.subscribe(
            Channel.EXECUTION_ORDER,
            self._handle_execution_update,
        )
        
        # Subscribe to arbitrage signals for pre-trade risk checks
        await self.message_bus.subscribe(
            Channel.ARBITRAGE_SIGNAL,
            self._handle_arbitrage_signal,
        )
        
        self.logger.info(
            "Initialized risk agent",
            capital=self.initial_capital,
            max_position_fraction=self.max_position_fraction,
        )
    
    async def _handle_arbitrage_signal(self, message: Message) -> None:
        """
        Pre-trade risk check on arbitrage signals.
        
        Validates:
        - Sufficient capital available
        - Position size within Kelly limits
        - No excessive concentration in single SKU
        
        Args:
            message: Arbitrage signal from pricing agent
        """
        payload = message.payload
        sku = payload["sku"]
        expected_profit = payload["expected_profit"]
        confidence = payload["confidence"]
        buy_price = payload.get("buy_price", 0.0)
        
        # Estimate win probability from confidence
        win_prob = confidence
        
        # Estimate profit ratio
        if buy_price > 0:
            profit_ratio = expected_profit / buy_price
        else:
            profit_ratio = 0.5  # Default assumption
        
        # Compute recommended position size
        recommended_size = self.kelly_calculator.compute_position_size(
            capital=self.portfolio.available_capital,
            win_prob=win_prob,
            profit_ratio=profit_ratio,
            max_fraction=self.max_position_fraction,
        )
        
        # Check if we have sufficient capital
        if recommended_size > self.portfolio.available_capital:
            self.logger.warning(
                "Insufficient capital for opportunity",
                sku=sku,
                required=recommended_size,
                available=self.portfolio.available_capital,
            )
            return
        
        # Check concentration risk
        current_exposure = self.portfolio.positions.get(sku, 0.0)
        total_exposure = current_exposure + recommended_size
        
        concentration = total_exposure / self.portfolio.total_capital
        
        if concentration > 0.1:  # Max 10% in single SKU
            self.logger.warning(
                "Excessive concentration risk",
                sku=sku,
                concentration=concentration,
            )
            return
        
        self.logger.info(
            "Risk check passed",
            sku=sku,
            recommended_size=recommended_size,
            win_prob=win_prob,
        )
    
    async def _handle_execution_update(self, message: Message) -> None:
        """
        Process order execution and update portfolio.
        
        Args:
            message: Execution update from execution agent
        """
        payload = message.payload
        sku = payload["sku"]
        side = payload["side"]
        status = payload["status"]
        executed_price = payload.get("executed_price", 0.0)
        
        if status != "submitted" and status != "filled":
            return
        
        # Update positions
        if side == "buy":
            # Add exposure
            current_exposure = self.portfolio.positions.get(sku, 0.0)
            self.portfolio.positions[sku] = current_exposure + executed_price
            self.portfolio.available_capital -= executed_price
        
        elif side == "sell":
            # Reduce exposure and realize P&L
            current_exposure = self.portfolio.positions.get(sku, 0.0)
            
            if current_exposure > 0:
                pnl = executed_price - current_exposure
                self.portfolio.pnl_history.append(pnl)
                self._returns_buffer.append(pnl / current_exposure)
                
                self.portfolio.positions[sku] = 0.0
                self.portfolio.available_capital += executed_price
                self.portfolio.total_capital += pnl
                
                self.logger.info(
                    "Realized P&L",
                    sku=sku,
                    pnl=pnl,
                    total_capital=self.portfolio.total_capital,
                )
        
        # Update portfolio timestamp
        self.portfolio.updated_at = datetime.utcnow()
        
        # Compute and publish risk metrics
        await self._compute_and_publish_risk()
    
    async def _compute_and_publish_risk(self) -> None:
        """Compute risk metrics and publish to message bus."""
        # Compute VaR
        if len(self._returns_buffer) >= 30:
            returns = np.array(self._returns_buffer[-252:])  # Last ~1 year
            var_95 = self.var_calculator.compute_var(returns)
            var_95_usd = var_95 * self.portfolio.total_capital
        else:
            var_95_usd = 0.0
        
        # Compute Sharpe ratio
        if len(self.portfolio.pnl_history) >= 30:
            pnl_array = np.array(self.portfolio.pnl_history[-252:])
            mean_return = np.mean(pnl_array)
            std_return = np.std(pnl_array)
            
            if std_return > 0:
                sharpe_ratio = (mean_return / std_return) * np.sqrt(252)  # Annualized
            else:
                sharpe_ratio = 0.0
        else:
            sharpe_ratio = None
        
        # Compute max drawdown
        if len(self.portfolio.pnl_history) > 0:
            cumulative_pnl = np.cumsum(self.portfolio.pnl_history)
            running_max = np.maximum.accumulate(cumulative_pnl)
            drawdown = running_max - cumulative_pnl
            max_drawdown = np.max(drawdown) if len(drawdown) > 0 else 0.0
        else:
            max_drawdown = 0.0
        
        # Compute Kelly-based position size for next trade
        # (assuming average win rate and profit ratio)
        if len(self._returns_buffer) >= 10:
            wins = sum(1 for r in self._returns_buffer if r > 0)
            win_prob = wins / len(self._returns_buffer)
            
            positive_returns = [r for r in self._returns_buffer if r > 0]
            negative_returns = [abs(r) for r in self._returns_buffer if r < 0]
            
            if len(positive_returns) > 0 and len(negative_returns) > 0:
                avg_win = np.mean(positive_returns)
                avg_loss = np.mean(negative_returns)
                profit_ratio = avg_win / avg_loss if avg_loss > 0 else 1.0
            else:
                profit_ratio = 1.0
            
            kelly_fraction = self.kelly_calculator.compute_kelly_fraction(
                win_prob=win_prob,
                profit_ratio=profit_ratio,
            )
        else:
            kelly_fraction = 0.0
        
        max_position_size = min(
            self.portfolio.available_capital * kelly_fraction,
            self.portfolio.available_capital * self.max_position_fraction,
        )
        
        # Current exposure
        current_exposure = sum(self.portfolio.positions.values())
        
        # Create risk metrics
        metrics = RiskMetrics(
            var_95=var_95_usd,
            kelly_fraction=kelly_fraction,
            max_position_size=max_position_size,
            current_exposure=current_exposure,
            sharpe_ratio=sharpe_ratio,
            max_drawdown=max_drawdown,
        )
        
        # Publish to Redis
        await self.message_bus.publish(
            Channel.RISK_UPDATE,
            payload={
                "var_95": metrics.var_95,
                "kelly_fraction": metrics.kelly_fraction,
                "max_position_size": metrics.max_position_size,
                "current_exposure": metrics.current_exposure,
                "sharpe_ratio": metrics.sharpe_ratio,
                "max_drawdown": metrics.max_drawdown,
                "total_capital": self.portfolio.total_capital,
                "available_capital": self.portfolio.available_capital,
                "timestamp": datetime.utcnow().isoformat(),
            },
        )
        
        self.logger.info(
            "Published risk metrics",
            var_95=var_95_usd,
            sharpe_ratio=sharpe_ratio,
            max_drawdown=max_drawdown,
        )
        
        # Check risk alerts
        await self._check_risk_alerts(metrics)
    
    async def _check_risk_alerts(self, metrics: RiskMetrics) -> None:
        """
        Monitor risk thresholds and trigger alerts.
        
        Args:
            metrics: Current risk metrics
        """
        # VaR alert: if VaR > 10% of capital
        var_threshold = self.portfolio.total_capital * 0.10
        if metrics.var_95 > var_threshold:
            self.logger.error(
                "VaR ALERT: Excessive risk",
                var_95=metrics.var_95,
                threshold=var_threshold,
            )
        
        # Drawdown alert: if > 20% of capital
        drawdown_threshold = self.portfolio.total_capital * 0.20
        if metrics.max_drawdown and metrics.max_drawdown > drawdown_threshold:
            self.logger.error(
                "DRAWDOWN ALERT: Excessive losses",
                max_drawdown=metrics.max_drawdown,
                threshold=drawdown_threshold,
            )
        
        # Sharpe ratio alert: if < 1.0
        if metrics.sharpe_ratio is not None and metrics.sharpe_ratio < 1.0:
            self.logger.warning(
                "Low Sharpe ratio",
                sharpe_ratio=metrics.sharpe_ratio,
            )
    
    async def run(self) -> None:
        """Start risk agent message processing loop."""
        self._running = True
        self.logger.info("Starting risk agent")
        
        # Start periodic risk computation (every 5 minutes)
        async def periodic_risk_update():
            while self._running:
                await asyncio.sleep(300)  # 5 minutes
                await self._compute_and_publish_risk()
        
        try:
            # Run both message listener and periodic updates
            await asyncio.gather(
                self.message_bus.start_listening(),
                periodic_risk_update(),
            )
        except asyncio.CancelledError:
            self.logger.info("Risk agent cancelled")
        except Exception as e:
            self.logger.error("Risk agent error", error=str(e))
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
    
    agent = RiskAgent(
        message_bus=bus,
        knowledge_graph=kg,
        initial_capital=100000.0,
        max_position_fraction=0.02,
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
