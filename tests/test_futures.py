"""Testes do cliente USD-M Futures e da execução long/short no motor."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient


class FakeFuturesClient:
    """Cliente Futures em memória para testar o motor sem rede."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0, fail_stop: bool = False):
        self.price = price
        self.fail_stop = fail_stop
        self.calls = []
        self.client_order_ids = []
        self._next_order = 1
        self._next_stop = 100

    def is_configured(self):
        return True

    def get_symbol_filters(self, symbol):
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "status": "TRADING",
                "step_size": 0.001,
                "min_qty": 0.001,
                "market_step_size": 0.001,
                "market_min_qty": 0.001,
                "tick_size": 0.1,
                "min_notional": 5.0,
            },
        }

    def ensure_account_configuration(self, symbol, leverage=1):
        self.calls.append(("configure", symbol, leverage))
        return {"success": True}

    def cancel_all_algo_orders(self, symbol):
        self.calls.append(("cancel_all", symbol))
        return {"success": True}

    def place_market_order(
        self, symbol, side, quantity, reduce_only=False, new_client_order_id=None
    ):
        self.calls.append(("market", side, quantity, reduce_only))
        self.client_order_ids.append(new_client_order_id)
        order_id = self._next_order
        self._next_order += 1
        return {
            "success": True,
            "order": {
                "orderId": order_id,
                "clientOrderId": new_client_order_id or f"fake-{order_id}",
                "executedQty": f"{quantity:.8f}",
                "avgPrice": f"{self.price:.8f}",
                "cumQuote": f"{quantity * self.price:.8f}",
                "fills": [{"commission": "0.5", "commissionAsset": "USDT"}],
                "updateTime": 1_700_000_000_000,
                "status": "FILLED",
            },
        }

    def place_stop_market(self, symbol, side, stop_price, close_position=True):
        self.calls.append(("stop", side, stop_price, close_position))
        if self.fail_stop:
            return {"success": False, "message": "stop recusado"}
        stop_id = self._next_stop
        self._next_stop += 1
        return {"success": True, "order": {"algoId": stop_id}}

    def cancel_algo_order(self, symbol, algo_id):
        self.calls.append(("cancel_stop", symbol, str(algo_id)))
        return {"success": True}


class FuturesEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "futures.db")
        self.db.initialize()
        self.fake = FakeFuturesClient()
        self.engine = ExecutionEngine(
            self.db, futures_client_factory=lambda settings: self.fake
        )
        self.db.save_settings(
            Settings(
                execution_mode="demo",
                execution_product="usdm_futures",
                futures_api_key="k" * 25,
                futures_api_secret="s" * 25,
                futures_connected=True,
                futures_can_trade=True,
            )
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_open_long_sends_market_order_and_protective_stop(self):
        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertTrue(result.success)
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.side, "long")
        self.assertEqual(position.quantity, 0.01)
        self.assertAlmostEqual(position.stop_price, 49000.0)
        self.assertEqual(position.exchange_stop_id, "100")
        self.assertIn(("market", "BUY", 0.01, False), self.fake.calls)
        self.assertIn(("stop", "SELL", 49000.0, True), self.fake.calls)

    def test_close_long_uses_reduce_only_and_realizes_pnl(self):
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.fake.price = 51000.0

        result = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 51000.0, close_position=True
        )

        self.assertTrue(result.success)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertIn(("market", "SELL", 0.01, True), self.fake.calls)
        position = self.db.get_position(result.position.id)
        self.assertAlmostEqual(position.realized_pnl, 9.0)

    def test_open_short_sends_sell_and_stop_above_entry(self):
        result = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=51000.0
        )

        self.assertTrue(result.success)
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.side, "short")
        self.assertEqual(position.exchange_stop_id, "100")
        self.assertIn(("market", "SELL", 0.01, False), self.fake.calls)
        self.assertIn(("stop", "BUY", 51000.0, True), self.fake.calls)

    def test_close_short_uses_buy_reduce_only(self):
        self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=51000.0
        )
        self.fake.price = 49000.0

        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 49000.0, quantity=0.01
        )

        self.assertTrue(result.success)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertIn(("market", "BUY", 0.01, True), self.fake.calls)
        position = self.db.get_position(result.position.id)
        self.assertAlmostEqual(position.realized_pnl, 9.0)

    def test_partial_close_replaces_exchange_stop_for_remaining(self):
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.02, stop_price=49000.0
        )
        self.fake.price = 51000.0

        result = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 51000.0, quantity=0.01
        )

        self.assertTrue(result.success)
        position = self.db.get_open_position("trend_trail")
        self.assertAlmostEqual(position.quantity, 0.01)
        self.assertEqual(position.exchange_stop_id, "101")
        stops = [call for call in self.fake.calls if call[0] == "stop"]
        self.assertEqual(len(stops), 2)
        self.assertEqual(stops[-1], ("stop", "SELL", 49000.0, True))

    def test_stop_failure_closes_position_for_safety(self):
        self.fake.fail_stop = True

        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertIn(("market", "SELL", 0.01, True), self.fake.calls)

    def test_trailing_stop_replaces_exchange_stop(self):
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        updated = self.engine.update_trailing_stop("trend_trail", 49500.0)

        self.assertAlmostEqual(updated.stop_price, 49500.0)
        self.assertEqual(updated.exchange_stop_id, "101")
        self.assertIn(("cancel_stop", "BTCUSDT", "100"), self.fake.calls)

    def test_trailing_stop_keeps_local_stop_when_exchange_rejects(self):
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.fake.fail_stop = True

        updated = self.engine.update_trailing_stop("trend_trail", 49500.0)

        self.assertAlmostEqual(updated.stop_price, 49000.0)


