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

    def get_last(self) -> Optional[float]:
        return self.current_ema

    def is_ready(self) -> bool:
        return self.current_ema is not None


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

    def is_ready(self) -> bool:
        return self.current_atr is not None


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


class ADX(IndicatorBase):
    """Average Directional Index."""

    def __init__(self, period: int = 14):
        super().__init__(period + 3)
        self.period = period
        self.plus_dm: deque = deque(maxlen=period)
        self.minus_dm: deque = deque(maxlen=period)
        self.true_ranges: deque = deque(maxlen=period)
        self.plus_di: Optional[float] = None
        self.minus_di: Optional[float] = None
        self.current_adx: Optional[float] = None
        self.dx_values: deque = deque(maxlen=period)
        self.smoothed_tr: Optional[float] = None
        self.smoothed_plus_dm: Optional[float] = None
        self.smoothed_minus_dm: Optional[float] = None
        self.last_high: Optional[float] = None
        self.last_low: Optional[float] = None
        self.last_close: Optional[float] = None

    def update(self, high: float, low: float, close: float) -> Optional[float]:
        """Atualiza ADX com high, low, close do candle."""
        if (
            self.last_high is None
            or self.last_low is None
            or self.last_close is None
        ):
            self.last_high = high
            self.last_low = low
            self.last_close = close
            self.values.append(close)
            return None

        # Cada candle usa exclusivamente o candle anterior para o movimento
        # direcional e o fechamento anterior para o True Range.
        up_move = high - self.last_high
        down_move = self.last_low - low

        plus_dm_val = 0.0
        minus_dm_val = 0.0

        if up_move > down_move and up_move > 0:
            plus_dm_val = up_move
        elif down_move > up_move and down_move > 0:
            minus_dm_val = down_move

        true_range = max(
            high - low,
            abs(high - self.last_close),
            abs(low - self.last_close),
        )
        self.plus_dm.append(plus_dm_val)
        self.minus_dm.append(minus_dm_val)
        self.true_ranges.append(true_range)
        self.values.append(close)

        # Atualize o estado da vela anterior antes de qualquer retorno por
        # aquecimento; mantê-lo congelado distorce todos os DM seguintes.
        self.last_high = high
        self.last_low = low
        self.last_close = close

        if self.smoothed_tr is None:
            if len(self.true_ranges) < self.period:
                return None
            self.smoothed_tr = sum(self.true_ranges)
            self.smoothed_plus_dm = sum(self.plus_dm)
            self.smoothed_minus_dm = sum(self.minus_dm)
        else:
            self.smoothed_tr = (
                self.smoothed_tr - self.smoothed_tr / self.period + true_range
            )
            self.smoothed_plus_dm = (
                self.smoothed_plus_dm
                - self.smoothed_plus_dm / self.period
                + plus_dm_val
            )
            self.smoothed_minus_dm = (
                self.smoothed_minus_dm
                - self.smoothed_minus_dm / self.period
                + minus_dm_val
            )

        tr = self.smoothed_tr
        self.plus_di = (
            self.smoothed_plus_dm / tr * 100.0 if tr > 0 else 0.0
        )
        self.minus_di = (
            self.smoothed_minus_dm / tr * 100.0 if tr > 0 else 0.0
        )

        # Calcula DX
        di_diff = abs(self.plus_di - self.minus_di)
        di_sum = self.plus_di + self.minus_di

        dx = (di_diff / di_sum) * 100 if di_sum > 0 else 0.0
        self.dx_values.append(dx)

        if len(self.dx_values) < self.period:
            return None

        # Calcula ADX suavizado (Wilder's smoothing)
        if self.current_adx is None:
            self.current_adx = sum(self.dx_values) / self.period
        else:
            self.current_adx = (self.current_adx * (self.period - 1) + dx) / self.period

        return self.current_adx

    def _calculate(self) -> float:
        return self.current_adx if self.current_adx is not None else 0.0

    def get_last(self) -> Optional[float]:
        return self.current_adx

    def is_ready(self) -> bool:
        return self.current_adx is not None


class SuperTrend:
    """SuperTrend (ATR-based) com direção e valor da linha.

    direction: 1 = tendência de alta (linha abaixo do preço),
               -1 = tendência de baixa (linha acima do preço),
                0 = ainda não pronto.
    """

    def __init__(self, period: int = 10, multiplier: float = 3.0):
        self.period = period
        self.multiplier = multiplier
        self.atr = ATR(period)
        self.direction = 0
        self.previous_direction = 0
        self.line: Optional[float] = None
        self._final_upper: Optional[float] = None
        self._final_lower: Optional[float] = None
        self._prev_close: Optional[float] = None

    def update(self, high: float, low: float, close: float) -> Optional[float]:
        prev_close = self._prev_close
        atr = self.atr.update(high, low, close)
        self._prev_close = close
        if atr is None:
            return None

        mid = (high + low) / 2.0
        basic_upper = mid + self.multiplier * atr
        basic_lower = mid - self.multiplier * atr

        if self._final_upper is None or self._final_lower is None:
            self._final_upper = basic_upper
            self._final_lower = basic_lower
        else:
            if prev_close is not None and prev_close > self._final_upper:
                self._final_upper = basic_upper
            else:
                self._final_upper = min(basic_upper, self._final_upper)
            if prev_close is not None and prev_close < self._final_lower:
                self._final_lower = basic_lower
            else:
                self._final_lower = max(basic_lower, self._final_lower)

        self.previous_direction = self.direction
        if self.direction == 0:
            self.direction = 1 if close >= self._final_upper - (self._final_upper - self._final_lower) / 2.0 else -1
        elif close > self._final_upper:
            self.direction = 1
        elif close < self._final_lower:
            self.direction = -1

        self.line = self._final_lower if self.direction == 1 else self._final_upper
        return self.line

    def get_last(self) -> Optional[float]:
        return self.line

    def is_ready(self) -> bool:
        return self.direction != 0 and self.line is not None


