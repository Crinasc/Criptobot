"""Fundação local do CryptoBot Lab, sem execução de operações."""

from cryptobot_lab.cost_calculator import (
    CommissionInfo,
    BookTickerInfo,
    DepthInfo,
    CostBreakdown,
    CostCalculator,
)
from cryptobot_lab.engine import ExecutionEngine, ExecutionResult, SimulatedWalletManager
from cryptobot_lab.indicators import Indicators, Candle, EMA, ATR
from cryptobot_lab.strategy import StrategyBase, EMATrendStrategy, Signal, SignalType

__all__ = [
    "CommissionInfo",
    "BookTickerInfo",
    "DepthInfo",
    "CostBreakdown",
    "CostCalculator",
    "ExecutionEngine",
    "ExecutionResult",
    "SimulatedWalletManager",
    "Indicators",
    "Candle",
    "EMA",
    "ATR",
    "StrategyBase",
    "EMATrendStrategy",
    "Signal",
    "SignalType",
]