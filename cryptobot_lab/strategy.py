"""Framework de estratégias e implementação de indicadores técnicos."""
import math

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
        # Quando False, a estratégia não abre novas entradas (mas continua
        # gerenciando uma posição já aberta até ela fechar).
        self.entries_enabled: bool = True
    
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
        # Teto de exposição por operação (% do patrimônio). Evita que um stop
        # muito curto faça a estratégia comprar quase todo o saldo.
        self.max_position_pct = self.params.get("max_position_pct", 20.0)
        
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
        
        # 0. Estratégia desativada: não abre novas entradas.
        if not self.entries_enabled:
            return Signal(SignalType.NONE, close, reason="Estratégia desativada (sem novas entradas)")
        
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

        # Limita a exposição total por operação a uma fração do patrimônio.
        max_notional = wallet.total_equity * (self.max_position_pct / 100.0)
        if max_notional > 0 and quantity * close > max_notional:
            quantity = max_notional / close
        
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


class EMAShortStrategy(StrategyBase):
    """
    Estratégia: Alinhamento de Médias + Trailing Stop na Média Curta.

    Indicadores: EMA 9 (amarela), EMA 21 (rosa), EMA 50 (roxa) + Volume.

    Gatilho de Entrada:
    1. EMA 9 cruza para baixo da EMA 21 e da EMA 50.
    2. Candle vermelho fecha abaixo das três médias com volume crescente.

    Gestão Dinâmica do Lucro (Trailing Stop):
    - Stop Loss descendo colado na linha amarela (EMA 9).
    - Sai automaticamente quando candle verde gigante rompe EMA 9 para cima.
    """

    def __init__(self, database: Database, engine: ExecutionEngine):
        super().__init__("ema_short", database, engine)

        # Parâmetros padrão
        self.ema_fast_period = self.params.get("ema_fast", 9)
        self.ema_medium_period = self.params.get("ema_medium", 21)
        self.ema_slow_period = self.params.get("ema_slow", 50)
        self.volume_increase_pct = self.params.get("volume_increase_pct", 1.5)
        self.max_candles_below_ema9 = self.params.get("max_candles_below_ema9", 3)

        self.indicators = Indicators(
            ema_fast_period=self.ema_fast_period,
            ema_slow_period=self.ema_slow_period,
            atr_period=14,
        )

        # Contador de candles que fecharam abaixo da EMA 9
        self.candles_below_ema9 = 0
        # Flag para controle do trailing stop "colado" na EMA 9
        self.stop_attached_to_ema9 = False

        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""
        # Atualiza indicadores
        values = self.indicators.update(candle)

        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close, reason="Indicadores não prontos")

        ema_fast = values["ema_fast"]
        ema_medium = values["ema_medium"] if "ema_medium" in values else values["ema_slow"]
        ema_slow = values["ema_slow"]
        close = values["close"]
        volume = values["volume"]
        atr = values["atr"]

        # Se posição existir, gerencia-a
        if self.position:
            return self._manage_open_position(candle, ema_fast, ema_medium, ema_slow, atr, close, volume)

        # Nova entrada
        return self._check_entry_conditions(candle, ema_fast, ema_medium, ema_slow, close, volume, atr)

    def _check_entry_conditions(
        self,
        candle: Candle,
        ema_fast: float,
        ema_medium: float,
        ema_slow: float,
        close: float,
        volume: float,
        atr: float,
    ) -> Signal:
        """Verifica condições de entrada para nova posição."""

        # 0. Estratégia desativada
        if not self.entries_enabled:
            return Signal(SignalType.NONE, close, reason="Estratégia desativada (sem novas entradas)")

        # 1. EMA 9 cruza para baixo da EMA 21 e da EMA 50
        # Verificamos se EMA 9 está abaixo das duas médias mais lentas
        if not (ema_fast < ema_medium and ema_fast < ema_slow):
            return Signal(SignalType.NONE, close, reason="EMA 9 não está abaixo de EMA 21 e EMA 50")

        # 2. Candle vermelho fecha abaixo das três médias com volume crescente
        # Candle vermelho: close < open
        if candle.close >= candle.open:
            return Signal(SignalType.NONE, close, reason="Candle não é vermelho (close >= open)")

        # Preço fechado abaixo das três médias
        if not (close < ema_fast and close < ema_medium and close < ema_slow):
            return Signal(SignalType.NONE, close, reason="Candle não fechou abaixo das três médias")

        # Entrada confirmada - calcular posição
        wallet = self.db.load_wallet()
        risk_amount = wallet.total_equity * (self.params.get("risk_per_trade_pct", 2.0) / 100)
        stop_distance = atr * self.params.get("atr_multiplier_stop", 2.0)
        stop_price = close - stop_distance

        if stop_price <= 0:
            return Signal(SignalType.NONE, close, reason="Stop price inválido")

        risk_per_unit = close - stop_price
        if risk_per_unit <= 0:
            return Signal(SignalType.NONE, close, reason="Risco por unidade inválido")

        quantity = risk_amount / risk_per_unit

        # Limita exposição
        max_position_pct = self.params.get("max_position_pct", 15.0)
        max_notional = wallet.total_equity * (max_position_pct / 100.0)
        if max_notional > 0 and quantity * close > max_notional:
            quantity = max_notional / close

        # Arredondar quantidade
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
            self.candles_below_ema9 = 0
            self.highest_price_since_entry = close
            # O stop inicia colado na EMA 9 (abaixo do preço de entrada, mas vamos guardar o valor)
            self.stop_attached_to_ema9 = True
            return Signal(
                SignalType.BUY,
                close,
                quantity=quantity,
                stop_price=stop_price,
                reason=f"Entrada EMA Short: qty={quantity}, stop inicia na EMA 9={stop_price:.2f}",
                metadata={"atr": atr, "risk_amount": risk_amount, "ema_fast": ema_fast, "ema_medium": ema_medium, "ema_slow": ema_slow}
            )

        return Signal(SignalType.NONE, close, reason=f"Falha na execução: {result.message}")

    def _manage_open_position(
        self,
        candle: Candle,
        ema_fast: float,
        ema_medium: float,
        ema_slow: float,
        atr: float,
        close: float,
        volume: float,
    ) -> Signal:
        """Gerencia posição aberta: trailing stop colado na EMA 9, saída por rompimento."""

        if not self.position:
            return Signal(SignalType.NONE, close)

        # === 1. Trailing Stop colado na EMA 9 ===
        # O stop desce acompanhando a EMA 9
        # Se o preço estiver acima da EMA 9, movemos o stop para próximo da EMA 9
        # Se o preço rompe a EMA 9 para cima, saímos

        # Atualizar contador de candles abaixo da EMA 9
        if close < ema_fast:
            self.candles_below_ema9 += 1
        else:
            # Candle fechou acima ou na EMA 9
            if close > ema_fast:
                # Candle rompeu EMA 9 para cima - saída automática
                self.candles_below_ema9 = 0
                # Executar venda
                result = self.engine.execute_sell(
                    strategy_id=self.strategy_id,
                    symbol="BTCUSDT",
                    price=close,
                    close_position=True,
                )
                if result.success:
                    self.position = None
                    self.profit_protection_active = False
                    self.candles_below_ema9 = 0
                    self.stop_attached_to_ema9 = False
                    return Signal(
                        SignalType.CLOSE,
                        close,
                        reason="Candle verde gigante rompeu EMA 9 para cima - saída automática",
                        metadata={"exit_price": close, "ema9": ema_fast}
                    )
            else:
                # Candle tocou ou ficou perto da EMA 9, resetamos contador
                self.candles_below_ema9 = 0

        # === 2. Ajustar stop para colado na EMA 9 ===
        # Movemos o stop para abaixo da EMA 9, mas só avançamos a favor
        # A ideia é "descer" o stop acompanhando a EMA 9
        
        # Calculamos um stop "colado" na EMA 9 (um pequeno abatimento abaixo)
        ema9_stop_price = ema_fast * (1 - self.params.get("ema9_stop_buffer_pct", 0.5) / 100)
        
        # Só atualizamos o stop se for melhor (mais próximo do preço, mas ainda abaixo da EMA 9 para longa)
        # Para posição longa: queremos stop abaixo da EMA 9, mas não muito longe para não perder muito
        # Se o novo stop for maior que o atual (melhor para o trader, mais próximo do preço), atualizamos
        
        if self.position.stop_price <= 0 or ema9_stop_price < self.position.stop_price:
            # Só atualizamos se o novo stop for acima do preço atual de segurança
            # Para longo: stop deve ser abaixo do preço, mas podemos ajustar
            adjusted_stop = max(ema9_stop_price, close * 0.99)  # no mínimo 1% abaixo do preço atual
            if self.position.side == "long" and adjusted_stop < close:
                # Atualizar stop
                self.position = self.engine.update_trailing_stop(self.strategy_id, adjusted_stop)
                if self.position:
                    return Signal(
                        SignalType.UPDATE_STOP,
                        close,
                        stop_price=adjusted_stop,
                        reason=f"Stop trailing ajustado colado na EMA 9: {adjusted_stop:.2f}",
                        metadata={"ema9_stop": adjusted_stop, "buffer_pct": self.params.get("ema9_stop_buffer_pct", 0.5)}
                    )

        # === 3. Verificação de 3 candles abaixo da EMA 9 (mudança de cenário) ===
        # Se tivermos muitos candles fechando abaixo, pode ser mudança de tendência
        if self.candles_below_ema9 >= self.max_candles_below_ema9:
            result = self.engine.execute_sell(
                strategy_id=self.strategy_id,
                symbol="BTCUSDT",
                price=close,
                close_position=True,
            )
            if result.success:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema9 = 0
                self.stop_attached_to_ema9 = False
                return Signal(
                    SignalType.CLOSE,
                    close,
                    reason=f"{self.max_candles_below_ema9} candles fechados abaixo da EMA 9 - mudança de cenário",
                    metadata={"exit_price": close}
                )

        return Signal(SignalType.NONE, close, reason="Posição aberta - trailing stop na EMA 9 ativo")

    def on_price_update(self, price: float) -> Signal:
        """Verifica stop entre candles (preço em tempo real)."""
        if not self.position:
            return Signal(SignalType.NONE, price)

        # Verifica stop loss imediato baseado no stop atual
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
                self.candles_below_ema9 = 0
                self.stop_attached_to_ema9 = False
                return Signal(
                    SignalType.CLOSE,
                    price,
                    reason="Stop loss atingido (preço real)",
                    metadata={"exit_price": price}
                )

        # Em tempo real, se proteção ativa, continuamos monitorando
        # O trailing stop "colado" na EMA 9 será processado no loop principal
        # quando houver atualização de candle

        return Signal(SignalType.NONE, price)


