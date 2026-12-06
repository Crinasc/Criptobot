"""Testes do motor de background: ativação/desativação em tempo real."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.core.background_engine import BackgroundEngine, run_background_engine
from cryptobot_lab.data.database import Database, Settings
from cryptobot_lab.core.indicators import Candle


class FakeMarketClient:
    """Cliente de mercado falso, sem rede."""

    def __init__(self, base_price: float = 50000.0):
        self.base_price = base_price
        # 160 candles de 5m em tendência de baixa (evita entrada nos testes).
        self.klines = []
        for i in range(160):
            close = base_price - i * 5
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


def _build_engine(database: Database) -> BackgroundEngine:
    market = FakeMarketClient()

    def fake_init(self):
        self.market_client = market

    with patch.object(BackgroundEngine, "_init_market_client", fake_init):
        return BackgroundEngine(database, Settings(), poll_interval_seconds=3600)


class BackgroundEngineSyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.engine = _build_engine(self.db)

    def tearDown(self):
        self.engine.stop()

    def test_disabled_strategy_is_not_loaded(self):
        self.assertNotIn("trend_trail@BTCUSDT", self.engine.strategies)

    def test_estrategia_antiga_ativa_cai_para_trend_trail(self):
        # Banco antigo com uma estratégia removida ATIVA: ao carregar o
        # banco, a trend_trail assume no lugar dela e a antiga fica
        # desativada (migração em Database.initialize()). O motor carrega
        # só a trend_trail e o app não quebra.
        with self.db.connection() as connection:
            connection.execute(
                """INSERT INTO strategies
                   (id, name, enabled, symbol, timeframe, parameters, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "estrategia_antiga",
                    "Estratégia antiga",
                    1,
                    "BTCUSDT",
                    "5m",
                    "{}",
                    "2026-12-01T00:00:00+00:00",
                    "2026-12-01T00:00:00+00:00",
                ),
            )
        self.db.initialize()
        self.assertTrue(self.db.get_strategy("trend_trail").enabled)
        self.assertFalse(self.db.get_strategy("estrategia_antiga").enabled)

        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.engine.reload_strategies()
        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        self.assertNotIn("estrategia_antiga", self.engine.strategies)

    def test_enabling_strategy_starts_operating_immediately(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()

        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        strategy = self.engine.strategies["trend_trail@BTCUSDT"]
        self.assertTrue(strategy.entries_enabled)
        # Warm-up histórico deixou os indicadores prontos para operar já.
        self.assertTrue(strategy.indicators.is_ready())

    def test_bot_disabled_blocks_entries_but_keeps_strategy_loaded(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=False))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()

        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        self.assertFalse(self.engine.strategies["trend_trail@BTCUSDT"].entries_enabled)

        # Ao ligar o robô, o próximo ciclo libera as entradas.
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.engine.reload_strategies()
        self.assertTrue(self.engine.strategies["trend_trail@BTCUSDT"].entries_enabled)

    def test_settings_read_failure_blocks_new_entries(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        strategy = self.engine.strategies["trend_trail@BTCUSDT"]
        self.assertTrue(strategy.entries_enabled)

        with patch.object(self.db, "load_settings", side_effect=RuntimeError("db busy")):
            self.engine.reload_strategies()

        self.assertFalse(strategy.entries_enabled)

    def test_simulated_costs_use_validated_account_commission(self):
        settings = replace(
            self.db.load_settings(),
            binance_api_key="k" * 30,
            binance_api_secret="s" * 30,
            binance_connected=True,
            binance_last_checked_at="2026-12-05 12:00:00",
        )
        self.db.save_settings(settings)
        with patch("cryptobot_lab.exchange.futures_client.BinanceFuturesClient") as client_factory:
            client = client_factory.return_value
            client.is_configured.return_value = True
            client.get_account_commission.return_value = {
                "success": True,
                "data": {
                    "maker_commission": 0.001,
                    "taker_commission": 0.001,
                    "buyer_commission": 0.001,
                    "seller_commission": 0.001,
                    "discount_enabled_account": False,
                    "discount_enabled_symbol": False,
                    "discount_asset": "",
                    "discount_rate": 0.0,
                },
            }
            client.get_book_ticker.return_value = {
                "success": True,
                "data": {
                    "bid_price": 49999.0,
                    "bid_qty": 1.0,
                    "ask_price": 50001.0,
                    "ask_qty": 1.0,
                    "spread": 2.0,
                    "spread_pct": 0.004,
                    "mid_price": 50000.0,
                },
            }
            client.get_depth.return_value = {
                "success": True,
                "data": {
                    "bids": [(49999.0, 1.0)],
                    "asks": [(50001.0, 1.0)],
                    "estimate_avg_price": lambda levels, quantity: levels[0][0],
                },
            }

            calculator = self.engine._cost_calculator_for_symbol("BTCUSDT")

        self.assertIsNotNone(calculator)
        self.assertEqual(calculator.commission.symbol, "BTCUSDT")
        self.assertEqual(calculator.book_ticker.ask_price, 50001.0)

    def test_disabling_strategy_without_bot_keeps_entries_blocked(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        self.assertTrue(self.engine.strategies["trend_trail@BTCUSDT"].entries_enabled)

        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=False))
        self.engine.reload_strategies()
        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        self.assertFalse(self.engine.strategies["trend_trail@BTCUSDT"].entries_enabled)

    def test_disabling_without_position_removes_strategy(self):
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)

        self.db.toggle_strategy("trend_trail", False)
        self.engine.reload_strategies()

        self.assertNotIn("trend_trail@BTCUSDT", self.engine.strategies)

    def test_disabling_with_open_position_keeps_managing_it(self):
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()

        self.engine.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.engine.strategies["trend_trail@BTCUSDT"].load_state()

        self.db.toggle_strategy("trend_trail", False)
        self.engine.reload_strategies()

        # Continua no motor, mas sem novas entradas.
        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        self.assertFalse(self.engine.strategies["trend_trail@BTCUSDT"].entries_enabled)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))

        # Um candle que atinge o stop deve fechar a posição mesmo desativada.
        last_ts = self.engine._strategy_last_ts["trend_trail@BTCUSDT"]
        self.engine._process_candle(
            Candle(
                timestamp=last_ts + 300_000,
                open=48000,
                high=48100,
                low=47000,
                close=47500,
                volume=100,
            )
        )

        self.assertIsNone(self.db.get_open_position("trend_trail"))

        # Sem posição, a próxima reconciliação remove a estratégia do motor.
        self.engine.reload_strategies()
        self.assertNotIn("trend_trail@BTCUSDT", self.engine.strategies)

    def test_stop_is_enforced_without_loaded_strategy(self):
        # Posição órfã: a estratégia não existe mais no código, mas o stop
        # precisa continuar sendo executado pelo motor.
        result = self.engine.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(result.success)
        self.assertNotIn("ema_trend", self.engine.strategies)

        self.engine._enforce_protective_stops({"BTCUSDT": 48900.0})

        self.assertIsNone(self.db.get_open_position("ema_trend"))

    def test_disabled_strategy_does_not_open_new_entries(self):
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        strategy = self.engine.strategies["trend_trail@BTCUSDT"]
        strategy.entries_enabled = False

        for i in range(120):
            close = 50000 + i * 40
            # Lote 8: a estratégia só decide; o motor executa a decisão.
            signal = strategy.on_candle_closed(
                Candle(
                    timestamp=2_000_000_000_000 + i * 300_000,
                    open=close - 5,
                    high=close + 20,
                    low=close - 25,
                    close=close,
                    volume=100.0 + i * 5,
                )
            )
            self.engine.engine.execute_decision("trend_trail", "BTCUSDT", signal)

        self.assertIsNone(self.db.get_open_position("trend_trail"))

        strategy.entries_enabled = True
        # A trend_trail só entra a favor da direção do 15m: alimenta o
        # filtro com candles de alta (na mesma base de tempo da série
        # de 5m), senão a direção herdada do warm-up (baixa) já expirou
        # e nenhuma entrada acontece.
        for i in range(120):
            htf_close = 50000.0 + i * 20.0
            strategy.on_higher_timeframe_candle(
                Candle(
                    timestamp=2_000_000_000_000 + i * 900_000,
                    open=htf_close - 10.0,
                    high=htf_close + 30.0,
                    low=htf_close - 30.0,
                    close=htf_close,
                    volume=100.0,
                )
            )
        close = 50000 + 120 * 40
        signal = strategy.on_candle_closed(
            Candle(
                timestamp=2_000_000_000_000 + 120 * 300_000,
                open=close - 5,
                high=close + 20,
                low=close - 25,
                close=close,
                volume=1000.0,
            )
        )
        self.engine.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))


