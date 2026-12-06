"""Testes do Lote 8: executor (execution.py) e porteiro de risco (risk.py).

Cobre o novo contrato: a estratégia só decide, o porteiro autoriza ou
trava a entrada, e o executor envia a ordem, confere a execução e
registra o que executou de verdade.
"""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.core.background_engine import BackgroundEngine
from cryptobot_lab.core.daily_loss import daily_loss_status
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.risk import RiskDecision, RiskGate, RiskState
from cryptobot_lab.core.strategy import Signal, SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import Database, Position, Settings

try:
    from tests.conftest import FakeFuturesClient
except ImportError:  # unittest discover -s tests
    from conftest import FakeFuturesClient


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


class RiskGateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "risk.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.gate = self.engine.risk_gate

    def tearDown(self):
        self.temp_dir.cleanup()

    def _lose(self, strategy_id, loss):
        """Gera uma perda exata no dia: compra 0,1 BTC @ 50.000 e vende tudo."""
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

    def test_normal_day_allows_entries(self):
        decision = self.gate.evaluate()
        self.assertEqual(decision.state, RiskState.NORMAL)
        self.assertTrue(decision.allowed)

        entry = self.gate.authorize_entry(symbol="BTCUSDT")
        self.assertTrue(entry.allowed)
        self.assertEqual(entry.state, RiskState.NORMAL)

    def test_daily_limit_hit_blocks_entries_but_not_closes(self):
        self._lose("perdedora", 200.0)
        self.assertTrue(daily_loss_status(self.db).hit)

        decision = self.gate.evaluate()
        self.assertEqual(decision.state, RiskState.REDUCE_ONLY)
        self.assertFalse(decision.allowed)
        self.assertIn("Limite de perda do dia atingido", decision.reason)

        entry = self.gate.authorize_entry(symbol="BTCUSDT")
        self.assertFalse(entry.allowed)
        self.assertEqual(entry.state, RiskState.REDUCE_ONLY)

        # Fechar/reduzir continua liberado com a regra batida.
        close = self.gate.authorize_close()
        self.assertTrue(close.allowed)

    def test_unprotected_position_blocks_only_its_symbol(self):
        self.db.create_position(
            Position(
                id=0,
                symbol="BTCUSDT",
                side="long",
                quantity=0.01,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=50000.0,
                stop_price=0.0,
                strategy_id="binance",
                status="open",
                opened_at="2026-12-05T00:00:00+00:00",
                closed_at="",
                realized_pnl=0.0,
                fees_paid=0.0,
                exchange_stop_id="",
            )
        )
        blocked = self.gate.authorize_entry(symbol="BTCUSDT")
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.state, RiskState.REDUCE_ONLY)
        self.assertIn("SEM STOP", blocked.reason)

        other = self.gate.authorize_entry(symbol="ETHUSDT")
        self.assertTrue(other.allowed)

    def test_manual_halt_blocks_entries_until_resume(self):
        self.gate.halt("emergência: revisão manual")
        self.assertTrue(self.gate.halted)

        decision = self.gate.evaluate()
        self.assertEqual(decision.state, RiskState.HALTED)
        self.assertFalse(decision.allowed)
        entry = self.gate.authorize_entry(symbol="BTCUSDT")
        self.assertFalse(entry.allowed)

        self.gate.resume()
        self.assertFalse(self.gate.halted)
        self.assertTrue(self.gate.evaluate().allowed)

    def test_daily_check_failure_does_not_block(self):
        # Fail-open com log, como o motor fazia antes: um erro de leitura
        # não pode travar a operação.
        with patch(
            "cryptobot_lab.core.risk.daily_loss_status",
            side_effect=RuntimeError("banco indisponível"),
        ):
            decision = self.gate.evaluate()
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.state, RiskState.NORMAL)