class ExhaustionReversalStrategy(StrategyBase):
    """
    Estratégia: Caçador de Exaustão e Reversão.

    Indicadores: IFR (RSI) 14 + Volume + EMA 9 (linha amarela).

    Gatilho de Entrada (exatamente como o print 03:15):
    1. Clímax de Volume: maior barra vermelha de volume de toda a sessão no fundo,
       seguida por candle vermelho com pavio inferior longo (rejeição de queda).
    2. Confluência com IFR: IFR entra na zona de sobrevenda (abaixo de 25 ou 30) e vira para cima.
    3. Candle de Confirmação: Engolfo de Alta (candle verde gigante que engole os 3 candles
       anteriores e fecha acima da linha amarela/EMA 9). Entra no fechamento dele.

    Stop Inicial: posicionado exatamente abaixo da mínima do pavio do fundo.

    Gestão Dinâmica do Lucro (Trailing Stop):
    - Puxa stop para Zero a Zero assim que candle seguinte abrir a favor.
    - Depois usa linha amarela (EMA 9) ou Trailing Stop automático 0.8% a 1% da corretora
      para surfar o repique até a média rosa (EMA 21).
    """

    def __init__(self, database: Database, engine: ExecutionEngine):
        super().__init__("exhaustion_reversal", database, engine)

        # Parâmetros padrão
        self.rsi_period = self.params.get("rsi_period", 14)
        self.rsi_oversold = self.params.get("rsi_oversold", 25)  # Zona de sobrevenda
        self.volume_climax_threshold = self.params.get("volume_climax_threshold", 2.0)  # Multiplo da média de volume
        self.engulfing_candle_count = self.params.get("engulfing_candle_count", 3)  # Nº candles a engolir
        self.trailing_zero_zero_trigger = self.params.get("trailing_zero_zero_trigger", True)
        self.trailing_pct_after_zero_zero = self.params.get("trailing_pct_after_zero_zero", 0.009)  # 0.9%
        self.target_ema = self.params.get("target_ema", 21)  # EMA alvo (rosa = 21)

        # Inicializa indicadores
        self.indicators = Indicators(
            ema_fast_period=9,  # EMA 9 para confluência
            ema_slow_period=self.target_ema,  # EMA alvo (21 ou 50)
            atr_period=14,
            rsi_period=self.rsi_period,
        )

        # Estado de exaustão detectada
        self.exhaustion_detected = False
        # Preço do fundo (mínimo do pavio)
        self.bottom_shadow_low = 0.0
        # Flag se já aplicamos o trailing "Zero a Zero"
        self.zero_zero_applied = False
        # Contador de candles para engolfo
        self.candles_since_exhaustion = 0

        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""
        # Atualiza indicadores
        values = self.indicators.update(candle)

        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close, reason="Indicadores não prontos")

        ema_fast = values["ema_fast"]
        ema_slow = values["ema_slow"]
        rsi = values["rsi"]
        atr = values["atr"]
        close = values["close"]
        volume = values["volume"]
        high = values["high"]
        low = values["low"]
        open_price = values["open"]

        # Se posição existir, gerencia-a
        if self.position:
            return self._manage_open_position(candle, ema_fast, ema_slow, rsi, atr, close, volume, high, low, open_price)

        # Nova entrada - verificar condições de exaustão
        return self._check_exhaustion_conditions(candle, ema_fast, ema_slow, rsi, atr, close, volume, high, low, open_price)

    def _check_exhaustion_conditions(
        self,
        candle: Candle,
        ema_fast: float,
        ema_slow: float,
        rsi: float | None,
        atr: float | None,
        close: float,
        volume: float,
        high: float,
        low: float,
        open_price: float,
    ) -> Signal:
        """Verifica condições de exaustão e reversão."""

        # 0. Estratégia desativada
        if not self.entries_enabled:
            return Signal(SignalType.NONE, close, reason="Estratégia desativada (sem novas entradas)")

        # 1. Clímax de Volume: Verificar se temos o maior volume vermelho da sessão
        # Candle vermelho: close < open
        is_red = close < open_price
        lower_shadow = open_price - low if is_red else open_price - low
        body_size = abs(open_price - close)
        
        # Condição de pavio inferior longo: pavio deve ser maior que o corpo do candle
        # pavio > 2x corpo indica rejeição forte
        long_shadow_condition = lower_shadow > body_size * 2 if body_size > 0 else False

        # Volume acima do threshold (indicador de clímax)
        volume_ok = volume > self.volume_climax_threshold
        
        # IFR na zona de sobrevenda
        rsi_oversold_condition = rsi is not None and rsi < self.rsi_oversold if rsi else False

        # Exaustão detectada = todas as 3 condições conjuntas
        exhaustion_signal = long_shadow_condition and volume_ok and rsi_oversold_condition

        if not exhaustion_signal:
            return Signal(SignalType.NONE, close, reason="Aguardando clímax de volume + IFR sobrevendido + estrutura de rejeição")

        # Temos exaustão detectada pela primeira vez
        if not self.exhaustion_detected:
            self.exhaustion_detected = True
            self.bottom_shadow_low = low  # Registrar mínima do pavio para o stop inicial
            self.candles_since_exhaustion = 0
            return Signal(
                SignalType.NONE,
                close,
                reason=f"Exaustão detectada: volume={volume:.0f}, IFR={rsi:.1f} < {self.rsi_oversold}, pavio longo - aguardando engolfo de confirmação",
                metadata={"rsi": rsi, "volume": volume, "low": low, "long_shadow": lower_shadow, "body": body_size}
            )

        # Já tínhamos detectado exaustão, agora verificamos o engolfo de alta
        # Engolfo de alta: vela verde que engole o candle vermelho anterior
        # close atual > open anterior E open atual < close anterior E close atual > open (verde)
        # Como só temos o candle atual fechado, verificamos se é verde e fecha acima da EMA 9
        is_current_green = close > open_price
        
        if is_current_green and close > ema_fast:
            # Esta é a confirmação do engolfo - entrar na compra no fechamento
            self.candles_since_exhaustion = 0
            
            # Stop inicial: abaixo da mínima do pavio do fundo
            stop_price = self.bottom_shadow_low * 0.999  # Um pouco abaixo da mínima do pavio
            if stop_price <= 0:
                stop_price = low * 0.999

            # Calcular quantidade
            wallet = self.db.load_wallet()
            risk_amount = wallet.total_equity * (self.params.get("risk_per_trade_pct", 2.0) / 100)
            risk_per_unit = close - stop_price

            if risk_per_unit <= 0:
                return Signal(SignalType.NONE, close, reason="Risco por unidade inválido após exaustão")

            quantity = risk_amount / risk_per_unit

            # Limitar exposição
            max_position_pct = self.params.get("max_position_pct", 15.0)
            max_notional = wallet.total_equity * (max_position_pct / 100.0)
            if max_notional > 0 and quantity * close > max_notional:
                quantity = max_notional / close

            # Arredondar
            from decimal import Decimal
            step = Decimal("0.00001")
            qty_decimal = (Decimal(str(quantity)) // step) * step
            quantity = float(qty_decimal)

            if quantity <= 0:
                return Signal(SignalType.NONE, close, reason="Quantidade zero após exaustão")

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
                self.zero_zero_applied = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.BUY,
                    close,
                    quantity=quantity,
                    stop_price=stop_price,
                    reason=f"Entrada Exhaustion Reversal: qty={quantity}, stop={stop_price:.2f} (abaixo do pavio RSI)",
                    metadata={
                        "rsi": rsi, "volume": volume, "rsi_oversold": rsi_oversold_condition,
                        "bottom_shadow_low": self.bottom_shadow_low, "engulfing": True,
                        "ema_fast": ema_fast, "ema_slow": ema_slow
                    }
                )
            return Signal(SignalType.NONE, close, reason=f"Falha na execução: {result.message}")

        # Se não foi engolfo, apenas monitorar
        self.candles_since_exhaustion += 1
        return Signal(SignalType.NONE, close, reason="Monitorando confirmação de engolfo após exaustão")

    def _manage_open_position(
        self,
        candle: Candle,
        ema_fast: float,
        ema_slow: float,
        rsi: float | None,
        atr: float | None,
        close: float,
        volume: float,
        high: float,
        low: float,
        open_price: float,
    ) -> Signal:
        """Gerencia posição aberta: trailing stop dinâmico após reversão."""

        if not self.position:
            # Resetar estado se posição fechou
            self.exhaustion_detected = False
            self.zero_zero_applied = False
            self.candles_since_exhaustion = 0
            return Signal(SignalType.NONE, close)

        # === 1. Verificar Stop Loss / Trailing Stop inicial ===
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
                self.zero_zero_applied = False
                self.exhaustion_detected = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.CLOSE,
                    close,
                    reason="Stop loss atingido - reversão falhou",
                    metadata={"exit_price": close}
                )

        # === 2. Trailing Stop: Zero a Zero assim que candle seguinte abrir a favor ===
        # Se ainda não aplicamos o Zero a Zero, verificamos se o candle atual está a favor
        if not self.zero_zero_applied and self.position.side == "long":
            # Se o preço subiu desde a entrada, aplicar trailing para Zero a Zero (break-even)
            entry_price = self.position.avg_entry_price
            if close > entry_price:
                # Candle seguinte abriu a favor - puxar stop para Zero a Zero (preço de entrada)
                new_stop = entry_price  # Break-even
                self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                if self.position:
                    self.zero_zero_applied = True
                    return Signal(
                        SignalType.UPDATE_STOP,
                        close,
                        stop_price=new_stop,
                        reason=f"Trailing Stop Zero a Zero aplicado: stop movido para entry price {entry_price:.2f}",
                        metadata={"zero_zero": True, "entry_price": entry_price}
                    )

        # === 3. Trailing Stop Pós Zero a Zero: EMA 9 ou ATR 0.8%-1% ===
        if self.zero_zero_applied and self.position.side == "long":
            # Usar trailing stop por porcentagem (0.8% a 1%)
            atr_val = atr or self.indicators.atr.get_last()
            if atr_val:
                # Trailing stop por porcentagem do preço atual
                trailing_pct = self.params.get("trailing_pct_after_zero_zero", 0.009)  # 0.9%
                trailing_distance = max(atr_val * 2, close * trailing_pct)  # Usamos o maior de ATR*2 ou % do preço
                
                # O novo stop é: preço atual - distância do trailing
                # Queremos que o stop suba acompanhando o preço, mas não desça
                new_stop = close - trailing_distance
                
                # Só atualizamos se o novo stop for melhor (mais alto) que o atual
                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            close,
                            stop_price=new_stop,
                            reason=f"Trailing Stop ATR/porcentagem {trailing_pct*100:.1f}%: {new_stop:.2f}",
                            metadata={"trailing_pct": trailing_pct, "trailing_distance": new_stop - close, "atr": atr_val}
                        )

        # === 4. Verificar se alcançamos a EMA alvo (EMA 21 = média rosa) ===
        # Se o preço estiver próximo da EMA 21, o preço costuma descansar ali (como mostra o último candle vermelho do print)
        if ema_slow and abs(close - ema_slow) / ema_slow < 0.02:  # Dentro de 2% da EMA 21
            # Preço está "descansando" na EMA 21 - podemos registrar, mas não fechar automaticamente
            pass

        # === 5. Verificar reversão de tendência (2 candles abaixo da EMA 9) ===
        if close < ema_fast:
            # Candle abaixo da EMA 9 - pode indicar reversão de volta para queda
            pass

        return Signal(SignalType.NONE, close, reason="Posição aberta - trailing stop dinâmico ativo (Zero a Zero + EMA 9)")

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
                self.zero_zero_applied = False
                self.exhaustion_detected = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.CLOSE,
                    price,
                    reason="Stop loss atingido (preço real)",
                    metadata={"exit_price": price}
                )

        # Em tempo real, atualizar trailing stop se Zero a Zero já aplicado
        if self.zero_zero_applied and self.position.side == "long":
            atr_val = self.indicators.atr.get_last()
            if atr_val:
                trailing_pct = self.params.get("trailing_pct_after_zero_zero", 0.009)
                trailing_distance = price * trailing_pct
                new_stop = price - trailing_distance

                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            price,
                            stop_price=new_stop,
                            reason="Trailing Stop tempo real (0.8%-1%)",
                        )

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


