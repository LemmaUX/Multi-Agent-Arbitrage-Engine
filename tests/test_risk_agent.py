"""Unit tests for Risk Agent."""

import pytest
import numpy as np
from datetime import datetime

from agents.risk_agent import VaRCalculator, KellyCriterion, RiskAgent


class TestVaRCalculator:
    """Test Value-at-Risk calculations."""
    
    def test_compute_var_historical(self):
        """Test VaR calculation using historical simulation."""
        np.random.seed(42)
        returns = np.random.normal(0.001, 0.02, 1000)  # Mean 0.1%, std 2%
        
        calculator = VaRCalculator(confidence=0.95)
        var = calculator.compute_var(returns)
        
        assert var > 0  # VaR should be positive (loss)
        assert isinstance(var, float)
    
    def test_compute_parametric_var(self):
        """Test parametric VaR calculation."""
        calculator = VaRCalculator(confidence=0.95)
        
        var = calculator.compute_parametric_var(
            expected_return=0.001,
            volatility=0.02,
            horizon_days=1
        )
        
        assert var > 0
        assert isinstance(var, float)
    
    def test_compute_cvar(self):
        """Test Conditional VaR (Expected Shortfall)."""
        np.random.seed(42)
        returns = np.random.normal(0.001, 0.02, 1000)
        
        calculator = VaRCalculator(confidence=0.95)
        cvar = calculator.compute_conditional_var(returns)
        
        # CVaR should be >= VaR
        var = calculator.compute_var(returns)
        assert cvar >= var


class TestKellyCriterion:
    """Test Kelly Criterion position sizing."""
    
    def test_compute_kelly_fraction(self):
        """Test Kelly fraction calculation."""
        kelly = KellyCriterion(fractional_kelly=1.0)
        
        # Favorable scenario: 60% win rate, 2:1 profit ratio
        fraction = kelly.compute_kelly_fraction(
            win_prob=0.6,
            profit_ratio=2.0
        )
        
        assert 0 <= fraction <= 1
        assert fraction > 0  # Should have positive edge
    
    def test_fractional_kelly(self):
        """Test fractional Kelly for risk reduction."""
        kelly_full = KellyCriterion(fractional_kelly=1.0)
        kelly_half = KellyCriterion(fractional_kelly=0.5)
        
        fraction_full = kelly_full.compute_kelly_fraction(0.6, 2.0)
        fraction_half = kelly_half.compute_kelly_fraction(0.6, 2.0)
        
        # Half Kelly should be exactly half of full Kelly
        assert abs(fraction_half - fraction_full * 0.5) < 0.001
    
    def test_compute_position_size(self):
        """Test position size calculation."""
        kelly = KellyCriterion(fractional_kelly=0.5)
        
        capital = 100000.0
        position_size = kelly.compute_position_size(
            capital=capital,
            win_prob=0.6,
            profit_ratio=2.0,
            max_fraction=0.02
        )
        
        assert position_size > 0
        assert position_size <= capital * 0.02  # Should respect max fraction
    
    def test_negative_edge_returns_zero(self):
        """Test that negative edge returns zero Kelly fraction."""
        kelly = KellyCriterion()
        
        # Unfavorable scenario: 40% win rate, 1:1 profit ratio
        fraction = kelly.compute_kelly_fraction(
            win_prob=0.4,
            profit_ratio=1.0
        )
        
        assert fraction == 0  # Should not bet with negative edge


@pytest.mark.asyncio
class TestRiskAgent:
    """Test risk agent integration."""
    
    async def test_portfolio_initialization(self):
        """Test portfolio state initialization."""
        from core.message_bus import MessageBus
        from core.knowledge_graph import KnowledgeGraph
        from unittest.mock import AsyncMock
        
        bus = AsyncMock(spec=MessageBus)
        kg = AsyncMock(spec=KnowledgeGraph)
        
        agent = RiskAgent(
            message_bus=bus,
            knowledge_graph=kg,
            initial_capital=100000.0,
        )
        
        assert agent.portfolio.total_capital == 100000.0
        assert agent.portfolio.available_capital == 100000.0
        assert len(agent.portfolio.positions) == 0
        assert len(agent.portfolio.pnl_history) == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