class FuturesClientTests(unittest.TestCase):
    def test_unconfigured_client_returns_error(self):
        client = BinanceFuturesClient(Settings())
        self.assertFalse(client.test_connection()["success"])

    def test_client_uses_futures_demo_keys(self):
        factory = MagicMock()
        sdk = factory.return_value
        sdk.timestamp_offset = 0
        sdk.futures_time.return_value = {"serverTime": 1_700_000_000_000}
        sdk.futures_account.return_value = {"canTrade": True}
        sdk.futures_get_position_mode.return_value = {"dualSidePosition": False}

        settings = Settings(
            futures_api_key="fk" * 15,
            futures_api_secret="fs" * 15,
        )
        result = BinanceFuturesClient(settings, client_factory=factory).test_connection()

        self.assertTrue(result["success"])
        self.assertEqual(result["position_mode"], "one-way")
        factory.assert_called_once_with(
            "fk" * 15,
            "fs" * 15,
            {"timeout": 20},
            demo=True,
            ping=False,
        )

    def test_stop_market_uses_trigger_price_and_close_position(self):
        factory = MagicMock()
        sdk = factory.return_value
        sdk.timestamp_offset = 0
        sdk.futures_time.return_value = {"serverTime": 1_700_000_000_000}
        sdk.futures_create_algo_order.return_value = {"algoId": 7}

        client = BinanceFuturesClient(
            Settings(futures_api_key="fk" * 15, futures_api_secret="fs" * 15),
            client_factory=factory,
        )
        result = client.place_stop_market("BTCUSDT", "SELL", 49000.0)

        self.assertTrue(result["success"])
        kwargs = sdk.futures_create_algo_order.call_args.kwargs
        self.assertEqual(kwargs["type"], "STOP_MARKET")
        self.assertEqual(kwargs["side"], "SELL")
        self.assertEqual(kwargs["triggerPrice"], "49000")
        self.assertEqual(kwargs["closePosition"], "true")

    def test_demo_falls_back_to_shared_spot_key(self):
        factory = MagicMock()

        settings = Settings(
            binance_api_key="sk" * 15,
            binance_api_secret="ss" * 15,
        )
        client = BinanceFuturesClient(settings, client_factory=factory)

        self.assertTrue(client.is_configured())
        factory.assert_called_once_with(
            "sk" * 15,
            "ss" * 15,
            {"timeout": 20},
            ping=False,
            demo=True,
        )

    def test_testnet_does_not_reuse_spot_key(self):
        factory = MagicMock()

        settings = Settings(
            binance_environment="testnet",
            binance_api_key="sk" * 15,
            binance_api_secret="ss" * 15,
        )
        client = BinanceFuturesClient(settings, client_factory=factory)

        self.assertFalse(client.is_configured())
        factory.assert_not_called()

    def test_testnet_uses_testnet_environment_with_own_keys(self):
        factory = MagicMock()

        settings = Settings(
            binance_environment="testnet",
            futures_api_key="fk" * 15,
            futures_api_secret="fs" * 15,
        )
        BinanceFuturesClient(settings, client_factory=factory)

        factory.assert_called_once_with(
            "fk" * 15,
            "fs" * 15,
            {"timeout": 20},
            ping=False,
            testnet=True,
        )

    def test_parse_order_fill_sums_quote_commission(self):
        fill = BinanceFuturesClient.parse_order_fill(
            {
                "orderId": 1,
                "executedQty": "0.01",
                "avgPrice": "50000",
                "cumQuote": "500",
                "fills": [
                    {"commission": "0.2", "commissionAsset": "USDT"},
                    {"commission": "0.000001", "commissionAsset": "BTC"},
                ],
            },
            base_asset="BTC",
            quote_asset="USDT",
        )

        self.assertAlmostEqual(fill["executed_qty"], 0.01)
        self.assertAlmostEqual(fill["avg_price"], 50000.0)
        self.assertAlmostEqual(fill["fee_quote"], 0.25)


if __name__ == "__main__":
    unittest.main()