class EMAShortStrategy(StrategyBase):
    """
    Estratégia: Alinhamento de Médias + Trailing Stop na Média Curta.

    Indicadores: EMA 9 (amarela), EMA 21 (rosa), EMA 50 (roxa) + Volume.

    Gatilho de Entrada:
    1. EMA 9 cruza para baixo da EMA 21 e da EMA 50.
    2. Candle vermelho fecha abaixo das três médias com volume crescente.

    Gestão Dinâmica do Lucro (Trailing Stop):
    - Stop Loss descendo colado na linha amarela (EMA 9).
    - Sai automaticamente quando candle verde gigante rompe EMA 9 para cima.
    """

    def __init__(self, database: Database, engine: ExecutionEngine):
        super().__init__("ema_short", database, engine)

        # Parâmetros padrão
        self.ema_fast_period = self.params.get("ema_fast", 9)
        self.ema_medium_period = self.params.get("ema_medium", 21)
        self.ema_slow_period = self.params.get("ema_slow", 50)
        self.volume_increase_pct = self.params.get("volume_increase_pct", 1.5)
        self.max_candles_below_ema9 = self.params.get("max_candles_below_ema9", 3)

        self.indicators = Indicators(
            ema_fast_period=self.ema_fast_period,
            ema_slow_period=self.ema_slow_period,
            atr_period=14,
        )

        # Contador de candles que fecharam abaixo da EMA 9
        self.candles_below_ema9 = 0
        # Flag para controle do trailing stop "colado" na EMA 9
        self.stop_attached_to_ema9 = False

        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""
        # Atualiza indicadores
        values = self.indicators.update(candle)

        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close, reason="Indicadores não prontos")

        ema_fast = values["ema_fast"]
        ema_medium = values["ema_medium"] if "ema_medium" in values else values["ema_slow"]
        ema_slow = values["ema_slow"]
        close = values["close"]
        volume = values["volume"]
        atr = values["atr"]

        # Se posição existir, gerencia-a
        if self.position:
            return self._manage_open_position(candle, ema_fast, ema_medium, ema_slow, atr, close, volume)

        # Nova entrada
        return self._check_entry_conditions(candle, ema_fast, ema_medium, ema_slow, close, volume, atr)

    def _check_entry_conditions(
        self,
        candle: Candle,
        ema_fast: float,
        ema_medium: float,
        ema_slow: float,
        close: float,
        volume: float,
        atr: float,
    ) -> Signal:
        """Verifica condições de entrada para nova posição."""

        # 0. Estratégia desativada
        if not self.entries_enabled:
            return Signal(SignalType.NONE, close, reason="Estratégia desativada (sem novas entradas)")

        # 1. EMA 9 cruza para baixo da EMA 21 e da EMA 50
        # Verificamos se EMA 9 está abaixo das duas médias mais lentas
        if not (ema_fast < ema_medium and ema_fast < ema_slow):
            return Signal(SignalType.NONE, close, reason="EMA 9 não está abaixo de EMA 21 e EMA 50")

        # 2. Candle vermelho fecha abaixo das três médias com volume crescente
        # Candle vermelho: close < open
        if candle.close >= candle.open:
            return Signal(SignalType.NONE, close, reason="Candle não é vermelho (close >= open)")

        # Preço fechado abaixo das três médias
        if not (close < ema_fast and close < ema_medium and close < ema_slow):
            return Signal(SignalType.NONE, close, reason="Candle não fechou abaixo das três médias")

        # Entrada confirmada - calcular posição
        wallet = self.db.load_wallet()
        risk_amount = wallet.total_equity * (self.params.get("risk_per_trade_pct", 2.0) / 100)
        stop_distance = atr * self.params.get("atr_multiplier_stop", 2.0)
        stop_price = close - stop_distance

        if stop_price <= 0:
            return Signal(SignalType.NONE, close, reason="Stop price inválido")

        risk_per_unit = close - stop_price
        if risk_per_unit <= 0:
            return Signal(SignalType.NONE, close, reason="Risco por unidade inválido")

        quantity = risk_amount / risk_per_unit

        # Limita exposição
        max_position_pct = self.params.get("max_position_pct", 15.0)
        max_notional = wallet.total_equity * (max_position_pct / 100.0)
        if max_notional > 0 and quantity * close > max_notional:
            quantity = max_notional / close

        # Arredondar quantidade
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
            self.candles_below_ema9 = 0
            self.highest_price_since_entry = close
            # O stop inicia colado na EMA 9 (abaixo do preço de entrada, mas vamos guardar o valor)
            self.stop_attached_to_ema9 = True
            return Signal(
                SignalType.BUY,
                close,
                quantity=quantity,
                stop_price=stop_price,
                reason=f"Entrada EMA Short: qty={quantity}, stop inicia na EMA 9={stop_price:.2f}",
                metadata={"atr": atr, "risk_amount": risk_amount, "ema_fast": ema_fast, "ema_medium": ema_medium, "ema_slow": ema_slow}
            )

        return Signal(SignalType.NONE, close, reason=f"Falha na execução: {result.message}")

    def _manage_open_position(
        self,
        candle: Candle,
        ema_fast: float,
        ema_medium: float,
        ema_slow: float,
        atr: float,
        close: float,
        volume: float,
    ) -> Signal:
        """Gerencia posição aberta: trailing stop colado na EMA 9, saída por rompimento."""

        if not self.position:
            return Signal(SignalType.NONE, close)

        # === 1. Trailing Stop colado na EMA 9 ===
        # O stop desce acompanhando a EMA 9
        # Se o preço estiver acima da EMA 9, movemos o stop para próximo da EMA 9
        # Se o preço rompe a EMA 9 para cima, saímos

        # Atualizar contador de candles abaixo da EMA 9
        if close < ema_fast:
            self.candles_below_ema9 += 1
        else:
            # Candle fechou acima ou na EMA 9
            if close > ema_fast:
                # Candle rompeu EMA 9 para cima - saída automática
                self.candles_below_ema9 = 0
                # Executar venda
                result = self.engine.execute_sell(
                    strategy_id=self.strategy_id,
                    symbol="BTCUSDT",
                    price=close,
                    close_position=True,
                )
                if result.success:
                    self.position = None
                    self.profit_protection_active = False
                    self.candles_below_ema9 = 0
                    self.stop_attached_to_ema9 = False
                    return Signal(
                        SignalType.CLOSE,
                        close,
                        reason="Candle verde gigante rompeu EMA 9 para cima - saída automática",
                        metadata={"exit_price": close, "ema9": ema_fast}
                    )
            else:
                # Candle tocou ou ficou perto da EMA 9, resetamos contador
                self.candles_below_ema9 = 0

        # === 2. Ajustar stop para colado na EMA 9 ===
        # Movemos o stop para abaixo da EMA 9, mas só avançamos a favor
        # A ideia é "descer" o stop acompanhando a EMA 9
        
        # Calculamos um stop "colado" na EMA 9 (um pequeno abatimento abaixo)
        ema9_stop_price = ema_fast * (1 - self.params.get("ema9_stop_buffer_pct", 0.5) / 100)
        
        # Só atualizamos o stop se for melhor (mais próximo do preço, mas ainda abaixo da EMA 9 para longa)
        # Para posição longa: queremos stop abaixo da EMA 9, mas não muito longe para não perder muito
        # Se o novo stop for maior que o atual (melhor para o trader, mais próximo do preço), atualizamos
        
        if self.position.stop_price <= 0 or ema9_stop_price < self.position.stop_price:
            # Só atualizamos se o novo stop for acima do preço atual de segurança
            # Para longo: stop deve ser abaixo do preço, mas podemos ajustar
            adjusted_stop = max(ema9_stop_price, close * 0.99)  # no mínimo 1% abaixo do preço atual
            if self.position.side == "long" and adjusted_stop < close:
                # Atualizar stop
                self.position = self.engine.update_trailing_stop(self.strategy_id, adjusted_stop)
                if self.position:
                    return Signal(
                        SignalType.UPDATE_STOP,
                        close,
                        stop_price=adjusted_stop,
                        reason=f"Stop trailing ajustado colado na EMA 9: {adjusted_stop:.2f}",
                        metadata={"ema9_stop": adjusted_stop, "buffer_pct": self.params.get("ema9_stop_buffer_pct", 0.5)}
                    )

        # === 3. Verificação de 3 candles abaixo da EMA 9 (mudança de cenário) ===
        # Se tivermos muitos candles fechando abaixo, pode ser mudança de tendência
        if self.candles_below_ema9 >= self.max_candles_below_ema9:
            result = self.engine.execute_sell(
                strategy_id=self.strategy_id,
                symbol="BTCUSDT",
                price=close,
                close_position=True,
            )
            if result.success:
                self.position = None
                self.profit_protection_active = False
                self.candles_below_ema9 = 0
                self.stop_attached_to_ema9 = False
                return Signal(
                    SignalType.CLOSE,
                    close,
                    reason=f"{self.max_candles_below_ema9} candles fechados abaixo da EMA 9 - mudança de cenário",
                    metadata={"exit_price": close}
                )

        return Signal(SignalType.NONE, close, reason="Posição aberta - trailing stop na EMA 9 ativo")

    def on_price_update(self, price: float) -> Signal:
        """Verifica stop entre candles (preço em tempo real)."""
        if not self.position:
            return Signal(SignalType.NONE, price)

        # Verifica stop loss imediato baseado no stop atual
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
                self.candles_below_ema9 = 0
                self.stop_attached_to_ema9 = False
                return Signal(
                    SignalType.CLOSE,
                    price,
                    reason="Stop loss atingido (preço real)",
                    metadata={"exit_price": price}
                )

        # Em tempo real, se proteção ativa, continuamos monitorando
        # O trailing stop "colado" na EMA 9 será processado no loop principal
        # quando houver atualização de candle

        return Signal(SignalType.NONE, price)


