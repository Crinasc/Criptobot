"""Testes do filtro de 15 min e da estratégia de tendência 5m."""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.data.database import Database
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import SignalType, TrendTrailStrategy


BASE_TS = 1_700_000_000_000


def _candle(timestamp, close, step=10.0, volume=100.0, bearish=False):
    open_price = close + step / 2 if bearish else close - step / 2
    return Candle(
        timestamp=timestamp,
        open=open_price,
        high=max(open_price, close) + step,
        low=min(open_price, close) - step,
        close=close,
        volume=volume,
    )


class TrendTrailTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "trend.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)
        self.strategy.entries_enabled = False

    def tearDown(self):
        self.temp_dir.cleanup()

    def _feed_htf(self, direction: str, count: int = 120):
        step = 20.0 if direction == "up" else -20.0
        for index in range(count):
            close = 50000.0 + index * step
            self.strategy.on_higher_timeframe_candle(
                _candle(
                    BASE_TS + index * 900_000,
                    close,
                    step=30.0,
                    bearish=direction == "down",
                )
            )
        self.assertEqual(self.strategy._htf_trend, "long" if direction == "up" else "short")

    def _feed_5m(self, direction: str, count: int = 120):
        step = 10.0 if direction == "up" else -10.0
        for index in range(count):
            close = 50000.0 + index * step
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + index * 300_000,
                    close,
                    step=8.0,
                    bearish=direction == "down",
                )
            )
        self.assertTrue(self.strategy.indicators.is_ready())

    def _breakout_candle(self, direction: str) -> Candle:
        values = self.strategy.indicators.get_values()
        timestamp = BASE_TS + 130 * 300_000
        if direction == "up":
            close = values["donchian_upper"] + 5.0
            # Lote 11: o rompimento precisa de volume acima de 1,5x a
            # média dos 20 anteriores (base 100) para entrar.
            return _candle(timestamp, close, step=8.0, volume=200.0)
        close = values["donchian_lower"] - 5.0
        return _candle(timestamp, close, step=8.0, bearish=True, volume=200.0)

    def test_htf_uptrend_blocks_short_breakdown(self):
        self._feed_htf("up")
        self._feed_5m("down")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(self._breakout_candle("down"))

        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_htf_uptrend_allows_long_breakout(self):
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(self._breakout_candle("up"))

        self.assertEqual(signal.type, SignalType.BUY)
        # Lote 8: a estratégia só decide — sozinha, não abre posição.
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        self.assertLess(position.stop_price, position.entry_price)

    def test_htf_downtrend_allows_short_breakdown(self):
        self._feed_htf("down")
        self._feed_5m("down")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(self._breakout_candle("down"))

        self.assertEqual(signal.type, SignalType.SELL)
        # Lote 8: a estratégia só decide — sozinha, não abre posição.
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "short")
        self.assertGreater(position.stop_price, position.entry_price)

    def test_reversal_confirmation_requires_opposite_stop_and_window(self):
        self._feed_5m("down")
        ema_fast = self.strategy.indicators.ema_fast.get_last()
        candle = _candle(
            BASE_TS + 130 * 300_000, ema_fast - 100.0, step=20.0, bearish=True
        )
        self.strategy._stop_out_side = "long"
        self.strategy._stop_out_ts = candle.timestamp - 300_000

        self.assertTrue(self.strategy._reversal_confirmed(candle, "short"))
        self.assertFalse(self.strategy._reversal_confirmed(candle, "long"))

        self.strategy._stop_out_ts = candle.timestamp - 4 * 300_000
        self.assertFalse(self.strategy._reversal_confirmed(candle, "short"))
        self.assertEqual(self.strategy._stop_out_side, "")

    # ---------- expiração da direção do 15m (NF5) ----------
    def _warm_up_aligned(self):
        """Aquece 15m e 5m terminando no mesmo instante (último 15m).

        Devolve o timestamp (ms) do último candle de 15m.
        """
        self._feed_htf("up")
        t_htf = BASE_TS + 119 * 900_000
        start_5m = t_htf - 119 * 300_000
        for index in range(120):
            close = 50000.0 + index * 10.0
            self.strategy.on_candle_closed(
                _candle(start_5m + index * 300_000, close, step=8.0)
            )
        self.assertTrue(self.strategy.indicators.is_ready())
        self.assertEqual(self.strategy._htf_trend, "long")
        return t_htf

    def _live_5m(self, t_htf, minutes):
        """Avança candles de 5m sem alimentar o 15m; devolve o último ts."""
        count = minutes // 5
        last_close = 50000.0 + 119 * 10.0
        for index in range(1, count + 1):
            close = last_close + index * 10.0
            self.strategy.on_candle_closed(
                _candle(t_htf + index * 300_000, close, step=8.0)
            )
        return t_htf + count * 300_000

    def _breakout_at(self, timestamp):
        values = self.strategy.indicators.get_values()
        close = values["donchian_upper"] + 5.0
        # Lote 11: volume acima de 1,5x a média dos 20 anteriores.
        return _candle(timestamp, close, step=8.0, volume=200.0)

    def test_htf_direction_expires_after_two_15m_candles_without_update(self):
        t_htf = self._warm_up_aligned()
        # 30 min de candles de 5m sem nenhum candle novo de 15m.
        self._live_5m(t_htf, 30)
        self.assertEqual(self.strategy._htf_trend, "")

        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_at(t_htf + 35 * 60_000)
        )

        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_htf_direction_still_valid_before_expiry(self):
        t_htf = self._warm_up_aligned()
        # 20 min sem 15m: direção ainda vale (menos de 2 candles de 15m).
        self._live_5m(t_htf, 20)
        self.assertEqual(self.strategy._htf_trend, "long")

        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_at(t_htf + 25 * 60_000)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))

    def test_fresh_htf_candle_restores_expired_direction(self):
        t_htf = self._warm_up_aligned()
        self._live_5m(t_htf, 35)
        self.assertEqual(self.strategy._htf_trend, "")

        # Um candle novo de 15m (continuando a alta) devolve a direção.
        self.strategy.on_higher_timeframe_candle(
            _candle(t_htf + 30 * 60_000, 52400.0, step=30.0)
        )
        self.assertEqual(self.strategy._htf_trend, "long")

        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_at(t_htf + 40 * 60_000)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))


if __name__ == "__main__":
    unittest.main()
