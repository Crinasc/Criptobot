"""Provas de que o Spot foi removido (só USD-M Futures).

Estes testes travam a remoção: se qualquer um deles falhar, algum
resíduo de Spot voltou ao código.
"""

import inspect
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from cryptobot_lab.exchange import auto_sync, history_sync
from cryptobot_lab.data.database import Database, Settings
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.exchange.futures_client import BinanceFuturesClient


class SpotRemovedTests(unittest.TestCase):
    def test_spot_client_module_does_not_exist(self):
        with self.assertRaises(ModuleNotFoundError):
            import cryptobot_lab.binance_client  # noqa: F401

    def test_settings_reject_spot_product(self):
        with self.assertRaises(ValueError):
            Settings(execution_product="spot").validate()

    def test_default_product_is_futures(self):
        self.assertEqual(Settings().execution_product, "usdm_futures")

    def test_database_has_no_product_switch(self):
        self.assertFalse(hasattr(Database, "set_execution_product"))

    def test_engine_has_no_spot_methods(self):
        for name in (
            "reconcile_spot_startup",
            "sync_wallet_from_demo",
            "_execute_demo_buy",
            "_execute_demo_sell",
            "_execute_demo_buy_to_close_short",
            "_build_demo_client",
        ):
            self.assertFalse(
                hasattr(ExecutionEngine, name), f"método Spot ainda existe: {name}"
            )
        self.assertNotIn(
            "demo_client_factory",
            inspect.signature(ExecutionEngine.__init__).parameters,
        )

    def test_history_sync_has_no_spot_client_factory(self):
        params = inspect.signature(history_sync.sync_binance_history).parameters
        self.assertNotIn("client_factory", params)
        self.assertNotIn("_to_trade", dir(history_sync))

    def test_auto_sync_has_no_spot_snapshots(self):
        self.assertFalse(hasattr(auto_sync, "refresh_account_snapshots"))
        self.assertFalse(hasattr(auto_sync, "SNAPSHOTS_KEY"))
        self.assertFalse(hasattr(auto_sync, "ACCOUNTS_STAMP_KEY"))

    def test_old_database_with_spot_migrates_to_futures(self):
        """Banco antigo com produto 'spot' abre e migra sozinho."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        db = Database(Path(temporary.name) / "old.sqlite3")
        db.initialize()
        # Simula o banco antigo: produto Spot salvo antes da remoção.
        with sqlite3.connect(str(db.path)) as connection:
            connection.execute(
                "UPDATE settings SET execution_product = 'spot' WHERE id = 1"
            )
            connection.commit()
        # Reabrir (como o app faz no start) migra e não trava.
        db.initialize()
        settings = db.load_settings()
        self.assertEqual(settings.execution_product, "usdm_futures")
        with sqlite3.connect(str(db.path)) as connection:
            events = connection.execute(
                "SELECT description FROM app_events "
                "WHERE description LIKE '%migrado de Spot%'"
            ).fetchall()
        self.assertEqual(len(events), 1)

    def test_old_database_with_spot_does_not_block_load(self):
        """load_settings com 'spot' salvo falha antes da migração rodar."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        db = Database(Path(temporary.name) / "old2.sqlite3")
        db.initialize()
        with sqlite3.connect(str(db.path)) as connection:
            connection.execute(
                "UPDATE settings SET execution_product = 'spot' WHERE id = 1"
            )
            connection.commit()
        # Sem initialize() (sem migração), o banco antigo é rejeitado em
        # vez de abrir operando Spot silenciosamente.
        with self.assertRaises(ValueError):
            db.load_settings()


class FuturesAccountOverviewTests(unittest.TestCase):
    """A visão de conta Futures que substitui o saldo Spot no dashboard."""

    def _client(self):
        raw = MagicMock()
        raw.timestamp_offset = 0
        raw.futures_time.return_value = {"serverTime": 1_700_000_000_000}
        raw.futures_account.return_value = {
            "totalWalletBalance": "10000",
            "totalUnrealizedProfit": "50",
            "totalMarginBalance": "10050",
            "availableBalance": "9050",
        }
        raw.futures_position_information.return_value = [
            {
                "symbol": "BTCUSDT",
                "positionAmt": "0.02",
                "entryPrice": "50000",
                "markPrice": "52500",
                "unRealizedProfit": "50",
                "initialMargin": "1000",
            },
            {"symbol": "ETHUSDT", "positionAmt": "0"},
        ]
        settings = Settings(
            binance_api_key="k" * 25,
            binance_api_secret="s" * 25,
            binance_environment="demo",
        )
        return BinanceFuturesClient(
            settings, client_factory=lambda *args, **kwargs: raw
        )

    def test_get_account_overview_returns_equity_and_positions(self):
        result = self._client().get_account_overview()
        self.assertTrue(result["success"])
        data = result["data"]
        self.assertEqual(data["total_usdt"], 10050.0)
        self.assertEqual(data["available_usdt"], 9050.0)
        self.assertEqual(data["invested_usdt"], 1000.0)
        self.assertEqual(data["unrealized_profit_usdt"], 50.0)
        self.assertEqual(data["open_positions"], 1)
        self.assertEqual(len(data["positions"]), 1)
        position = data["positions"][0]
        self.assertEqual(position["symbol"], "BTCUSDT")
        self.assertEqual(position["side"], "long")
        self.assertEqual(position["quantity"], 0.02)
        self.assertEqual(position["entry_price"], 50000.0)
        self.assertEqual(position["mark_price"], 52500.0)

    def test_get_account_overview_requires_configuration(self):
        result = BinanceFuturesClient(Settings()).get_account_overview()
        self.assertFalse(result["success"])


if __name__ == "__main__":
    unittest.main()
