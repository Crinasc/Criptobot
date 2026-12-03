"""Framework de estratégias e implementação EMA Trend Following."""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from cryptobot_lab.indicators import Indicators, Candle
from cryptobot_lab.engine import ExecutionEngine, ExecutionResult
from cryptobot_lab.database import Database, Position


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
    
    def __init__(self, strategy_id: str, database: Database, engine: ExecutionEngine):
        self.strategy_id = strategy_id
        self.db = database
        self.engine = engine
        self.config = self.db.get_strategy(strategy_id)
        self.params = json.loads(self.config.parameters) if self.config else {}
        self.position: Optional[Position] = None
        self.profit_protection_active = False
        self.highest_price_since_entry: float = 0.0
        self.lowest_price_since_entry: float = 0.0
    
    @abstractmethod
    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""
        pass
    
    @abstractmethod
    def on_price_update(self, price: float) -> Signal:
        """Processa atualização de preço entre candles (para stop management)."""
        pass
    
    def load_state(self) -> None:
        """Carrega estado persistido (posição aberta, stops, etc.)."""
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position:
            if self.position.side == "long":
                self.highest_price_since_entry = max(self.position.current_price, self.position.avg_entry_price)
            else:
                self.lowest_price_since_entry = min(self.position.current_price, self.position.avg_entry_price)
            # Verifica se proteção de lucro já está ativa
            entry_risk = abs(self.position.avg_entry_price - self.position.stop_price)
            if entry_risk > 0:
                current_r = (self.position.current_price - self.position.avg_entry_price) / entry_risk
                if current_r >= 1.0:
                    self.profit_protection_active = True
    
    def save_state(self) -> None:
        """Salva estado se necessário."""
        if self.position:
            self.db.update_position(self.position)
    
    def get_status(self) -> dict:
        """Retorna status atual da estratégia."""
        wallet = self.db.load_wallet()
        return {
            "strategy_id": self.strategy_id,
            "enabled": self.config.enabled if self.config else False,
            "has_position": self.position is not None,
            "position": {
                "side": self.position.side,
                "quantity": self.position.quantity,
                "entry_price": self.position.avg_entry_price,
                "current_price": self.position.current_price,
                "stop_price": self.position.stop_price,
                "unrealized_pnl": (self.position.current_price - self.position.avg_entry_price) * self.position.quantity
                                 - self.position.fees_paid if self.position else 0,
                "profit_protection_active": self.profit_protection_active,
            } if self.position else None,
            "wallet": {
                "available_balance": wallet.available_balance,
                "invested_capital": wallet.invested_capital,
                "total_equity": wallet.total_equity,
                "realized_pnl": wallet.realized_pnl,
                "unrealized_pnl": wallet.unrealized_pnl,
            },
            "parameters": self.params,
        }