class _FakeStandaloneEngine:
    """Motor falso: só registra que foi criado, sem rede nem loop."""

    instances = []

    def __init__(self, database, settings, poll_interval_seconds=10):
        self.database = database
        self.settings = settings
        self.running = False
        _FakeStandaloneEngine.instances.append(self)

    def _setup_signals(self):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class RunBackgroundEngineKeyGateTests(unittest.TestCase):
    """Lote 3 (bug do motor standalone): o motor só pode subir se houver
    chave Futures efetiva — no Testnet, a chave Futures própria basta."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(os.environ, {"CRYPTOBOT_DATA_DIR": self.temporary.name})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.db_path = Path(self.temporary.name) / "test.sqlite3"
        self.db = Database(self.db_path)
        self.db.initialize()
        _FakeStandaloneEngine.instances.clear()

    def _run_with_fake_engine(self):
        with patch(
            "cryptobot_lab.core.background_engine.BackgroundEngine",
            _FakeStandaloneEngine,
        ):
            run_background_engine(str(self.db_path))

    def test_testnet_with_only_futures_keys_starts_engine(self):
        self.db.save_settings(
            Settings(
                binance_environment="testnet",
                futures_api_key="f" * 25,
                futures_api_secret="g" * 25,
                futures_connected=True,
            )
        )
        self._run_with_fake_engine()
        self.assertEqual(len(_FakeStandaloneEngine.instances), 1)

    def test_no_keys_blocks_engine(self):
        self.db.save_settings(Settings())
        self._run_with_fake_engine()
        self.assertEqual(len(_FakeStandaloneEngine.instances), 0)


if __name__ == "__main__":
    unittest.main()
