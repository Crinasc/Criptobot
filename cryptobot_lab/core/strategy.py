"""Framework de estratégias, sinais e registro de estratégias suportadas.

Regra do projeto: nenhuma entrada sem stop. O stop é gravado na posição e
executado pelo motor a cada ciclo de preço (inclusive entre candles).
"""

import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Optional

from cryptobot_lab.data.database import Database, Position
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle, Indicators

logger = logging.getLogger(__name__)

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

    # Timeframe superior usado como filtro de direção (vazio = não usa).
    higher_timeframe = ""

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
        # Último stop executado, usado para confirmar uma reversão próxima.
        self._stop_out_ts = 0
        self._stop_out_side = ""
        # Último candle do timeframe superior já processado.
        self._htf_last_ts = 0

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

    def notify_stop_out(self, side: str, timestamp: int = 0) -> None:
        """Registra que o stop encerrou a posição, habilitando reversão confirmada."""
        self._stop_out_side = side
        self._stop_out_ts = timestamp or int(time.time() * 1000)

    def confirm_entry(self, position: Position) -> None:
        """Registra que a decisão de entrada foi executada pelo motor.

        O motor (``BackgroundEngine``) chama este método quando o
        executor confirma a entrada (Lote 8): a estratégia volta a saber
        que tem posição aberta e limpa o registro de stop anterior, como
        fazia quando executava a ordem ela mesma. Quando o resultado é
        um fechamento (Lote 9: CLOSE sem inversão), a posição recebida
        está fechada e a estratégia passa a não ter posição.
        """
        if position.status == "closed":
            self.position = None
        else:
            self.position = position
        self._stop_out_side = ""

    # ---------- risco ----------
    def _trading_equity(self) -> float:
        wallet = self.db.load_wallet()
        return max(0.0, wallet.available_balance + wallet.invested_capital)

    def _sized_quantity(
        self, entry_price: float, stop_price: float, side: str = "long"
    ) -> float:
        """Quantidade por risco (%), limitada por max_position_pct e saldo livre."""
        if entry_price <= 0 or stop_price <= 0:
            return 0.0
        if side == "long" and stop_price >= entry_price:
            return 0.0
        if side == "short" and stop_price <= entry_price:
            return 0.0
        stop_distance = abs(entry_price - stop_price)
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

    def on_higher_timeframe_candle(self, candle: Candle) -> None:
        """Recebe candle fechado do timeframe superior (filtro de direção)."""
        return None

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

    def _trail_stop_short(
        self, close: float, atr: Optional[float], multiplier: float
    ) -> bool:
        """Desce o stop de um short por ATR, sem colocá-lo no preço atual ou abaixo."""
        if (
            self.position is None
            or not atr
            or atr <= 0
            or multiplier <= 0
            or close <= 0
        ):
            return False
        new_stop = close + atr * multiplier
        if self.position.stop_price > new_stop > close:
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
            # Lote 8: a estratégia só DECIDE. Quem executa é o motor
            # (porteiro autoriza, executor envia); nada é enviado daqui.
            return Signal(
                SignalType.BUY,
                candle.close,
                qty,
                stop,
                "EMA rápida acima da lenta com volume acima da média",
            )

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
            # Lote 8: a estratégia só DECIDE. Quem executa é o motor
            # (porteiro autoriza, executor envia); nada é enviado daqui.
            return Signal(
                SignalType.BUY,
                candle.close,
                qty,
                stop,
                "SuperTrend de alta com MACD positivo",
            )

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
            # Lote 8: a estratégia só DECIDE. Quem executa é o motor
            # (porteiro autoriza, executor envia); nada é enviado daqui.
            return Signal(
                SignalType.BUY,
                candle.close,
                qty,
                stop,
                "rompimento do canal Donchian",
            )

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


