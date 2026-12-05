"""Framework de estratégias, sinais e registro de estratégias suportadas.

Regra do projeto: nenhuma entrada sem stop. O stop é gravado na posição e
executado pelo motor a cada ciclo de preço (inclusive entre candles).
"""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Optional

from cryptobot_lab.database import Database, Position
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.indicators import Candle, Indicators

QTY_STEP = Decimal("0.00001")


class SignalType(Enum):
    NONE = "none"
    BUY = "buy"
    SELL = "sell"
    CLOSE = "close"
    UPDATE_STOP = "update_stop"


@dataclass
class Signal:
    """Sinal de trading gerado pela estratégia."""

    type: SignalType
    price: float
    quantity: float = 0.0
    stop_price: float = 0.0
    reason: str = ""
    metadata: dict = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class StrategyBase(ABC):
    """Classe base para todas as estratégias."""

    def __init__(
        self,
        strategy_id: str,
        database: Database,
        engine: ExecutionEngine,
    ):
        self.strategy_id = strategy_id
        self.db = database
        self.engine = engine
        self.config = self.db.get_strategy(strategy_id)
        try:
            self.params = json.loads(self.config.parameters) if self.config else {}
        except (TypeError, ValueError):
            self.params = {}
        if not isinstance(self.params, dict):
            self.params = {}
        # Compatibilidade com o nome antigo do parâmetro de stop.
        if (
            "atr_multiplier_stop" not in self.params
            and "stop_atr_multiplier" in self.params
        ):
            self.params["atr_multiplier_stop"] = self.params["stop_atr_multiplier"]
        self.symbol = (
            (self.config.symbol if self.config else "")
            or self.params.get("symbol")
            or "BTCUSDT"
        )
        self.timeframe = (self.config.timeframe if self.config else "") or "5m"
        self.position: Optional[Position] = None
        self.entries_enabled = True
        # Evita reentrar no mesmo candle em que uma posição acabou de ser fechada.
        self._last_exit_ts = 0
        self._had_position = False

    # ---------- parâmetros ----------
    def _num(self, name: str, default: float) -> float:
        try:
            return float(self.params.get(name, default))
        except (TypeError, ValueError):
            return float(default)

    def _int(self, name: str, default: int) -> int:
        return int(round(self._num(name, default)))

    # ---------- estado ----------
    def load_state(self) -> None:
        """Carrega a posição aberta do banco."""
        self.position = self.db.get_open_position(self.strategy_id)

    def _sync_position(self, candle: Candle) -> Optional[Position]:
        """Relê a posição e registra o candle em que ela foi encerrada."""
        was_open = self.position is not None or self._had_position
        current = self.db.get_open_position(self.strategy_id)
        if was_open and current is None:
            self._last_exit_ts = candle.timestamp
        self.position = current
        self._had_position = current is not None
        return current

    def save_state(self) -> None:
        if self.position:
            self.db.update_position(self.position)

    # ---------- risco ----------
    def _trading_equity(self) -> float:
        wallet = self.db.load_wallet()
        return max(0.0, wallet.available_balance + wallet.invested_capital)

    def _sized_quantity(self, entry_price: float, stop_price: float) -> float:
        """Quantidade por risco (%), limitada por max_position_pct e saldo livre."""
        if entry_price <= 0 or stop_price <= 0:
            return 0.0
        # Estratégias atuais são long-only: stop acima/igual à entrada não é
        # uma distância de risco válida e faria a posição fechar imediatamente.
        stop_distance = entry_price - stop_price
        if stop_distance <= 0:
            return 0.0

        wallet = self.db.load_wallet()
        equity = self._trading_equity()
        risk_pct = self._num("risk_per_trade_pct", 2.0)
        max_pct = self._num("max_position_pct", 15.0)

        qty_by_risk = equity * (risk_pct / 100.0) / stop_distance
        qty_by_cap = equity * (max_pct / 100.0) / entry_price
        qty_by_cash = max(0.0, wallet.available_balance) / entry_price
        qty = min(qty_by_risk, qty_by_cap, qty_by_cash)
        if qty <= 0:
            return 0.0

        step = QTY_STEP
        return float((Decimal(str(qty)) // step) * step)

    def _entry_gate(self) -> bool:
        """Trava global de 1 posição por símbolo."""
        return not self.db.has_open_position_for_symbol(
            self.symbol, exclude_strategy_id=self.strategy_id
        )

    def _can_enter(self, candle_ts: int = 0) -> bool:
        if not self.entries_enabled or not self._entry_gate():
            return False
        if candle_ts and candle_ts <= self._last_exit_ts:
            return False
        return True

    # ---------- interface ----------
    @abstractmethod
    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""

    @abstractmethod
    def on_price_update(self, price: float) -> Signal:
        """Processa atualização de preço."""

    def get_status(self) -> dict:
        return {
            "strategy_id": self.strategy_id,
            "symbol": self.symbol,
            "enabled": bool(self.config.enabled) if self.config else False,
            "entries_enabled": self.entries_enabled,
            "has_position": self.position is not None,
            "stop_price": self.position.stop_price if self.position else 0.0,
        }

    # ---------- apoio ----------
    def _trail_stop(
        self, close: float, atr: Optional[float], multiplier: float
    ) -> bool:
        """Sobe o stop por ATR, sem colocá-lo no preço atual ou acima dele."""
        if (
            self.position is None
            or not atr
            or atr <= 0
            or multiplier <= 0
            or close <= 0
        ):
            return False
        new_stop = close - atr * multiplier
        if self.position.stop_price < new_stop < close:
            updated = self.engine.update_trailing_stop(self.strategy_id, new_stop)
            if updated is not None:
                self.position = updated
                return updated.stop_price == new_stop
        return False


class EmaFlowStrategy(StrategyBase):
    """EMA Flow: cruzamento de médias com confirmação de volume."""

    def __init__(
        self,
        database: Database,
        engine: ExecutionEngine,
        strategy_id: str = "ema_flow",
    ):
        super().__init__(strategy_id, database, engine)
        self.indicators = Indicators(
            ema_fast_period=self._int("ema_fast", 9),
            ema_slow_period=self._int("ema_slow", 21),
            atr_period=self._int("atr_period", 14),
            volume_ma_period=self._int("volume_ma_period", 20),
        )
        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        vals = self.indicators.update(candle)
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close)

        self._sync_position(candle)
        if self.position:
            self._trail_stop(
                candle.close,
                vals.get("atr"),
                self._num("atr_multiplier_trailing", 2.0),
            )
            return Signal(SignalType.NONE, candle.close, reason="posicao aberta")

        if (
            self._can_enter(candle.timestamp)
            and vals.get("ema_fast") is not None
            and vals.get("ema_slow") is not None
            and vals["ema_fast"] > vals["ema_slow"]
            and vals.get("volume_ma")
            and candle.volume > vals["volume_ma"]
        ):
            atr = vals.get("atr") or 0.0
            stop = candle.close - atr * self._num("atr_multiplier_stop", 1.5)
            qty = self._sized_quantity(candle.close, stop)
            if qty <= 0:
                return Signal(SignalType.NONE, candle.close, reason="tamanho zero")
            res = self.engine.execute_buy(
                self.strategy_id, self.symbol, candle.close, qty, stop_price=stop
            )
            if res.success:
                self.position = res.position
                return Signal(SignalType.BUY, candle.close, qty, stop, res.message)
            return Signal(SignalType.NONE, candle.close, reason=res.message)

        return Signal(SignalType.NONE, candle.close)

    def on_price_update(self, price: float) -> Signal:
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position is None:
            return Signal(SignalType.NONE, price)
        atr = self.indicators.atr.get_last() if self.indicators.atr else None
        if self._trail_stop(
            price, atr, self._num("atr_multiplier_trailing", 2.0)
        ):
            return Signal(
                SignalType.UPDATE_STOP,
                price,
                stop_price=self.position.stop_price,
                reason="trailing ATR atualizado pelo preço",
            )
        return Signal(SignalType.NONE, price)


class SupertrendSarStrategy(StrategyBase):
    """SuperTrend + MACD."""

    def __init__(
        self,
        database: Database,
        engine: ExecutionEngine,
        strategy_id: str = "supertrend_sar",
    ):
        super().__init__(strategy_id, database, engine)
        self.indicators = Indicators(
            super_trend_period=self._int("super_trend_period", 10),
            super_trend_multiplier=self._num("super_trend_multiplier", 3.0),
            macd_fast=self._int("macd_fast", 12),
            macd_slow=self._int("macd_slow", 26),
            macd_signal=self._int("macd_signal", 9),
            atr_period=self._int("atr_period", 14),
        )
        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        vals = self.indicators.update(candle)
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close)

        self._sync_position(candle)
        if self.position:
            line = vals.get("super_trend")
            if (
                line is not None
                and line > self.position.stop_price
                and line < candle.close
            ):
                updated = self.engine.update_trailing_stop(self.strategy_id, line)
                if updated is not None:
                    self.position = updated
            return Signal(SignalType.NONE, candle.close, reason="posicao aberta")

        if (
            self._can_enter(candle.timestamp)
            and vals.get("super_trend_direction") == 1
            and (vals.get("macd_histogram") or 0) > 0
        ):
            stop = vals.get("super_trend") or 0.0
            if stop <= 0 or stop >= candle.close:
                stop = candle.close - (vals.get("atr") or 0.0) * self._num(
                    "atr_multiplier_stop", 1.5
                )
            qty = self._sized_quantity(candle.close, stop)
            if qty <= 0:
                return Signal(SignalType.NONE, candle.close, reason="tamanho zero")
            res = self.engine.execute_buy(
                self.strategy_id, self.symbol, candle.close, qty, stop_price=stop
            )
            if res.success:
                self.position = res.position
                return Signal(SignalType.BUY, candle.close, qty, stop, res.message)
            return Signal(SignalType.NONE, candle.close, reason=res.message)

        return Signal(SignalType.NONE, candle.close)

    def on_price_update(self, price: float) -> Signal:
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position is None:
            return Signal(SignalType.NONE, price)
        line = (
            self.indicators.super_trend.get_last()
            if self.indicators.super_trend
            else None
        )
        if (
            line is not None
            and line < price
            and self.position.stop_price < line
        ):
            updated = self.engine.update_trailing_stop(self.strategy_id, line)
            if updated is not None:
                self.position = updated
                return Signal(
                    SignalType.UPDATE_STOP,
                    price,
                    stop_price=updated.stop_price,
                    reason="trailing SuperTrend atualizado",
                )
        return Signal(SignalType.NONE, price)


