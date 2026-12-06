"""Testes do Lote 9 — Decisão 1: CLOSE na trend_trail (virada confirmada).

Antes, a trend_trail nunca emitia CLOSE: a posição só saía no stop (ou
no trailing). Agora, quando a virada é confirmada — 15m virou, 5m virou
e o candle de 5m confirma — a estratégia emite CLOSE, o motor fecha a
posição pelo executor e inverte (entra na direção contrária), se a
entrada da inversão passar pelo porteiro.

Regra do CLOSE no prejuízo (decidida neste lote): fecha MESMO no
prejuízo quando a virada é confirmada — a tese da operação morreu e
segurar esperando o stop sairia mais caro (o robô só percebia a virada
quando o preço já tinha voltado 1,5 ATR contra ele).
"""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.core.daily_loss import daily_loss_status
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import Signal, SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import Database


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


class CloseTrendTrailTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "close.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)
        self.strategy.entries_enabled = False

    def tearDown(self):
        self.temp_dir.cleanup()

    # ---------- aquecimento ----------
    def _feed_htf(self, direction, count=120, start_index=0, start_close=50000.0):
        """Alimenta candles de 15m; devolve (último ts, último close)."""
        start_close = float(start_close)
        step = 20.0 if direction == "up" else -20.0
        for index in range(count):
            close = start_close + index * step
            self.strategy.on_higher_timeframe_candle(
                _candle(
                    BASE_TS + (start_index + index) * 900_000,
                    close,
                    step=30.0,
                    bearish=direction == "down",
                )
            )
        return (
            BASE_TS + (start_index + count - 1) * 900_000,
            start_close + (count - 1) * step,
        )

    def _feed_5m(self, direction, count=120, start_index=0, start_close=50000.0):
        """Alimenta candles de 5m; devolve (último ts, último close)."""
        start_close = float(start_close)
        step = 10.0 if direction == "up" else -10.0
        for index in range(count):
            close = start_close + index * step
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (start_index + index) * 300_000,
                    close,
                    step=8.0,
                    bearish=direction == "down",
                )
            )
        return (
            BASE_TS + (start_index + count - 1) * 300_000,
            start_close + (count - 1) * step,
        )

    def _breakout_candle(self, direction, timestamp):
        values = self.strategy.indicators.get_values()
        if direction == "up":
            close = values["donchian_upper"] + 5.0
            # Lote 11: o rompimento precisa de volume acima de 1,5x a
            # média dos 20 anteriores (base 100) para entrar.
            return _candle(timestamp, close, step=8.0, volume=200.0)
        close = values["donchian_lower"] - 5.0
        return _candle(timestamp, close, step=8.0, bearish=True, volume=200.0)

    def _open_long(self):
        """Aquece em alta, abre long no rompimento; devolve a posição."""
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000)
        )
        self.assertEqual(signal.type, SignalType.BUY)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        return position

    def _open_short(self):
        """Aquece em baixa, abre short no rompimento; devolve a posição."""
        self._feed_htf("down")
        self._feed_5m("down")
        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", BASE_TS + 130 * 300_000)
        )
        self.assertEqual(signal.type, SignalType.SELL)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "short")
        return position

    def _confirmation_candle(self, side, timestamp):
        """Candle de confirmação da direção ``side`` (abaixo/acima da EMA)."""
        ema_fast = self.strategy.indicators.ema_fast.get_last()
        self.assertIsNotNone(ema_fast)
        if side == "long":
            close = ema_fast + 100.0
            return _candle(timestamp, close, step=20.0)
        close = ema_fast - 100.0
        return _candle(timestamp, close, step=20.0, bearish=True)

    def _flip_and_close(self, reverse_side, start_close_5m):
        start_close_5m = float(start_close_5m)
        """Vira o 15m e alimenta 5m até o primeiro CLOSE; devolve o sinal.

        O 15m é virado primeiro (sem passar pelo 5m, então nenhum CLOSE
        pode disparar ali); depois os candles de 5m são alimentados um a
        um até a estratégia emitir CLOSE — é o comportamento real: o
        CLOSE sai no primeiro candle que confirma a virada.
        """
        htf_direction = "down" if reverse_side == "short" else "up"
        last_htf_close = 52380.0 if reverse_side == "short" else 47620.0
        self._feed_htf(
            htf_direction, count=80, start_index=120, start_close=last_htf_close
        )
        self.assertEqual(
            self.strategy._htf_trend, "long" if reverse_side == "long" else "short"
        )
        step_5m = -10.0 if reverse_side == "short" else 10.0
        for index in range(90):
            close = start_close_5m + index * step_5m
            signal = self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (131 + index) * 300_000,
                    close,
                    step=8.0,
                    bearish=reverse_side == "short",
                )
            )
            if signal.type == SignalType.CLOSE:
                return signal
        self.fail("CLOSE não foi emitido após a virada confirmada")

    def _lose(self, strategy_id, loss):
        """Gera uma perda exata no dia (outra estratégia, sem tocar a posição)."""
        buy = self.engine.execute_buy(
            strategy_id, "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(buy.success, buy.message)
        exit_price = 50000.0 - loss / 0.1
        sell = self.engine.execute_sell(
            strategy_id, "BTCUSDT", exit_price, close_position=True
        )
        self.assertTrue(sell.success, sell.message)
        self.assertIsNone(self.db.get_open_position(strategy_id))

    # ---------- CLOSE emitido ----------
    def test_close_emitted_on_confirmed_reversal_long_to_short(self):
        position = self._open_long()
        signal = self._flip_and_close("short", position.entry_price)

        self.assertEqual(signal.type, SignalType.CLOSE)
        self.assertEqual(signal.metadata.get("reverse_side"), "short")
        self.assertGreater(signal.metadata.get("reverse_quantity") or 0, 0)
        self.assertGreater(signal.metadata.get("reverse_stop_price") or 0, 0)

    def test_close_emitted_on_confirmed_reversal_short_to_long(self):
        position = self._open_short()
        signal = self._flip_and_close("long", position.entry_price)

        self.assertEqual(signal.type, SignalType.CLOSE)
        self.assertEqual(signal.metadata.get("reverse_side"), "long")
        self.assertGreater(signal.metadata.get("reverse_quantity") or 0, 0)

    # ---------- CLOSE não emitido sem confirmação ----------
    def test_no_close_when_5m_has_not_flipped(self):
        self._open_long()
        # 15m virou para baixa, mas o 5m continua em alta.
        self._feed_htf("down", count=80, start_index=120, start_close=52380.0)
        self.assertEqual(self.strategy._htf_trend, "short")
        _, last_close = self._feed_5m(
            "up", count=10, start_index=131, start_close=51200.0
        )
        signal = self.strategy.on_candle_closed(
            _candle(BASE_TS + 141 * 300_000, last_close + 10.0, step=8.0)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))

    def test_no_close_when_15m_has_not_flipped(self):
        self._open_long()
        # 5m virou para baixa, mas o 15m continua em alta.
        self._feed_5m("down", count=70, start_index=131, start_close=51200.0)
        long_trend, short_trend = self.strategy._trend()
        self.assertFalse(long_trend)
        self.assertTrue(short_trend)
        self.assertEqual(self.strategy._htf_trend, "long")
        signal = self.strategy.on_candle_closed(
            self._confirmation_candle("short", BASE_TS + 201 * 300_000)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))

    def test_no_close_without_confirmation_candle(self):
        self._open_long()
        # 5m virou para baixa com o 15m ainda em alta (sem CLOSE).
        _, last_close = self._feed_5m(
            "down", count=70, start_index=131, start_close=51200.0
        )
        # 15m vira para baixa agora; o próximo candle é de ALTA (não confirma).
        self._feed_htf("down", count=80, start_index=120, start_close=52380.0)
        self.assertEqual(self.strategy._htf_trend, "short")
        bullish = _candle(
            BASE_TS + 201 * 300_000, last_close + 50.0, step=20.0
        )
        signal = self.strategy.on_candle_closed(bullish)
        self.assertEqual(signal.type, SignalType.NONE)
        # O candle seguinte, de baixa e abaixo da EMA, confirma: CLOSE sai.
        signal = self.strategy.on_candle_closed(
            self._confirmation_candle("short", BASE_TS + 202 * 300_000)
        )
        self.assertEqual(signal.type, SignalType.CLOSE)

    # ---------- motor: fecha e inverte ----------
    def test_close_in_loss_closes_and_reverses(self):
        """Regra do lote: CLOSE fecha MESMO no prejuízo (a tese morreu)."""
        position = self._open_long()
        entry = position.entry_price
        signal = self._flip_and_close("short", entry)

        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        self.assertIn("Inversão", result.message)

        closed = [p for p in self.db.get_all_positions() if p.status == "closed"]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].side, "long")
        self.assertLess(closed[0].realized_pnl, 0.0)
        new_position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(new_position)
        self.assertEqual(new_position.side, "short")
        self.assertGreater(new_position.stop_price, new_position.entry_price)

    def test_close_in_profit_closes_and_reverses(self):
        position = self._open_long()
        entry = position.entry_price
        # Sobe bem antes de virar, para o CLOSE sair com lucro.
        _, last_close = self._feed_5m(
            "up", count=60, start_index=131, start_close=entry
        )
        signal = self._flip_and_close("short", last_close)
        self.assertEqual(signal.type, SignalType.CLOSE)

        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        closed = [p for p in self.db.get_all_positions() if p.status == "closed"]
        self.assertEqual(len(closed), 1)
        self.assertGreater(closed[0].realized_pnl, 0.0)
        new_position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(new_position)
        self.assertEqual(new_position.side, "short")

    def test_close_without_reverse_metadata_closes_only(self):
        position = self._open_long()
        signal = Signal(SignalType.CLOSE, float(position.entry_price) + 10.0)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertEqual(len(self.db.get_all_positions()), 1)

    def test_close_without_open_position_fails(self):
        signal = Signal(SignalType.CLOSE, 50000.0)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertFalse(result.success)
        self.assertIn("Sem posição aberta", result.message)

    # ---------- porteiro: fechar libera, inverter pode travar ----------
    def test_close_not_blocked_by_daily_limit_but_reversal_is(self):
        position = self._open_long()
        # Outra estratégia perde o limite do dia (2% de 10.000 = 200).
        self._lose("perdedora", 200.0)
        self.assertTrue(daily_loss_status(self.db).hit)
        signal = self._flip_and_close("short", position.entry_price)
        self.assertEqual(signal.type, SignalType.CLOSE)

        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        # O fechamento por CLOSE nunca é travado pela regra do dia...
        self.assertTrue(result.success, result.message)
        self.assertIsNone(
            self.db.get_open_position("trend_trail"),
            "a inversão travada não pode deixar posição aberta",
        )
        # ...mas a NOVA entrada da inversão é travada.
        self.assertIn("Inversão travada", result.message)
        self.assertIn("Limite de perda do dia", result.message)
        closed = [p for p in self.db.get_all_positions() if p.status == "closed"]
        self.assertEqual(len(closed), 2)  # a perdedora + o long fechado


if __name__ == "__main__":
    unittest.main()