class TrendTrailStrategy(StrategyBase):
    """Trend following 5m com trailing ATR e reversão confirmada após stop.

    Entrada normal: tendência (EMA + ADX/DI) alinhada a um rompimento Donchian.
    Reversão: depois de um stop, aceita a direção oposta se a tendência virar e
    o candle confirmar, dentro de uma janela de poucos candles.
    Saída por virada (Lote 9): com posição aberta, se o 15m e o 5m virarem
    para o lado contrário e o candle de 5m confirmar, emite CLOSE — fecha
    a posição (com lucro ou prejuízo) e inverte se a entrada permitir.
    """

    def __init__(
        self,
        database: Database,
        engine: ExecutionEngine,
        strategy_id: str = "trend_trail",
    ):
        super().__init__(strategy_id, database, engine)
        self.higher_timeframe = str(self.params.get("higher_timeframe") or "15m")
        self.indicators = Indicators(
            ema_fast_period=self._int("ema_fast", 21),
            ema_slow_period=self._int("ema_slow", 55),
            atr_period=self._int("atr_period", 14),
            adx_period=self._int("adx_period", 14),
            donchian_period=self._int("donchian_period", 20),
        )
        # Indicadores do timeframe superior: só direção, sem gatilho de entrada.
        self.htf_indicators = Indicators(
            ema_fast_period=self._int("htf_ema_fast", 21),
            ema_slow_period=self._int("htf_ema_slow", 55),
            adx_period=self._int("htf_adx_period", 14),
        )
        self._htf_trend = ""
        # Timestamp (ms) do candle do timeframe superior que definiu a
        # direção atual (NF5). Sem ele a direção valeria para sempre se o
        # feed de 15m falhasse — usa-se o relógio do candle, não o de
        # parede, para não misturar bases de tempo.
        self._htf_trend_ts = 0
        self.load_state()

    def _htf_direction(self) -> str:
        adx = self.htf_indicators.adx
        adx_value = adx.get_last() if adx is not None else None
        ema_fast = (
            self.htf_indicators.ema_fast.get_last()
            if self.htf_indicators.ema_fast
            else None
        )
        ema_slow = (
            self.htf_indicators.ema_slow.get_last()
            if self.htf_indicators.ema_slow
            else None
        )
        if (
            adx is None
            or adx_value is None
            or adx.plus_di is None
            or adx.minus_di is None
            or ema_fast is None
            or ema_slow is None
        ):
            return ""
        threshold = self._num("htf_adx_threshold", 20.0)
        if adx_value < threshold:
            return ""
        if ema_fast > ema_slow and adx.plus_di > adx.minus_di:
            return "long"
        if ema_fast < ema_slow and adx.minus_di > adx.plus_di:
            return "short"
        return ""

    def on_higher_timeframe_candle(self, candle: Candle) -> None:
        self.htf_indicators.update(candle)
        if self.htf_indicators.is_ready():
            self._htf_trend = self._htf_direction()
            self._htf_trend_ts = candle.timestamp

    def _htf_timeframe_ms(self) -> int:
        """Duração de um candle do timeframe superior, em milissegundos."""
        value = (self.higher_timeframe or "15m").strip().lower()
        try:
            if value.endswith("m"):
                return int(value[:-1]) * 60_000
            if value.endswith("h"):
                return int(value[:-1]) * 3_600_000
            if value.endswith("d"):
                return int(value[:-1]) * 86_400_000
        except ValueError:
            pass
        return 15 * 60_000

    def _expire_stale_htf_trend(self, now_ts: int) -> None:
        """Zera a direção do 15m após 2 candles sem atualização (NF5).

        Sem candle novo do timeframe superior, a direção antiga não vale
        mais: é zerada com log de aviso e as entradas ficam bloqueadas
        (a entrada exige direção "long"/"short"). A direção só volta com
        um candle novo do 15m.
        """
        if not self._htf_trend or not self._htf_trend_ts:
            return
        ttl_ms = 2 * self._htf_timeframe_ms()
        if now_ts - self._htf_trend_ts < ttl_ms:
            return
        logger.warning(
            "Direção do %s (%s) expirada: %d min sem candle novo; "
            "novas entradas bloqueadas até o próximo candle de %s.",
            self.higher_timeframe,
            self._htf_trend,
            (now_ts - self._htf_trend_ts) // 60_000,
            self.higher_timeframe,
        )
        self._htf_trend = ""

    def _trend(self) -> tuple[bool, bool]:
        adx = self.indicators.adx
        adx_value = adx.get_last() if adx is not None else None
        if adx is None or adx_value is None or adx.plus_di is None or adx.minus_di is None:
            return False, False
        ema_fast = self.indicators.ema_fast.get_last() if self.indicators.ema_fast else None
        ema_slow = self.indicators.ema_slow.get_last() if self.indicators.ema_slow else None
        if ema_fast is None or ema_slow is None:
            return False, False
        threshold = self._num("adx_threshold", 20.0)
        strong = adx_value >= threshold
        long_trend = strong and ema_fast > ema_slow and adx.plus_di > adx.minus_di
        short_trend = strong and ema_fast < ema_slow and adx.minus_di > adx.plus_di
        return long_trend, short_trend

    def _confirmation_candle(self, candle: Candle, side: str) -> bool:
        """Candle de confirmação da direção ``side`` no 5m.

        É o mesmo critério que a reversão pós-stop já usava: o candle
        fecha a favor da direção nova (acima da abertura e acima da EMA
        rápida, para long; abaixo das duas, para short). A virada só
        vale com o candle fechado — um pavio no meio do candle não
        confirma nada.
        """
        ema_fast = self.indicators.ema_fast.get_last() if self.indicators.ema_fast else None
        if ema_fast is None:
            return False
        if side == "long":
            return candle.close > candle.open and candle.close > ema_fast
        return candle.close < candle.open and candle.close < ema_fast

    def _reversal_confirmed(self, candle: Candle, side: str) -> bool:
        if self._stop_out_side not in ("long", "short") or self._stop_out_side == side:
            return False
        window = self._int("reverse_confirm_candles", 3)
        if window <= 0:
            return False
        if self._stop_out_ts and candle.timestamp > self._stop_out_ts:
            elapsed_candles = (candle.timestamp - self._stop_out_ts) / 300_000
            if elapsed_candles > window:
                self._stop_out_side = ""
                return False
        return self._confirmation_candle(candle, side)

    def _close_on_reversal(self, candle: Candle) -> str:
        """Devolve o lado da inversão quando a virada é confirmada.

        Critério do CLOSE (Lote 9 — Decisão 1), o mesmo da reversão de
        entrada, sem inventar indicador novo: a direção do 15m virou
        para o lado contrário ao da posição aberta, a tendência do 5m
        também virou para esse lado e o candle de 5m que acabou de
        fechar confirma a direção nova (``_confirmation_candle``).
        Sem stop anterior: a posição ainda está aberta, então não há
        janela de reversão pós-stop — a confirmação é a virada dos dois
        timeframes mais o candle de confirmação. Devolve "" quando a
        virada não está confirmada (posição continua, só com trailing).
        """
        if self.position is None:
            return ""
        reverse_side = "short" if self.position.side == "long" else "long"
        if self._htf_trend != reverse_side:
            return ""
        long_trend, short_trend = self._trend()
        if reverse_side == "long" and not long_trend:
            return ""
        if reverse_side == "short" and not short_trend:
            return ""
        if not self._confirmation_candle(candle, reverse_side):
            return ""
        return reverse_side

    def _enter(self, candle: Candle, side: str, atr: float, reason: str) -> Signal:
        multiplier = self._num("atr_multiplier_stop", 2.0)
        stop = (
            candle.close - atr * multiplier
            if side == "long"
            else candle.close + atr * multiplier
        )
        qty = self._sized_quantity(candle.close, stop, side=side)
        if qty <= 0:
            return Signal(SignalType.NONE, candle.close, reason="tamanho zero")
        # Lote 8: a estratégia só DECIDE (compra/venda com quantidade e
        # stop). Quem executa é o motor: o porteiro autoriza ou trava e o
        # executor envia e confere. Nada é enviado daqui.
        signal_type = SignalType.BUY if side == "long" else SignalType.SELL
        return Signal(signal_type, candle.close, qty, stop, reason)

    def on_candle_closed(self, candle: Candle) -> Signal:
        # A direção do 15m expira antes de qualquer decisão de entrada.
        self._expire_stale_htf_trend(candle.timestamp)
        vals = self.indicators.update(candle)
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close)

        self._sync_position(candle)
        atr = vals.get("atr") or 0.0
        if self.position:
            # CLOSE (Lote 9 — Decisão 1): virada confirmada fecha a
            # posição, com lucro ou com prejuízo (a tese da operação
            # morreu: segurar esperando o stop sairia mais caro). A
            # entrada da inversão vai junto no sinal, em metadata, para
            # o motor executar depois de fechar — e ela passa pelo
            # porteiro normalmente, podendo ser travada pela regra do
            # dia. Sem inversão viável (ex.: tamanho zero), fecha só.
            reverse_side = self._close_on_reversal(candle)
            if reverse_side:
                reverse = self._enter(
                    candle,
                    reverse_side,
                    atr,
                    "virada confirmada: fechando e invertendo para "
                    + ("compra" if reverse_side == "long" else "venda"),
                )
                metadata: dict = {
                    "reverse_side": reverse_side,
                    "reverse_reason": (
                        "virada confirmada no 15m e no 5m com candle de "
                        "confirmação"
                    ),
                }
                if reverse.type is not SignalType.NONE and self._entry_gate():
                    metadata["reverse_quantity"] = reverse.quantity
                    metadata["reverse_stop_price"] = reverse.stop_price
                return Signal(
                    SignalType.CLOSE,
                    candle.close,
                    reason=(
                        "virada confirmada: 15m e 5m viraram para "
                        + ("baixa" if reverse_side == "short" else "alta")
                        + " — fechando a posição"
                    ),
                    metadata=metadata,
                )
            if self.position.side == "long":
                self._trail_stop(
                    candle.close,
                    atr,
                    self._num("trailing_atr_multiplier", 1.5),
                )
            else:
                self._trail_stop_short(
                    candle.close,
                    atr,
                    self._num("trailing_atr_multiplier", 1.5),
                )
            return Signal(SignalType.NONE, candle.close, reason="posicao aberta")

        if not self._can_enter(candle.timestamp) or atr <= 0:
            return Signal(SignalType.NONE, candle.close)

        long_trend, short_trend = self._trend()
        upper = vals.get("donchian_prev_upper")
        lower = vals.get("donchian_prev_lower")
        breakout_long = upper is not None and candle.close > upper
        breakout_short = lower is not None and candle.close < lower
        htf = self._htf_trend

        # O 15 min manda na direção; o 5 min só pode operar a favor dele.
        if htf == "long" and long_trend and (
            breakout_long or self._reversal_confirmed(candle, "long")
        ):
            return self._enter(
                candle, "long", atr, "tendencia 15m de alta confirmada no 5m"
            )
        if htf == "short" and short_trend and (
            breakout_short or self._reversal_confirmed(candle, "short")
        ):
            return self._enter(
                candle, "short", atr, "tendencia 15m de baixa confirmada no 5m"
            )
        return Signal(SignalType.NONE, candle.close)

    def on_price_update(self, price: float) -> Signal:
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position is None:
            return Signal(SignalType.NONE, price)
        atr = self.indicators.atr.get_last() if self.indicators.atr else None
        multiplier = self._num("trailing_atr_multiplier", 1.5)
        updated = (
            self._trail_stop(price, atr, multiplier)
            if self.position.side == "long"
            else self._trail_stop_short(price, atr, multiplier)
        )
        if updated:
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
    "trend_trail": TrendTrailStrategy,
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