class DonchianTurtleStrategy(StrategyBase):
    """Rompimento Donchian com Chandelier Exit."""

    def __init__(
        self,
        database: Database,
        engine: ExecutionEngine,
        strategy_id: str = "donchian_turtle",
    ):
        super().__init__(strategy_id, database, engine)
        self.indicators = Indicators(
            donchian_period=self._int("donchian_period", 20),
            atr_period=self._int("atr_period", 14),
        )
        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        vals = self.indicators.update(candle)
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close)

        self._sync_position(candle)
        if self.position:
            self._trail_stop(
                candle.close,
                vals.get("atr"),
                self._num("trailing_atr_multiplier", 1.5),
            )
            return Signal(SignalType.NONE, candle.close, reason="posicao aberta")

        # Rompimento deve ser comparado ao canal formado antes deste candle.
        # O canal atual já inclui candle.high e, portanto, candle.close jamais
        # poderia ficar acima dele em um candle OHLC válido.
        upper = vals.get("donchian_prev_upper")
        if self._can_enter(candle.timestamp) and upper is not None and candle.close > upper:
            atr = vals.get("atr") or 0.0
            stop = candle.close - atr * self._num("atr_multiplier_stop", 2.5)
            qty = self._sized_quantity(candle.close, stop)
            if qty <= 0:
                return Signal(SignalType.NONE, candle.close, reason="tamanho zero")
            res = self.engine.execute_buy(
                self.strategy_id, self.symbol, candle.close, qty, stop_price=stop
            )
            if res.success:
                self.position = res.position
                return Signal(SignalType.BUY, candle.close, qty, stop, res.message)
            return Signal(SignalType.NONE, candle.close, reason=res.message)

        return Signal(SignalType.NONE, candle.close)

    def on_price_update(self, price: float) -> Signal:
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position is None:
            return Signal(SignalType.NONE, price)
        atr = self.indicators.atr.get_last() if self.indicators.atr else None
        if self._trail_stop(
            price, atr, self._num("trailing_atr_multiplier", 1.5)
        ):
            return Signal(
                SignalType.UPDATE_STOP,
                price,
                stop_price=self.position.stop_price,
                reason="trailing ATR atualizado pelo preço",
            )
        return Signal(SignalType.NONE, price)


STRATEGY_CLASSES: dict[str, type[StrategyBase]] = {
    "ema_flow": EmaFlowStrategy,
    "supertrend_sar": SupertrendSarStrategy,
    "donchian_turtle": DonchianTurtleStrategy,
}


def supported_strategy_ids() -> list[str]:
    return sorted(STRATEGY_CLASSES)


def build_strategy(
    strategy_id: str, database: Database, engine: ExecutionEngine
) -> Optional[StrategyBase]:
    """Cria a estratégia pelo id. Retorna None quando o id não tem código."""
    cls = STRATEGY_CLASSES.get(strategy_id)
    if cls is None:
        return None
    return cls(database, engine, strategy_id=strategy_id)
