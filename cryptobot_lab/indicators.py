"""Indicadores técnicos para estratégias."""

from collections import deque
from dataclasses import dataclass
from typing import Optional


@dataclass
class Candle:
    """Candle OHLCV."""
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class IndicatorBase:
    """Classe base para indicadores."""
    
    def __init__(self, period: int):
        self.period = period
        self.values: deque = deque(maxlen=period * 3)  # buffer extra
    
    def update(self, value: float) -> Optional[float]:
        """Atualiza indicador com novo valor. Retorna valor calculado ou None se não pronto."""
        self.values.append(value)
        if len(self.values) < self.period:
            return None
        return self._calculate()
    
    def _calculate(self) -> float:
        raise NotImplementedError
    
    def get_last(self) -> Optional[float]:
        """Retorna último valor calculado."""
        if len(self.values) >= self.period:
            return self._calculate()
        return None
    
    def is_ready(self) -> bool:
        return len(self.values) >= self.period


class EMA(IndicatorBase):
    """Exponential Moving Average."""
    
    def __init__(self, period: int):
        super().__init__(period)
        self.multiplier = 2.0 / (period + 1)
        self.current_ema: Optional[float] = None
    
    def update(self, value: float) -> Optional[float]:
        self.values.append(value)
        if self.current_ema is None:
            if len(self.values) >= self.period:
                # Primeira EMA = SMA dos primeiros 'period' valores
                self.current_ema = sum(self.values) / self.period
                return self.current_ema
            return None
        
        # EMA = (Close - EMA_prev) * multiplier + EMA_prev
        self.current_ema = (value - self.current_ema) * self.multiplier + self.current_ema
        return self.current_ema
    
    def _calculate(self) -> float:
        return self.current_ema if self.current_ema is not None else 0.0


class ATR(IndicatorBase):
    """Average True Range."""
    
    def __init__(self, period: int):
        super().__init__(period)
        self.true_ranges: deque = deque(maxlen=period)
        self.current_atr: Optional[float] = None
        self.last_close: Optional[float] = None
    
    def update(self, high: float, low: float, close: float) -> Optional[float]:
        """Atualiza ATR com high, low, close do candle."""
        if self.last_close is not None:
            tr = max(
                high - low,
                abs(high - self.last_close),
                abs(low - self.last_close)
            )
            self.true_ranges.append(tr)
            
            if self.current_atr is None:
                if len(self.true_ranges) >= self.period:
                    self.current_atr = sum(self.true_ranges) / self.period
                    self.last_close = close
                    return self.current_atr
            else:
                # Wilder's smoothing: ATR = (ATR_prev * (period-1) + TR) / period
                self.current_atr = (self.current_atr * (self.period - 1) + tr) / self.period
                self.last_close = close
                return self.current_atr
        
        self.last_close = close
        return None
    
    def _calculate(self) -> float:
        return self.current_atr if self.current_atr is not None else 0.0
    
    def get_last(self) -> Optional[float]:
        return self.current_atr


class RSI(IndicatorBase):
    """Relative Strength Index (Wilder smoothing)."""

    def __init__(self, period: int = 14):
        super().__init__(period + 1)
        self.rsi_period = period
        self.avg_gain: Optional[float] = None
        self.avg_loss: Optional[float] = None
        self.last_close: Optional[float] = None
        self.current_rsi: Optional[float] = None

    def update(self, value: float) -> Optional[float]:
        self.values.append(value)
        if self.last_close is None:
            self.last_close = value
            return None

        change = value - self.last_close
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        self.last_close = value

        if self.avg_gain is None or self.avg_loss is None:
            # Precisa de `period` variações para a média inicial.
            if len(self.values) <= self.rsi_period + 1:
                return None
            closes = list(self.values)[-(self.rsi_period + 1):]
            gains = []
            losses = []
            for prev, curr in zip(closes, closes[1:]):
                delta = curr - prev
                gains.append(max(delta, 0.0))
                losses.append(max(-delta, 0.0))
            self.avg_gain = sum(gains) / self.rsi_period
            self.avg_loss = sum(losses) / self.rsi_period
        else:
            self.avg_gain = (self.avg_gain * (self.rsi_period - 1) + gain) / self.rsi_period
            self.avg_loss = (self.avg_loss * (self.rsi_period - 1) + loss) / self.rsi_period

        if self.avg_loss == 0:
            self.current_rsi = 100.0
        else:
            rs = self.avg_gain / self.avg_loss
            self.current_rsi = 100.0 - (100.0 / (1.0 + rs))
        return self.current_rsi

    def _calculate(self) -> float:
        return self.current_rsi if self.current_rsi is not None else 0.0

    def get_last(self) -> Optional[float]:
        return self.current_rsi

    def is_ready(self) -> bool:
        return self.current_rsi is not None


class Indicators:
    """Container de indicadores para uma estratégia."""

    def __init__(
        self,
        ema_fast_period: int = 20,
        ema_slow_period: int = 50,
        atr_period: int = 14,
        rsi_period: int = 0,
        extra_ema_periods: list[int] | None = None,
    ):
        self.ema_fast = EMA(ema_fast_period)
        self.ema_slow = EMA(ema_slow_period)
        self.atr = ATR(atr_period)
        self.rsi = RSI(rsi_period) if rsi_period > 0 else None
        self.extra_emas: dict[int, EMA] = {
            int(period): EMA(int(period)) for period in (extra_ema_periods or [])
        }
        max_period = max(
            [ema_fast_period, ema_slow_period, atr_period]
            + ([rsi_period + 1] if rsi_period > 0 else [])
            + [int(p) for p in (extra_ema_periods or [])]
        )
        self.candles: deque = deque(maxlen=max_period + 20)

    def update(self, candle: Candle) -> dict:
        """Atualiza todos os indicadores com novo candle."""
        self.candles.append(candle)

        ema_fast = self.ema_fast.update(candle.close)
        ema_slow = self.ema_slow.update(candle.close)
        atr = self.atr.update(candle.high, candle.low, candle.close)
        rsi = self.rsi.update(candle.close) if self.rsi else None
        extra_emas = {
            period: ema.update(candle.close) for period, ema in self.extra_emas.items()
        }

        return {
            "ema_fast": ema_fast,
            "ema_slow": ema_slow,
            "atr": atr,
            "rsi": rsi,
            "extra_emas": extra_emas,
            "close": candle.close,
            "high": candle.high,
            "low": candle.low,
            "volume": candle.volume,
            "open": candle.open,
        }

    def is_ready(self) -> bool:
        ready = (
            self.ema_fast.is_ready()
            and self.ema_slow.is_ready()
            and self.atr.get_last() is not None
        )
        if self.rsi is not None:
            ready = ready and self.rsi.is_ready()
        if self.extra_emas:
            ready = ready and all(ema.is_ready() for ema in self.extra_emas.values())
        return ready

    def get_values(self) -> dict:
        return {
            "ema_fast": self.ema_fast.get_last(),
            "ema_slow": self.ema_slow.get_last(),
            "atr": self.atr.get_last(),
            "rsi": self.rsi.get_last() if self.rsi else None,
            "extra_emas": {
                period: ema.get_last() for period, ema in self.extra_emas.items()
            },
        }

    def get_candles(self, count: int) -> list[Candle]:
        """Retorna últimos N candles fechados."""
        return list(self.candles)[-count:] if self.candles else []