class EMATrendStrategy(StrategyBase):
    """
    EMA Trend Following com proteção progressiva de lucros.
    
    Entrada:
    - EMA 20 > EMA 50
    - Pullback próximo à EMA 20
    - Candle fecha acima da EMA 20
    
    Stop Inicial: ATR × multiplier
    
    Proteção de Lucro (+1R):
    - Ativa trailing stop ATR × trailing_multiplier
    - Stop só avança a favor
    
    Saída:
    - Stop atingido
    - 2 candles consecutivos fechando abaixo da EMA 20 (mudança de cenário)
    """
    
    def __init__(self, database: Database, engine: ExecutionEngine):
        super().__init__("ema_trend", database, engine)
        
        # Parâmetros padrão (sobrescritos por config.parameters)
        self.ema_fast_period = self.params.get("ema_fast", 20)
        self.ema_slow_period = self.params.get("ema_slow", 50)
        self.atr_period = self.params.get("atr_period", 14)
        self.atr_multiplier_stop = self.params.get("atr_multiplier_stop", 2.0)
        self.atr_multiplier_trailing = self.params.get("atr_multiplier_trailing", 2.0)
        self.risk_per_trade_pct = self.params.get("risk_per_trade_pct", 2.0)
        self.pullback_threshold_pct = self.params.get("pullback_threshold_pct", 0.5)
        self.confirmation_candles = self.params.get("confirmation_candles", 2)
        
        self.indicators = Indicators(
            ema_fast_period=self.ema_fast_period,
            ema_slow_period=self.ema_slow_period,
            atr_period=self.atr_period,
        )
        
        # Contador de candles abaixo da EMA 20
        self.candles_below_ema20 = 0
        
        self.load_state()
    
    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado de 5 minutos."""
        # Atualiza indicadores
        values = self.indicators.update(candle)
        
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close, reason="Indicadores não prontos")
        
        ema_fast = values["ema_fast"]
        ema_slow = values["ema_slow"]
        atr = values["atr"]
        close = values["close"]
        
        # Atualiza posição se existir
        if self.position:
            self.position = self.engine.update_position_price(self.strategy_id, close)
            if not self.position:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema20 = 0
                return Signal(SignalType.NONE, close, reason="Posição fechada")
        
        # === GESTÃO DE POSIÇÃO ABERTA ===
        if self.position:
            return self._manage_open_position(candle, ema_fast, atr, close)
        
        # === ENTRADA NOVA ===
        return self._check_entry_conditions(candle, ema_fast, ema_slow, atr, close)
    
    def _check_entry_conditions(
        self, 
        candle: Candle, 
        ema_fast: float, 
        ema_slow: float, 
        atr: float,
        close: float
    ) -> Signal:
        """Verifica condições de entrada para nova posição."""
        
        # 1. Tendência: EMA 20 > EMA 50
        if ema_fast <= ema_slow:
            return Signal(SignalType.NONE, close, reason="EMA 20 <= EMA 50 (sem tendência de alta)")
        
        # 2. Pullback: preço chegou próximo à EMA 20
        distance_to_ema20 = abs(close - ema_fast) / ema_fast * 100
        if distance_to_ema20 > self.pullback_threshold_pct:
            return Signal(SignalType.NONE, close, reason=f"Pullback insuficiente: {distance_to_ema20:.2f}% > {self.pullback_threshold_pct}%")
        
        # 3. Confirmação: candle fechou acima da EMA 20
        if close <= ema_fast:
            return Signal(SignalType.NONE, close, reason="Candle não fechou acima da EMA 20")
        
        # Todas condições atendidas - calcular posição
        wallet = self.db.load_wallet()
        risk_amount = wallet.total_equity * (self.risk_per_trade_pct / 100)
        stop_distance = atr * self.atr_multiplier_stop
        stop_price = close - stop_distance
        
        if stop_price <= 0:
            return Signal(SignalType.NONE, close, reason="Stop price inválido")
        
        risk_per_unit = close - stop_price
        if risk_per_unit <= 0:
            return Signal(SignalType.NONE, close, reason="Risco por unidade inválido")
        
        quantity = risk_amount / risk_per_unit
        
        # Arredondar quantidade (step size BTCUSDT = 0.00001)
        from decimal import Decimal
        step = Decimal("0.00001")
        qty_decimal = (Decimal(str(quantity)) // step) * step
        quantity = float(qty_decimal)
        
        if quantity <= 0:
            return Signal(SignalType.NONE, close, reason="Quantidade calculada zero")
        
        # Executa compra
        result = self.engine.execute_buy(
            strategy_id=self.strategy_id,
            symbol="BTCUSDT",
            price=close,
            quantity=quantity,
            is_maker=False,
            stop_price=stop_price,
        )
        
        if result.success:
            self.position = result.position
            self.profit_protection_active = False
            self.highest_price_since_entry = close
            self.candles_below_ema20 = 0
            return Signal(
                SignalType.BUY, 
                close, 
                quantity=quantity,
                stop_price=stop_price,
                reason=f"Entrada EMA Trend: qty={quantity}, stop={stop_price:.2f}",
                metadata={"atr": atr, "risk_amount": risk_amount}
            )
        
        return Signal(SignalType.NONE, close, reason=f"Falha na execução: {result.message}")
    
    def _manage_open_position(
        self,
        candle: Candle,
        ema_fast: float,
        atr: float,
        close: float
    ) -> Signal:
        """Gerencia posição aberta: stops, proteção de lucro, saída por mudança de cenário."""
        
        if not self.position:
            return Signal(SignalType.NONE, close)
        
        # Atualiza highest/lowest price
        if self.position.side == "long":
            self.highest_price_since_entry = max(self.highest_price_since_entry, close)
        else:
            self.lowest_price_since_entry = min(self.lowest_price_since_entry, close)
        
        # === 1. Verifica Stop Loss / Trailing Stop ===
        if self.engine.check_stop_loss(self.strategy_id, close):
            result = self.engine.execute_sell(
                strategy_id=self.strategy_id,
                symbol="BTCUSDT",
                price=close,
                close_position=True,
            )
            if result.success:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema20 = 0
                return Signal(
                    SignalType.CLOSE, 
                    close, 
                    reason="Stop loss / Trailing stop atingido",
                    metadata={"exit_price": close}
                )
        
        # === 2. Proteção de Lucro (+1R) ===
        entry_risk = abs(self.position.avg_entry_price - self.position.stop_price)
        if entry_risk > 0:
            current_r = (close - self.position.avg_entry_price) / entry_risk
            
            if current_r >= 1.0 and not self.profit_protection_active:
                # Ativa proteção de lucro
                self.profit_protection_active = True
                return Signal(
                    SignalType.UPDATE_STOP,
                    close,
                    reason=f"Proteção de lucro ativada (+{current_r:.2f}R)",
                    metadata={"r_multiple": current_r}
                )
            
            # === 3. Trailing Stop (após +1R) ===
            if self.profit_protection_active:
                trailing_distance = atr * self.atr_multiplier_trailing
                new_stop = self.highest_price_since_entry - trailing_distance
                
                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            close,
                            stop_price=new_stop,
                            reason=f"Trailing stop atualizado: {new_stop:.2f}",
                            metadata={"trailing_distance": trailing_distance}
                        )
        
        # === 4. Mudança de Cenário: 2 candles abaixo da EMA 20 ===
        if close < ema_fast:
            self.candles_below_ema20 += 1
        else:
            self.candles_below_ema20 = 0
        
        if self.candles_below_ema20 >= self.confirmation_candles:
            result = self.engine.execute_sell(
                strategy_id=self.strategy_id,
                symbol="BTCUSDT",
                price=close,
                close_position=True,
            )
            if result.success:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema20 = 0
                return Signal(
                    SignalType.CLOSE,
                    close,
                    reason=f"Mudança de cenário: {self.confirmation_candles} candles abaixo da EMA 20",
                    metadata={"exit_price": close}
                )
        
        return Signal(SignalType.NONE, close, reason="Posição aberta - monitorando")
    
    def on_price_update(self, price: float) -> Signal:
        """Verifica stop entre candles (preço em tempo real)."""
        if not self.position:
            return Signal(SignalType.NONE, price)
        
        # Verifica stop loss imediato
        if self.engine.check_stop_loss(self.strategy_id, price):
            result = self.engine.execute_sell(
                strategy_id=self.strategy_id,
                symbol="BTCUSDT",
                price=price,
                close_position=True,
            )
            if result.success:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema20 = 0
                return Signal(
                    SignalType.CLOSE,
                    price,
                    reason="Stop loss atingido (preço real)",
                    metadata={"exit_price": price}
                )
        
        # Atualiza trailing stop em tempo real se proteção ativa
        if self.profit_protection_active and self.position.side == "long":
            atr = self.indicators.atr.get_last()
            if atr:
                trailing_distance = atr * self.atr_multiplier_trailing
                self.highest_price_since_entry = max(self.highest_price_since_entry, price)
                new_stop = self.highest_price_since_entry - trailing_distance
                
                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            price,
                            stop_price=new_stop,
                            reason="Trailing stop atualizado (tempo real)",
                        )
        
        return Signal(SignalType.NONE, price)