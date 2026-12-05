"""Testes da importação do histórico Futures da Binance (sem rede)."""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.history_sync import (
    _candidate_symbols,
    _to_futures_trade,
    sync_binance_history,
)


class FakeFuturesHistoryClient:
    """Cliente Futures falso que devolve ordens só para BTCUSDT."""

    def __init__(self, settings: Settings, orders: list[dict] | None = None):
        self.settings = settings
        self.orders = orders if orders is not None else [
            {
                "order_id": "111",
                "symbol": "BTCUSDT",
                "side": "buy",
                "quantity": 0.01,
                "price": 50000.0,
                "quote_qty": 500.0,
                "fee_quote": 0.5,
                "time": 1_700_000_000_000,
                "is_maker": False,
                "position_side": "LONG",
                "commission": 0.5,
                "commission_asset": "USDT",
            },
            {
                "order_id": "222",
                "symbol": "BTCUSDT",
                "side": "sell",
                "quantity": 0.01,
                "price": 51000.0,
                "quote_qty": 510.0,
                "fee_quote": 0.51,
                "time": 1_700_000_300_000,
                "is_maker": True,
                "position_side": "LONG",
                "commission": 0.51,
                "commission_asset": "USDT",
            },
        ]

    def is_configured(self) -> bool:
        return True

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict:
        if symbol.upper() != "BTCUSDT":
            return {"success": True, "data": []}
        return {"success": True, "data": list(self.orders)}


def _settings_with_accounts() -> Settings:
    return Settings(
        binance_api_key="k" * 25,
        binance_api_secret="s" * 25,
        binance_connected=True,
        binance_environment="demo",
        futures_api_key="fk" * 15,
        futures_api_secret="fs" * 15,
        futures_connected=True,
        futures_last_checked_at="03/12/2026 10:00:00",
    )


class HistorySyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()

    def test_sync_without_connected_accounts_reports_failure(self):
        result = sync_binance_history(self.db)
        self.assertFalse(result["success"])
        self.assertEqual(result["imported"], 0)
        self.assertEqual(self.db.get_all_trades(), [])

    def test_sync_imports_manual_futures_fill_without_local_position(self):
        # Fill manual: não há posição aberta local no banco — a ordem só
        # existe na Binance e mesmo assim entra no histórico.
        self.db.save_settings(_settings_with_accounts())
        self.assertEqual(self.db.get_all_trades(), [])

        result = sync_binance_history(
            self.db, futures_client_factory=FakeFuturesHistoryClient
        )

        self.assertTrue(result["success"])
        trades = self.db.get_all_trades(limit=50)
        self.assertEqual(len(trades), 4)
        self.assertTrue(all(trade.position_id == 0 for trade in trades))
        self.assertTrue(all(trade.strategy_id == "binance" for trade in trades))

    def test_sync_imports_orders_from_both_accounts(self):
        self.db.save_settings(_settings_with_accounts())

        result = sync_binance_history(
            self.db, futures_client_factory=FakeFuturesHistoryClient
        )

        self.assertTrue(result["success"])
        # 2 ordens x 2 contas conectadas.
        self.assertEqual(result["imported"], 4)
        self.assertEqual(len(result["accounts"]), 2)
        self.assertEqual(len(self.db.get_all_trades(limit=50)), 4)

    def test_sync_is_idempotent_and_deduplicates_by_order_id(self):
        self.db.save_settings(_settings_with_accounts())

        first = sync_binance_history(
            self.db, futures_client_factory=FakeFuturesHistoryClient
        )
        second = sync_binance_history(
            self.db, futures_client_factory=FakeFuturesHistoryClient
        )

        self.assertEqual(first["imported"], 4)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(len(self.db.get_all_trades(limit=50)), 4)

    def test_sync_records_exchange_order_id_and_metadata(self):
        self.db.save_settings(_settings_with_accounts())
        sync_binance_history(
            self.db, futures_client_factory=FakeFuturesHistoryClient
        )

        trades = {trade.exchange_order_id for trade in self.db.get_all_trades(limit=50)}
        self.assertEqual(
            trades,
            {
                "futures:demo:111",
                "futures:demo:222",
                "futures:testnet:111",
                "futures:testnet:222",
            },
        )

        trend = [t for t in self.db.get_all_trades(limit=50) if t.strategy_id == "binance"]
        self.assertEqual(len(trend), 4)
        self.assertTrue(all(t.position_id == 0 for t in trend))

    def test_candidate_symbols_include_strategy_and_common(self):
        symbols = _candidate_symbols(self.db)
        self.assertIn("BTCUSDT", symbols)
        self.assertIn("ETHUSDT", symbols)
        self.assertEqual(len(symbols), len(set(symbols)))

    def test_to_futures_trade_converts_order_fields(self):
        order = {
            "order_id": "999",
            "symbol": "ethusdt",
            "side": "sell",
            "quantity": 1.5,
            "price": 2000.0,
            "quote_qty": 3000.0,
            "fee_quote": 3.0,
            "time": 1_700_000_000_000,
            "is_maker": True,
            "position_side": "LONG",
            "commission": 3.0,
            "commission_asset": "USDT",
        }
        trade = _to_futures_trade(order, "demo")

        self.assertEqual(trade.symbol, "ETHUSDT")
        self.assertEqual(trade.side, "sell")
        self.assertFalse(trade.is_entry)
        self.assertEqual(trade.exchange_order_id, "futures:demo:999")
        self.assertEqual(trade.strategy_id, "binance")
        self.assertEqual(trade.total_cost, 3.0)
        self.assertTrue(trade.executed_at.startswith("2023-11-14"))


if __name__ == "__main__":
    unittest.main()