class OrderExecutorTests(unittest.TestCase):
    """O executor envia, confere o fill e registra o que executou."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "exec.db")
        self.db.initialize()
        self.fake = FakeFuturesClient()
        self.engine = ExecutionEngine(
            self.db, futures_client_factory=lambda settings: self.fake
        )
        self.db.save_settings(
            Settings(
                execution_mode="demo",
                execution_product="usdm_futures",
                futures_api_key="k" * 20,
                futures_api_secret="s" * 20,
                futures_connected=True,
                futures_can_trade=True,
            )
        )
        self.settings = self.db.load_settings()
        self.executor = self.engine.executor

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_open_long_records_what_really_executed(self):
        result = self.executor.open_long(
            self.settings, "trend_trail", "BTCUSDT", 50000.0, 0.01,
            stop_price=49000.0,
        )
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        # O registrado é o fill da corretora (preço e quantidade executados).
        self.assertAlmostEqual(position.entry_price, self.fake.price)
        self.assertAlmostEqual(position.quantity, 0.01)
        self.assertEqual(position.exchange_stop_id, "100")
        self.assertIn(("market", "BUY", 0.01, False), self.fake.calls)
        self.assertIn(("stop", "SELL", 49000.0, True), self.fake.calls)

    def test_open_short_records_short_with_stop_above(self):
        result = self.executor.open_short(
            self.settings, "trend_trail", "BTCUSDT", 50000.0, 0.01,
            stop_price=51000.0,
        )
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.side, "short")
        self.assertGreater(position.stop_price, position.entry_price)
        self.assertIn(("market", "SELL", 0.01, False), self.fake.calls)
        self.assertIn(("stop", "BUY", 51000.0, True), self.fake.calls)

    def test_open_without_stop_is_refused(self):
        result = self.executor.open_long(
            self.settings, "trend_trail", "BTCUSDT", 50000.0, 0.01,
            stop_price=0.0,
        )
        self.assertFalse(result.success)
        self.assertIn("stop loss", result.message.lower())
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertEqual(
            [call for call in self.fake.calls if call[0] == "market"], []
        )

    def test_close_position_realizes_pnl_and_closes(self):
        self.executor.open_long(
            self.settings, "trend_trail", "BTCUSDT", 50000.0, 0.01,
            stop_price=49000.0,
        )
        self.fake.price = 51000.0
        position = self.db.get_open_position("trend_trail")

        result = self.executor.close_position(
            self.settings, position, 51000.0, close_position=True
        )
        self.assertTrue(result.success, result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertIn(("market", "SELL", 0.01, True), self.fake.calls)
        closed = self.db.get_position(result.position.id)
        self.assertAlmostEqual(closed.realized_pnl, 9.0)

    def test_order_executed_despite_failed_send_is_recovered_not_duplicated(self):
        # O envio "falha" (timeout), mas a ordem executou na corretora:
        # o executor a recupera pela consulta e NÃO envia outra.
        self.fake.fail_next_place = True
        self.fake.execute_next_place = True

        result = self.executor.open_long(
            self.settings, "trend_trail", "BTCUSDT", 50000.0, 0.01,
            stop_price=49000.0,
        )
        self.assertTrue(result.success, result.message)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))
        self.assertEqual(len(self.fake.executed), 1)


class DecisionOnlyTests(unittest.TestCase):
    """A estratégia decide; o motor (porteiro + executor) executa."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "decision.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)
        self.strategy.entries_enabled = True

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

    def test_breakout_decides_without_sending_then_motor_executes(self):
        self._feed_htf("up")
        self._feed_5m("up")

        signal = self.strategy.on_candle_closed(self._breakout_candle("up"))

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertGreater(signal.quantity, 0)
        self.assertLess(signal.stop_price, signal.price)
        # Sozinha, a estratégia não envia ordem nenhuma.
        self.assertIsNone(self.db.get_open_position("trend_trail"))

        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        self.assertLess(position.stop_price, position.entry_price)

    def test_gate_blocks_decision_when_daily_limit_hit(self):
        # Perda de 200 no dia (simulado) bate a trava diária.
        buy = self.engine.execute_buy(
            "perdedora", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(buy.success, buy.message)
        sell = self.engine.execute_sell(
            "perdedora", "BTCUSDT", 48000.0, close_position=True
        )
        self.assertTrue(sell.success, sell.message)
        self.assertTrue(daily_loss_status(self.db).hit)

        self._feed_htf("up")
        self._feed_5m("up")
        signal = self.strategy.on_candle_closed(self._breakout_candle("up"))
        self.assertEqual(signal.type, SignalType.BUY)

        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertFalse(result.success)
        self.assertIn("Limite de perda do dia atingido", result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_close_decision_closes_open_position(self):
        opened = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(opened.success, opened.message)

        signal = Signal(SignalType.CLOSE, 51000.0)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_none_signal_executes_nothing(self):
        signal = Signal(SignalType.NONE, 50000.0)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("trend_trail"))


class UptrendMarketClient:
    """Cliente de mercado falso com candles de alta (para o motor decidir BUY)."""

    def __init__(self, base_price: float = 50000.0):
        self.base_price = base_price
        self.klines = []
        for i in range(160):
            close = base_price + i * 5
            self.klines.append([
                1_700_000_000_000 + i * 300_000,
                close + 2,
                close + 3,
                close - 3,
                close,
                100.0,
            ])

    def futures_symbol_ticker(self, symbol: str):
        return {"price": str(self.base_price)}

    def futures_klines(self, symbol: str, interval: str, limit: int):
        return self.klines[-limit:]


class MotorOrchestrationTests(unittest.TestCase):
    """O motor executa o sinal da estratégia no loop de candles."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "motor.db")
        self.db.initialize()
        market = UptrendMarketClient()

        def fake_init(self):
            self.market_client = market

        with patch.object(BackgroundEngine, "_init_market_client", fake_init):
            self.engine = BackgroundEngine(
                self.db, Settings(), poll_interval_seconds=3600
            )

    def tearDown(self):
        self.engine.stop()

    def test_process_candle_executes_strategy_decision(self):
        # Robô desligado no warm-up: a estratégia aquece sem entrar.
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=False))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        strategy = self.engine.strategies["trend_trail"]
        self.assertTrue(strategy.indicators.is_ready())
        self.assertIsNone(self.db.get_open_position("trend_trail"))

        # Liga o robô e alimenta um candle novo de alta com volume.
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.engine.reload_strategies()
        self.assertTrue(strategy.entries_enabled)
        last_ts = self.engine._strategy_last_ts["trend_trail"]
        close = 50000.0 + 160 * 5 + 5
        self.engine._process_candle(
            Candle(
                timestamp=last_ts + 300_000,
                open=close - 5,
                high=close + 20,
                low=close - 25,
                close=close,
                volume=1000.0,
            )
        )

        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        self.assertIsNotNone(strategy.position)

    def test_execute_signal_ignores_none(self):
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        strategy = self.engine.strategies["trend_trail"]
        self.engine._execute_signal(strategy, Signal(SignalType.NONE, 50000.0))
        self.assertIsNone(self.db.get_open_position("trend_trail"))


if __name__ == "__main__":
    unittest.main()
