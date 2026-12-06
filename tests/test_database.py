import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.data.database import Database, Position, Settings
from cryptobot_lab.logging_setup import configure_logging


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "data" / "test.sqlite3"
        self.database = Database(self.path)
        self.database.initialize()

    def test_initialization_is_idempotent(self):
        self.database.initialize()
        self.assertEqual(self.database.load_settings(), Settings())

    def test_new_database_seeds_only_trend_trail(self):
        # Lote 9 — Decisão 3: banco novo só nasce com a trend_trail.
        strategy_ids = [config.id for config in self.database.load_strategies()]
        self.assertEqual(strategy_ids, ["trend_trail"])

    def test_legacy_enabled_strategy_falls_back_to_trend_trail(self):
        # Banco antigo com uma estratégia removida ATIVA: ao carregar o
        # banco, a trend_trail assume no lugar dela e a antiga fica
        # desativada — sem apagar a linha (histórico preservado) e sem
        # quebrar o app. Id desconhecido continua sem código.
        from cryptobot_lab.core.strategy import (
            TrendTrailStrategy,
            build_strategy,
        )

        with self.database.connection() as connection:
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
        self.database.initialize()

        self.assertTrue(self.database.get_strategy("trend_trail").enabled)
        self.assertFalse(self.database.get_strategy("estrategia_antiga").enabled)
        strategy_ids = [config.id for config in self.database.load_strategies()]
        self.assertIn("estrategia_antiga", strategy_ids)

        fallback = build_strategy("trend_trail", self.database, None)
        self.assertIsInstance(fallback, TrendTrailStrategy)
        self.assertEqual(fallback.strategy_id, "trend_trail")
        self.assertIsNone(build_strategy("estrategia_antiga", self.database, None))

    def test_migrates_legacy_database_schema(self):
        legacy_path = Path(self.temporary.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy_path)
        try:
            with conn:
                conn.execute("""
                    CREATE TABLE settings (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        workspace_name TEXT NOT NULL,
                        display_currency TEXT NOT NULL,
                        history_limit INTEGER NOT NULL,
                        binance_api_key TEXT NOT NULL DEFAULT '',
                        binance_api_secret TEXT NOT NULL DEFAULT ''
                    )
                """)
                conn.execute(
                    "INSERT INTO settings VALUES (1, 'Lab', 'BRL', 100, 'key_12345678901234567890', 'sec_12345678901234567890')"
                )
        finally:
            conn.close()

        migrated = Database(legacy_path)
        migrated.initialize()
        loaded = migrated.load_settings()
        # Migration preserves existing keys, only sets environment to demo
        self.assertEqual(loaded.binance_api_key, "key_12345678901234567890")
        self.assertEqual(loaded.binance_api_secret, "sec_12345678901234567890")
        self.assertFalse(loaded.binance_connected)
        self.assertFalse(loaded.binance_can_trade)
        self.assertEqual(loaded.binance_last_checked_at, "")
        self.assertEqual(loaded.binance_environment, "demo")

    def test_binance_settings_and_connection_status_persist(self):
        api_key = "test_key_1234567890123456789012345678"
        api_secret = "test_secret_1234567890123456789012345678"
        settings = Settings(
            binance_api_key=api_key,
            binance_api_secret=api_secret,
            binance_connected=True,
            binance_can_trade=True,
            binance_last_checked_at="02/12/2026 14:20:00",
        )
        self.database.save_settings(settings)

        reopened = Database(self.path)
        reopened.initialize()
        loaded = reopened.load_settings()

        self.assertEqual(loaded.binance_api_key, api_key)
        self.assertEqual(loaded.binance_api_secret, api_secret)
        self.assertTrue(loaded.binance_connected)
        self.assertTrue(loaded.binance_can_trade)
        self.assertEqual(loaded.binance_last_checked_at, "02/12/2026 14:20:00")

    def test_demo_futures_connected_uses_shared_key(self):
        settings = Settings(
            binance_api_key="a" * 25,
            binance_api_secret="b" * 25,
            binance_connected=True,
            futures_connected=True,
            futures_can_trade=True,
        )
        self.database.save_settings(settings)

        loaded = self.database.load_settings()
        self.assertTrue(loaded.futures_connected)
        self.assertEqual(loaded.effective_futures_api_key, "a" * 25)
        self.assertEqual(loaded.effective_futures_api_secret, "b" * 25)

    def test_testnet_futures_connected_requires_own_key(self):
        with self.assertRaises(ValueError):
            self.database.save_settings(
                Settings(
                    binance_environment="testnet",
                    binance_api_key="a" * 25,
                    binance_api_secret="b" * 25,
                    binance_connected=True,
                    futures_connected=True,
                )
            )

    def test_testnet_with_only_futures_keys_shows_connected(self):
        """Lote 3 (bug do cabeçalho): no Testnet só com chaves Futures, o
        cabeçalho usa futures_connected + chave Futures efetiva e mostra
        'conectado' — as chaves Testnet Spot mortas não entram na conta."""
        settings = Settings(
            binance_environment="testnet",
            futures_api_key="f" * 25,
            futures_api_secret="g" * 25,
            futures_connected=True,
            futures_can_trade=True,
        )
        self.database.save_settings(settings)

        loaded = self.database.load_settings()
        self.assertEqual(loaded.binance_api_key, "")
        self.assertEqual(loaded.effective_futures_api_key, "f" * 25)
        # Mesma condição que o cabeçalho do app usa no Testnet.
        self.assertTrue(bool(loaded.futures_connected and loaded.effective_futures_api_key))

    def test_legacy_database_with_testnet_columns_still_loads(self):
        """Lote 3: bancos antigos que ainda têm as colunas Testnet Spot
        continuam carregando — as colunas são ignoradas, não lidas."""
        legacy_path = Path(self.temporary.name) / "legacy-testnet.sqlite3"
        conn = sqlite3.connect(legacy_path)
        try:
            with conn:
                conn.execute("""
                    CREATE TABLE settings (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        binance_api_key TEXT NOT NULL DEFAULT '',
                        binance_api_secret TEXT NOT NULL DEFAULT '',
                        binance_connected INTEGER NOT NULL DEFAULT 0,
                        binance_can_trade INTEGER NOT NULL DEFAULT 0,
                        binance_last_checked_at TEXT NOT NULL DEFAULT '',
                        binance_environment TEXT NOT NULL DEFAULT 'demo',
                        binance_testnet_api_key TEXT NOT NULL DEFAULT '',
                        binance_testnet_api_secret TEXT NOT NULL DEFAULT '',
                        binance_testnet_connected INTEGER NOT NULL DEFAULT 0,
                        binance_testnet_can_trade INTEGER NOT NULL DEFAULT 0,
                        binance_testnet_last_checked_at TEXT NOT NULL DEFAULT '',
                        execution_mode TEXT NOT NULL DEFAULT 'simulated',
                        bot_enabled INTEGER NOT NULL DEFAULT 0,
                        execution_product TEXT NOT NULL DEFAULT 'usdm_futures',
                        futures_api_key TEXT NOT NULL DEFAULT '',
                        futures_api_secret TEXT NOT NULL DEFAULT '',
                        futures_connected INTEGER NOT NULL DEFAULT 0,
                        futures_can_trade INTEGER NOT NULL DEFAULT 0,
                        futures_last_checked_at TEXT NOT NULL DEFAULT '',
                        daily_loss_pct REAL NOT NULL DEFAULT 2.0,
                        daily_loss_profit_share_pct REAL NOT NULL DEFAULT 50.0
                    )
                """)
                conn.execute(
                    "INSERT INTO settings (id, binance_environment,"
                    " binance_testnet_api_key, binance_testnet_api_secret,"
                    " binance_testnet_connected, binance_testnet_can_trade,"
                    " binance_testnet_last_checked_at,"
                    " futures_api_key, futures_api_secret, futures_connected)"
                    " VALUES (1, 'testnet', 'tkey_12345678901234567890',"
                    " 'tsec_12345678901234567890', 1, 1, '01/01/2026',"
                    " 'fkey_12345678901234567890', 'fsec_12345678901234567890', 1)"
                )
        finally:
            conn.close()

        migrated = Database(legacy_path)
        migrated.initialize()
        loaded = migrated.load_settings()
        self.assertEqual(loaded.binance_environment, "testnet")
        self.assertTrue(loaded.futures_connected)
        self.assertEqual(loaded.effective_futures_api_key, "fkey_12345678901234567890")

    def test_invalid_settings_do_not_change_database(self):
        invalid_cases = (
            Settings(binance_api_key="short", binance_api_secret="short"),
            Settings(binance_api_key="a" * 25, binance_api_secret=""),
            Settings(binance_api_key="", binance_api_secret="b" * 25),
            Settings(binance_api_key="", binance_api_secret="", binance_connected=True),
            Settings(binance_environment="invalid"),
        )
        for settings in invalid_cases:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.database.save_settings(settings)
        self.assertEqual(self.database.load_settings(), Settings())

    def test_empty_api_keys_are_allowed(self):
        self.database.save_settings(Settings(binance_api_key="a" * 25, binance_api_secret="b" * 25, binance_connected=True, binance_last_checked_at="02/12/2026 14:20:00"))
        self.database.save_settings(Settings())
        self.assertEqual(self.database.load_settings(), Settings())

    def test_execution_context_cannot_change_with_open_position(self):
        self.database.create_position(
            Position(
                symbol="BTCUSDT",
                quantity=0.01,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=50000.0,
                stop_price=49000.0,
                strategy_id="trend_trail",
            )
        )

        with self.assertRaisesRegex(ValueError, "Desative o robô"):
            self.database.set_execution_mode("demo")
        with self.assertRaisesRegex(ValueError, "Desative o robô"):
            self.database.save_settings(Settings(binance_environment="testnet"))

        self.assertEqual(self.database.load_settings(), Settings())

    def test_bot_toggle_is_allowed_with_open_position(self):
        self.database.create_position(
            Position(
                symbol="BTCUSDT",
                quantity=0.01,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=50000.0,
                stop_price=49000.0,
                strategy_id="trend_trail",
            )
        )
        self.database.set_bot_enabled(False)
        self.assertFalse(self.database.load_settings().bot_enabled)

    def test_execution_context_cannot_change_while_bot_is_enabled(self):
        self.database.set_bot_enabled(True)
        with self.assertRaisesRegex(ValueError, "Desative o robô"):
            self.database.set_execution_mode("demo")
        with self.assertRaisesRegex(ValueError, "Desative o robô"):
            self.database.save_settings(Settings(binance_environment="testnet"))


class LoggingTests(unittest.TestCase):
    def test_reconfiguration_does_not_duplicate_handlers(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = configure_logging(Path(directory))
            try:
                configure_logging(Path(directory))
                self.assertEqual(len(logger.handlers), 1)
                logger.info("Evento de teste")
                contents = (Path(directory) / "cryptobot.log").read_text(encoding="utf-8")
                self.assertEqual(contents.count("Evento de teste"), 1)
            finally:
                for handler in logger.handlers[:]:
                    logger.removeHandler(handler)
                    handler.close()


if __name__ == "__main__":
    unittest.main()