class MACD:
    """MACD: linha = EMA(fast) - EMA(slow); histograma = linha - sinal."""

    def __init__(self, fast: int = 12, slow: int = 26, signal: int = 9):
        self.ema_fast = EMA(fast)
        self.ema_slow = EMA(slow)
        self.ema_signal = EMA(signal)
        self.macd: Optional[float] = None
        self.signal: Optional[float] = None
        self.histogram: Optional[float] = None

    def update(self, close: float) -> Optional[float]:
        fast = self.ema_fast.update(close)
        slow = self.ema_slow.update(close)
        if fast is None or slow is None:
            return None

        macd_line = fast - slow
        signal_value = self.ema_signal.update(macd_line)
        if signal_value is None:
            return None

        self.macd = macd_line
        self.signal = signal_value
        self.histogram = macd_line - signal_value
        return self.histogram

    def is_ready(self) -> bool:
        return self.histogram is not None


class Donchian:
    """Canal de Donchian: máxima/mínima dos últimos N candles.

    previous_upper/previous_lower = canal dos candles ANTERIORES ao atual
    (usado para detectar rompimento com o fechamento do candle corrente).
    """

    def __init__(self, period: int = 20):
        self.period = period
        self.highs: deque = deque(maxlen=period)
        self.lows: deque = deque(maxlen=period)
        self.upper: Optional[float] = None
        self.lower: Optional[float] = None
        self.previous_upper: Optional[float] = None
        self.previous_lower: Optional[float] = None

    def update(self, high: float, low: float) -> tuple[Optional[float], Optional[float]]:
        if len(self.highs) >= self.period:
            self.previous_upper = max(self.highs)
            self.previous_lower = min(self.lows)
        else:
            self.previous_upper = None
            self.previous_lower = None

        self.highs.append(high)
        self.lows.append(low)

        if len(self.highs) >= self.period:
            self.upper = max(self.highs)
            self.lower = min(self.lows)
        else:
            self.upper = None
            self.lower = None
        return self.upper, self.lower

    def is_ready(self) -> bool:
        return len(self.highs) >= self.period


class VolumeSMA(IndicatorBase):
    """Média simples de volume."""

    def _calculate(self) -> float:
        recent = list(self.values)[-self.period:]
        return sum(recent) / len(recent)