class ExhaustionReversalStrategy(StrategyBase):
    """
    Estratégia: Caçador de Exaustão e Reversão.

    Indicadores: IFR (RSI) 14 + Volume + EMA 9 (linha amarela).

    Gatilho de Entrada (exatamente como o print 03:15):
    1. Clímax de Volume: maior barra vermelha de volume de toda a sessão no fundo,
       seguida por candle vermelho com pavio inferior longo (rejeição de queda).
    2. Confluência com IFR: IFR entra na zona de sobrevenda (abaixo de 25 ou 30) e vira para cima.
    3. Candle de Confirmação: Engolfo de Alta (candle verde gigante que engole os 3 candles
       anteriores e fecha acima da linha amarela/EMA 9). Entra no fechamento dele.

    Stop Inicial: posicionado exatamente abaixo da mínima do pavio do fundo.

    Gestão Dinâmica do Lucro (Trailing Stop):
    - Puxa stop para Zero a Zero assim que candle seguinte abrir a favor.
    - Depois usa linha amarela (EMA 9) ou Trailing Stop automático 0.8% a 1% da corretora
      para surfar o repique até a média rosa (EMA 21).
    """

    def __init__(self, database: Database, engine: ExecutionEngine):
        super().__init__("exhaustion_reversal", database, engine)

        # Parâmetros padrão
        self.rsi_period = self.params.get("rsi_period", 14)
        self.rsi_oversold = self.params.get("rsi_oversold", 25)  # Zona de sobrevenda
        self.volume_climax_threshold = self.params.get("volume_climax_threshold", 2.0)  # Multiplo da média de volume
        self.engulfing_candle_count = self.params.get("engulfing_candle_count", 3)  # Nº candles a engolir
        self.trailing_zero_zero_trigger = self.params.get("trailing_zero_zero_trigger", True)
        self.trailing_pct_after_zero_zero = self.params.get("trailing_pct_after_zero_zero", 0.009)  # 0.9%
        self.target_ema = self.params.get("target_ema", 21)  # EMA alvo (rosa = 21)

        # Inicializa indicadores
        self.indicators = Indicators(
            ema_fast_period=9,  # EMA 9 para confluência
            ema_slow_period=self.target_ema,  # EMA alvo (21 ou 50)
            atr_period=14,
            rsi_period=self.rsi_period,
        )

        # Estado de exaustão detectada
        self.exhaustion_detected = False
        # Preço do fundo (mínimo do pavio)
        self.bottom_shadow_low = 0.0
        # Flag se já aplicamos o trailing "Zero a Zero"
        self.zero_zero_applied = False
        # Contador de candles para engolfo
        self.candles_since_exhaustion = 0

        self.load_state()

    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""
        # Atualiza indicadores
        values = self.indicators.update(candle)

        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close, reason="Indicadores não prontos")

        ema_fast = values["ema_fast"]
        ema_slow = values["ema_slow"]
        rsi = values["rsi"]
        atr = values["atr"]
        close = values["close"]
        volume = values["volume"]
        high = values["high"]
        low = values["low"]
        open_price = values["open"]

        # Se posição existir, gerencia-a
        if self.position:
            return self._manage_open_position(candle, ema_fast, ema_slow, rsi, atr, close, volume, high, low, open_price)

        # Nova entrada - verificar condições de exaustão
        return self._check_exhaustion_conditions(candle, ema_fast, ema_slow, rsi, atr, close, volume, high, low, open_price)

    def _check_exhaustion_conditions(
        self,
        candle: Candle,
        ema_fast: float,
        ema_slow: float,
        rsi: float | None,
        atr: float | None,
        close: float,
        volume: float,
        high: float,
        low: float,
        open_price: float,
    ) -> Signal:
        """Verifica condições de exaustão e reversão."""

        # 0. Estratégia desativada
        if not self.entries_enabled:
            return Signal(SignalType.NONE, close, reason="Estratégia desativada (sem novas entradas)")

        # 1. Clímax de Volume: Verificar se temos o maior volume vermelho da sessão
        # Candle vermelho: close < open
        is_red = close < open_price
        lower_shadow = open_price - low if is_red else open_price - low
        body_size = abs(open_price - close)
        
        # Condição de pavio inferior longo: pavio deve ser maior que o corpo do candle
        # pavio > 2x corpo indica rejeição forte
        long_shadow_condition = lower_shadow > body_size * 2 if body_size > 0 else False

        # Volume acima do threshold (indicador de clímax)
        volume_ok = volume > self.volume_climax_threshold
        
        # IFR na zona de sobrevenda
        rsi_oversold_condition = rsi is not None and rsi < self.rsi_oversold if rsi else False

        # Exaustão detectada = todas as 3 condições conjuntas
        exhaustion_signal = long_shadow_condition and volume_ok and rsi_oversold_condition

        if not exhaustion_signal:
            return Signal(SignalType.NONE, close, reason="Aguardando clímax de volume + IFR sobrevendido + estrutura de rejeição")

        # Temos exaustão detectada pela primeira vez
        if not self.exhaustion_detected:
            self.exhaustion_detected = True
            self.bottom_shadow_low = low  # Registrar mínima do pavio para o stop inicial
            self.candles_since_exhaustion = 0
            return Signal(
                SignalType.NONE,
                close,
                reason=f"Exaustão detectada: volume={volume:.0f}, IFR={rsi:.1f} < {self.rsi_oversold}, pavio longo - aguardando engolfo de confirmação",
                metadata={"rsi": rsi, "volume": volume, "low": low, "long_shadow": lower_shadow, "body": body_size}
            )

        # Já tínhamos detectado exaustão, agora verificamos o engolfo de alta
        # Engolfo de alta: vela verde que engole o candle vermelho anterior
        # close atual > open anterior E open atual < close anterior E close atual > open (verde)
        # Como só temos o candle atual fechado, verificamos se é verde e fecha acima da EMA 9
        is_current_green = close > open_price
        
        if is_current_green and close > ema_fast:
            # Esta é a confirmação do engolfo - entrar na compra no fechamento
            self.candles_since_exhaustion = 0
            
            # Stop inicial: abaixo da mínima do pavio do fundo
            stop_price = self.bottom_shadow_low * 0.999  # Um pouco abaixo da mínima do pavio
            if stop_price <= 0:
                stop_price = low * 0.999

            # Calcular quantidade
            wallet = self.db.load_wallet()
            risk_amount = wallet.total_equity * (self.params.get("risk_per_trade_pct", 2.0) / 100)
            risk_per_unit = close - stop_price

            if risk_per_unit <= 0:
                return Signal(SignalType.NONE, close, reason="Risco por unidade inválido após exaustão")

            quantity = risk_amount / risk_per_unit

            # Limitar exposição
            max_position_pct = self.params.get("max_position_pct", 15.0)
            max_notional = wallet.total_equity * (max_position_pct / 100.0)
            if max_notional > 0 and quantity * close > max_notional:
                quantity = max_notional / close

            # Arredondar
            from decimal import Decimal
            step = Decimal("0.00001")
            qty_decimal = (Decimal(str(quantity)) // step) * step
            quantity = float(qty_decimal)

            if quantity <= 0:
                return Signal(SignalType.NONE, close, reason="Quantidade zero após exaustão")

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
                self.zero_zero_applied = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.BUY,
                    close,
                    quantity=quantity,
                    stop_price=stop_price,
                    reason=f"Entrada Exhaustion Reversal: qty={quantity}, stop={stop_price:.2f} (abaixo do pavio RSI)",
                    metadata={
                        "rsi": rsi, "volume": volume, "rsi_oversold": rsi_oversold_condition,
                        "bottom_shadow_low": self.bottom_shadow_low, "engulfing": True,
                        "ema_fast": ema_fast, "ema_slow": ema_slow
                    }
                )
            return Signal(SignalType.NONE, close, reason=f"Falha na execução: {result.message}")

        # Se não foi engolfo, apenas monitorar
        self.candles_since_exhaustion += 1
        return Signal(SignalType.NONE, close, reason="Monitorando confirmação de engolfo após exaustão")

    def _manage_open_position(
        self,
        candle: Candle,
        ema_fast: float,
        ema_slow: float,
        rsi: float | None,
        atr: float | None,
        close: float,
        volume: float,
        high: float,
        low: float,
        open_price: float,
    ) -> Signal:
        """Gerencia posição aberta: trailing stop dinâmico após reversão."""

        if not self.position:
            # Resetar estado se posição fechou
            self.exhaustion_detected = False
            self.zero_zero_applied = False
            self.candles_since_exhaustion = 0
            return Signal(SignalType.NONE, close)

        # === 1. Verificar Stop Loss / Trailing Stop inicial ===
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
                self.zero_zero_applied = False
                self.exhaustion_detected = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.CLOSE,
                    close,
                    reason="Stop loss atingido - reversão falhou",
                    metadata={"exit_price": close}
                )

        # === 2. Trailing Stop: Zero a Zero assim que candle seguinte abrir a favor ===
        # Se ainda não aplicamos o Zero a Zero, verificamos se o candle atual está a favor
        if not self.zero_zero_applied and self.position.side == "long":
            # Se o preço subiu desde a entrada, aplicar trailing para Zero a Zero (break-even)
            entry_price = self.position.avg_entry_price
            if close > entry_price:
                # Candle seguinte abriu a favor - puxar stop para Zero a Zero (preço de entrada)
                new_stop = entry_price  # Break-even
                self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                if self.position:
                    self.zero_zero_applied = True
                    return Signal(
                        SignalType.UPDATE_STOP,
                        close,
                        stop_price=new_stop,
                        reason=f"Trailing Stop Zero a Zero aplicado: stop movido para entry price {entry_price:.2f}",
                        metadata={"zero_zero": True, "entry_price": entry_price}
                    )

        # === 3. Trailing Stop Pós Zero a Zero: EMA 9 ou ATR 0.8%-1% ===
        if self.zero_zero_applied and self.position.side == "long":
            # Usar trailing stop por porcentagem (0.8% a 1%)
            atr_val = atr or self.indicators.atr.get_last()
            if atr_val:
                # Trailing stop por porcentagem do preço atual
                trailing_pct = self.params.get("trailing_pct_after_zero_zero", 0.009)  # 0.9%
                trailing_distance = max(atr_val * 2, close * trailing_pct)  # Usamos o maior de ATR*2 ou % do preço
                
                # O novo stop é: preço atual - distância do trailing
                # Queremos que o stop suba acompanhando o preço, mas não desça
                new_stop = close - trailing_distance
                
                # Só atualizamos se o novo stop for melhor (mais alto) que o atual
                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            close,
                            stop_price=new_stop,
                            reason=f"Trailing Stop ATR/porcentagem {trailing_pct*100:.1f}%: {new_stop:.2f}",
                            metadata={"trailing_pct": trailing_pct, "trailing_distance": new_stop - close, "atr": atr_val}
                        )

        # === 4. Verificar se alcançamos a EMA alvo (EMA 21 = média rosa) ===
        # Se o preço estiver próximo da EMA 21, o preço costuma descansar ali (como mostra o último candle vermelho do print)
        if ema_slow and abs(close - ema_slow) / ema_slow < 0.02:  # Dentro de 2% da EMA 21
            # Preço está "descansando" na EMA 21 - podemos registrar, mas não fechar automaticamente
            pass

        # === 5. Verificar reversão de tendência (2 candles abaixo da EMA 9) ===
        if close < ema_fast:
            # Candle abaixo da EMA 9 - pode indicar reversão de volta para queda
            pass

        return Signal(SignalType.NONE, close, reason="Posição aberta - trailing stop dinâmico ativo (Zero a Zero + EMA 9)")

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
                self.zero_zero_applied = False
                self.exhaustion_detected = False
                self.candles_since_exhaustion = 0
                return Signal(
                    SignalType.CLOSE,
                    price,
                    reason="Stop loss atingido (preço real)",
                    metadata={"exit_price": price}
                )

        # Em tempo real, atualizar trailing stop se Zero a Zero já aplicado
        if self.zero_zero_applied and self.position.side == "long":
            atr_val = self.indicators.atr.get_last()
            if atr_val:
                trailing_pct = self.params.get("trailing_pct_after_zero_zero", 0.009)
                trailing_distance = price * trailing_pct
                new_stop = price - trailing_distance

                if new_stop > self.position.stop_price:
                    self.position = self.engine.update_trailing_stop(self.strategy_id, new_stop)
                    if self.position:
                        return Signal(
                            SignalType.UPDATE_STOP,
                            price,
                            stop_price=new_stop,
                            reason="Trailing Stop tempo real (0.8%-1%)",
                        )

        return Signal(SignalType.NONE, price)