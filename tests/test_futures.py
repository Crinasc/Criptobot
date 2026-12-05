"""Testes do cliente USD-M Futures e da execução long/short no motor."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from binance.exceptions import BinanceAPIException, BinanceRequestException

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient, clear_filters_cache


class FakeFuturesClient:
    """Cliente Futures em memória para testar o motor sem rede."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0, fail_stop: bool = False):
        self.price = price
        self.fail_stop = fail_stop
        self.calls = []
        self.client_order_ids = []
        self.stop_client_algo_ids = []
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

    def place_stop_market(
        self, symbol, side, stop_price, close_position=True, client_algo_id=None
    ):
        self.calls.append(("stop", side, stop_price, close_position))
        self.stop_client_algo_ids.append(client_algo_id)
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

    def test_demo_falls_back_to_shared_demo_key(self):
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

    def test_testnet_does_not_reuse_demo_key(self):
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


# ==================== retry com espera + cache de filtros (B4.1/I10) ====================
def _api_error(status_code: int, code: int, message: str):
    """BinanceAPIException com código e HTTP, como a Binance devolve."""
    response = MagicMock()
    response.text = f'{{"code": {code}, "msg": "{message}"}}'
    return BinanceAPIException(
        response, status_code, f'{{"code": {code}, "msg": "{message}"}}'
    )


def _futures_client_with_sdk(sdk, sleeps: list) -> BinanceFuturesClient:
    factory = MagicMock()
    factory.return_value = sdk
    sdk.timestamp_offset = 0
    sdk.futures_time.return_value = {"serverTime": 1_700_000_000_000}
    return BinanceFuturesClient(
        Settings(
            futures_api_key="fk" * 15,
            futures_api_secret="fs" * 15,
        ),
        client_factory=factory,
        sleep=sleeps.append,
    )


class FuturesRetryTests(unittest.TestCase):
    """Retry com espera crescente (B4.1/I10) e cache de filtros (I10)."""

    def setUp(self):
        clear_filters_cache()

    def tearDown(self):
        clear_filters_cache()

    def test_429_retries_once_and_succeeds_with_1s_wait(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = [
            _api_error(429, -1003, "Too many requests"),
            [{"asset": "USDT", "availableBalance": "100", "balance": "100"}],
        ]
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["free"], 100.0)
        self.assertEqual(sdk.futures_account_balance.call_count, 2)
        self.assertEqual(sleeps, [1.0])

    def test_timeout_retries_and_succeeds(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = [
            BinanceRequestException("timeout simulado"),
            [{"asset": "USDT", "availableBalance": "50", "balance": "50"}],
        ]
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["free"], 50.0)
        self.assertEqual(sdk.futures_account_balance.call_count, 2)
        self.assertEqual(sleeps, [1.0])

    def test_insufficient_balance_does_not_retry(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = _api_error(
            400, -2010, "Account has insufficient balance for requested action."
        )
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], -2010)
        self.assertEqual(sdk.futures_account_balance.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_invalid_order_does_not_retry(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = _api_error(
            400, -1013, "Filter failure: LOT_SIZE"
        )
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], -1013)
        self.assertEqual(sdk.futures_account_balance.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_persistent_429_stops_after_3_attempts(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = _api_error(
            429, -1003, "Too many requests"
        )
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], -1003)
        self.assertEqual(sdk.futures_account_balance.call_count, 3)
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_clock_error_still_syncs_and_retries_without_wait(self):
        sdk = MagicMock()
        sdk.futures_account_balance.side_effect = [
            _api_error(400, -1021, "Timestamp for this request is outside of the recvWindow."),
            [{"asset": "USDT", "availableBalance": "10", "balance": "10"}],
        ]
        sleeps: list = []
        client = _futures_client_with_sdk(sdk, sleeps)

        result = client.get_free_balance("USDT")

        self.assertTrue(result["success"])
        self.assertEqual(sdk.futures_account_balance.call_count, 2)
        self.assertEqual(sleeps, [])

    def test_filters_cache_is_shared_between_clients(self):
        sdk = MagicMock()
        sdk.futures_exchange_info.return_value = {
            "symbols": [
                {
                    "symbol": "BTCUSDT",
                    "baseAsset": "BTC",
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
                        {
                            "filterType": "LOT_SIZE",
                            "stepSize": "0.001",
                            "minQty": "0.001",
                        },
                        {
                            "filterType": "MARKET_LOT_SIZE",
                            "stepSize": "0.001",
                            "minQty": "0.001",
                        },
                        {"filterType": "MIN_NOTIONAL", "notional": "5"},
                    ],
                }
            ]
        }
        first = _futures_client_with_sdk(sdk, [])
        second = _futures_client_with_sdk(sdk, [])

        result_first = first.get_symbol_filters("BTCUSDT")
        result_second = second.get_symbol_filters("BTCUSDT")

        self.assertTrue(result_first["success"])
        self.assertEqual(result_first["data"], result_second["data"])
        self.assertEqual(sdk.futures_exchange_info.call_count, 1)

    def test_filters_cache_expires_after_1h(self):
        sdk = MagicMock()
        sdk.futures_exchange_info.return_value = {"symbols": []}
        client = _futures_client_with_sdk(sdk, [])

        self.assertFalse(client.get_symbol_filters("BTCUSDT")["success"])
        self.assertEqual(sdk.futures_exchange_info.call_count, 1)
        # Preenche o cache com um dado velho (mais de 1h) e confirma refetch.
        import time as _time

        import cryptobot_lab.futures_client as futures_module

        futures_module._filters_cache["BTCUSDT"] = (
            _time.monotonic() - 3601,
            {"symbol": "BTCUSDT"},
        )
        self.assertFalse(client.get_symbol_filters("BTCUSDT")["success"])
        self.assertEqual(sdk.futures_exchange_info.call_count, 2)


if __name__ == "__main__":
    unittest.main()