class Indicators:
    """Container de indicadores para uma estratégia.

    Todo componente é opcional: passe 0/None para não criá-lo.
    O container nunca exige um indicador que não foi configurado.
    """

    def __init__(
        self,
        ema_fast_period: int = 0,
        ema_slow_period: int = 0,
        atr_period: int = 0,
        rsi_period: int = 0,
        adx_period: int = 0,
        extra_ema_periods: list[int] | None = None,
        super_trend_period: int = 0,
        super_trend_multiplier: float = 3.0,
        macd_fast: int = 0,
        macd_slow: int = 0,
        macd_signal: int = 0,
        donchian_period: int = 0,
        volume_ma_period: int = 0,
        min_history: int = 0,
    ):
        self.ema_fast = EMA(ema_fast_period) if ema_fast_period > 0 else None
        self.ema_slow = EMA(ema_slow_period) if ema_slow_period > 0 else None
        self.atr = ATR(atr_period) if atr_period > 0 else None
        self.rsi = RSI(rsi_period) if rsi_period > 0 else None
        self.adx = ADX(adx_period) if adx_period > 0 else None
        self.extra_emas: dict[int, EMA] = {
            int(period): EMA(int(period)) for period in (extra_ema_periods or [])
        }
        self.super_trend = (
            SuperTrend(super_trend_period, super_trend_multiplier)
            if super_trend_period > 0 else None
        )
        self.macd = (
            MACD(macd_fast, macd_slow, macd_signal)
            if macd_fast > 0 and macd_slow > 0 else None
        )
        self.donchian = Donchian(donchian_period) if donchian_period > 0 else None
        self.volume_ma = VolumeSMA(volume_ma_period) if volume_ma_period > 0 else None

        periods = []
        if self.ema_fast is not None:
            periods.append(self.ema_fast.period)
        if self.ema_slow is not None:
            periods.append(self.ema_slow.period)
        if self.atr is not None:
            periods.append(self.atr.period + 1)
        if self.rsi is not None:
            periods.append(self.rsi.period + 1)
        if self.adx is not None:
            periods.append(self.adx.period * 2 + 5)
        periods.extend(int(p) for p in (extra_ema_periods or []))
        if self.super_trend is not None:
            periods.append(self.super_trend.period + 1)
        if self.macd is not None:
            periods.append(max(macd_slow, macd_slow + macd_signal) + 5)
        if self.donchian is not None:
            periods.append(self.donchian.period)
        if self.volume_ma is not None:
            periods.append(self.volume_ma.period)
        # Histórico guardado: o bastante para o maior indicador (piso
        # de sempre) OU para o ``min_history`` pedido por quem usa os
        # candles — por exemplo, o filtro de volume da trend_trail
        # precisa da janela configurada + o candle atual. Sem isso, uma
        # janela maior que o histórico travava o filtro para sempre
        # (correção do achado Codex P2 no PR #18).
        self.candles: deque = deque(
            maxlen=max(max(periods, default=20) + 20, min_history)
        )

    def update(self, candle: Candle) -> dict:
        """Atualiza todos os indicadores configurados com novo candle."""
        self.candles.append(candle)

        ema_fast = self.ema_fast.update(candle.close) if self.ema_fast else None
        ema_slow = self.ema_slow.update(candle.close) if self.ema_slow else None
        atr = self.atr.update(candle.high, candle.low, candle.close) if self.atr else None
        rsi = self.rsi.update(candle.close) if self.rsi else None
        adx = self.adx.update(candle.high, candle.low, candle.close) if self.adx else None
        extra_emas = {
            period: ema.update(candle.close) for period, ema in self.extra_emas.items()
        }
        st_line = self.super_trend.update(candle.high, candle.low, candle.close) if self.super_trend else None
        macd_hist = self.macd.update(candle.close) if self.macd else None
        if self.donchian:
            donchian_upper, donchian_lower = self.donchian.update(candle.high, candle.low)
            donchian_prev_upper = self.donchian.previous_upper
            donchian_prev_lower = self.donchian.previous_lower
        else:
            donchian_upper = donchian_lower = None
            donchian_prev_upper = donchian_prev_lower = None
        volume_ma = self.volume_ma.update(candle.volume) if self.volume_ma else None

        return {
            "ema_fast": ema_fast,
            "ema_slow": ema_slow,
            "atr": atr,
            "rsi": rsi,
            "adx": adx,
            "extra_emas": extra_emas,
            "super_trend": st_line,
            "super_trend_direction": self.super_trend.direction if self.super_trend else 0,
            "super_trend_prev_direction": self.super_trend.previous_direction if self.super_trend else 0,
            "macd": self.macd.macd if self.macd else None,
            "macd_signal": self.macd.signal if self.macd else None,
            "macd_histogram": macd_hist,
            "donchian_upper": donchian_upper,
            "donchian_lower": donchian_lower,
            "donchian_prev_upper": donchian_prev_upper,
            "donchian_prev_lower": donchian_prev_lower,
            "volume_ma": volume_ma,
            "close": candle.close,
            "high": candle.high,
            "low": candle.low,
            "volume": candle.volume,
            "open": candle.open,
        }

    def is_ready(self) -> bool:
        if self.ema_fast is not None and not self.ema_fast.is_ready():
            return False
        if self.ema_slow is not None and not self.ema_slow.is_ready():
            return False
        if self.atr is not None and not self.atr.is_ready():
            return False
        if self.rsi is not None and not self.rsi.is_ready():
            return False
        if self.adx is not None and not self.adx.is_ready():
            return False
        if self.super_trend is not None and not self.super_trend.is_ready():
            return False
        if self.macd is not None and not self.macd.is_ready():
            return False
        if self.donchian is not None and not self.donchian.is_ready():
            return False
        if self.volume_ma is not None and not self.volume_ma.is_ready():
            return False
        if self.extra_emas:
            if not all(ema.is_ready() for ema in self.extra_emas.values()):
                return False
        return True

    def get_values(self) -> dict:
        return {
            "ema_fast": self.ema_fast.get_last() if self.ema_fast else None,
            "ema_slow": self.ema_slow.get_last() if self.ema_slow else None,
            "atr": self.atr.get_last() if self.atr else None,
            "rsi": self.rsi.get_last() if self.rsi else None,
            "adx": self.adx.get_last() if self.adx else None,
            "extra_emas": {
                period: ema.get_last() for period, ema in self.extra_emas.items()
            },
            "super_trend": self.super_trend.get_last() if self.super_trend else None,
            "macd_histogram": self.macd.histogram if self.macd else None,
            "donchian_upper": self.donchian.upper if self.donchian else None,
            "donchian_lower": self.donchian.lower if self.donchian else None,
            "volume_ma": self.volume_ma.get_last() if self.volume_ma else None,
        }
