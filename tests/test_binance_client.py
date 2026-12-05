import unittest
from unittest.mock import MagicMock

from binance.exceptions import BinanceAPIException

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Settings


def _api_error(code: int, message: str) -> BinanceAPIException:
    response = MagicMock()
    response.status_code = 400
    response.text = f'{{"code": {code}, "msg": "{message}"}}'
    return BinanceAPIException(response, 400, response.text)


class BinanceClientTests(unittest.TestCase):
    def test_unconfigured_client_returns_error(self):
        client = BinanceClient(Settings())
        result = client.test_connection()
        self.assertFalse(result["success"])

    def test_client_uses_binance_demo(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {"canTrade": True}

        settings = Settings("k" * 25, "s" * 25)
        client = BinanceClient(settings, client_factory=factory)
        result = client.test_connection()

        self.assertTrue(result["success"])
        self.assertTrue(result["can_trade"])
        factory.assert_called_once_with(
            "k" * 25,
            "s" * 25,
            {"timeout": 20},
            demo=True,
            ping=False,
        )
        mock_sdk.ping.assert_called_once()
        mock_sdk.get_account.assert_called_once()

    def test_read_only_credentials_are_reported_as_connected_without_trade_permission(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {"canTrade": False}

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).test_connection()

        self.assertTrue(result["success"])
        self.assertFalse(result["can_trade"])
        self.assertIn("leitura", result["message"])

    def test_retries_once_on_timestamp_error_1021(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.side_effect = [_api_error(-1021, "Timestamp outside recvWindow"), {"canTrade": True}]

        client = BinanceClient(Settings("k" * 25, "s" * 25), client_factory=factory)
        result = client.test_connection()

        self.assertTrue(result["success"])
        self.assertEqual(mock_sdk.get_account.call_count, 2)

    def test_returns_api_error_code_when_rejected(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.side_effect = _api_error(-2015, "Invalid API-key")

        client = BinanceClient(Settings("k" * 25, "s" * 25), client_factory=factory)
        result = client.test_connection()

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], -2015)

    def test_dashboard_snapshot_returns_usdt_btc_and_ticker_24h(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {
            "canTrade": True,
            "balances": [
                {"asset": "USDT", "free": "10000.50", "locked": "250.00"},
                {"asset": "BTC", "free": "0.50000000", "locked": "0.10000000"},
                {"asset": "ETH", "free": "5.0", "locked": "0.0"},
            ],
        }
        mock_sdk.get_ticker.return_value = {
            "lastPrice": "95000.00",
            "priceChangePercent": "2.45",
            "highPrice": "96200.00",
            "lowPrice": "92800.00",
            "volume": "14320.50",
        }

        client = BinanceClient(Settings("k" * 25, "s" * 25), client_factory=factory)
        result = client.get_dashboard_snapshot()

        self.assertTrue(result["success"])
        data = result["data"]
        self.assertTrue(data["can_trade"])
        self.assertEqual(data["balances"]["USDT"]["total"], 10250.50)
        self.assertAlmostEqual(data["balances"]["BTC"]["total"], 0.6)
        self.assertEqual(data["btc_usdt_price"], 95000.0)
        self.assertEqual(data["ticker_24h"]["change_percent"], 2.45)

    def test_dashboard_snapshot_handles_missing_assets_and_ticker_failure(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {"canTrade": False, "balances": []}
        mock_sdk.get_ticker.side_effect = RuntimeError("ticker offline")

        client = BinanceClient(Settings("k" * 25, "s" * 25), client_factory=factory)
        result = client.get_dashboard_snapshot()

        self.assertTrue(result["success"])
        data = result["data"]
        self.assertFalse(data["can_trade"])
        self.assertEqual(data["balances"]["USDT"]["total"], 0.0)
        self.assertEqual(data["balances"]["BTC"]["total"], 0.0)
        self.assertIsNone(data["btc_usdt_price"])
        self.assertIsNone(data["ticker_24h"])

    def test_get_trade_history_groups_fills_by_order(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_my_trades.return_value = [
            {
                "orderId": 100,
                "price": "50000.0",
                "qty": "0.01",
                "quoteQty": "500.0",
                "commission": "0.00001",
                "commissionAsset": "BTC",
                "time": 1_700_000_000_000,
                "isBuyer": True,
                "isMaker": False,
            },
            {
                "orderId": 100,
                "price": "50100.0",
                "qty": "0.01",
                "quoteQty": "501.0",
                "commission": "0.5",
                "commissionAsset": "USDT",
                "time": 1_700_000_001_000,
                "isBuyer": True,
                "isMaker": False,
            },
            {
                "orderId": 200,
                "price": "51000.0",
                "qty": "0.02",
                "quoteQty": "1020.0",
                "commission": "1.02",
                "commissionAsset": "USDT",
                "time": 1_700_000_300_000,
                "isBuyer": False,
                "isMaker": True,
            },
        ]

        client = BinanceClient(Settings("k" * 25, "s" * 25), client_factory=factory)
        result = client.get_trade_history("BTCUSDT")

        self.assertTrue(result["success"])
        orders = {order["order_id"]: order for order in result["data"]}
        self.assertEqual(set(orders), {"100", "200"})
        self.assertAlmostEqual(orders["100"]["quantity"], 0.02)
        self.assertAlmostEqual(orders["100"]["price"], 50050.0)
        # Taxa em BTC convertida pelo preço do fill + taxa já em USDT.
        self.assertAlmostEqual(orders["100"]["fee_quote"], 1.0)
        self.assertEqual(orders["100"]["side"], "buy")
        self.assertEqual(orders["200"]["side"], "sell")
        self.assertTrue(orders["200"]["is_maker"])
        mock_sdk.get_my_trades.assert_called_once_with(
            recvWindow=60000, symbol="BTCUSDT", limit=1000
        )

    def test_get_trade_history_reports_unconfigured_client(self):
        result = BinanceClient(Settings()).get_trade_history("BTCUSDT")
        self.assertFalse(result["success"])

    def test_symbol_filters_include_market_lot_rules(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.get_symbol_info.return_value = {
            "symbol": "BTCUSDT",
            "status": "TRADING",
            "baseAsset": "BTC",
            "quoteAsset": "USDT",
            "filters": [
                {
                    "filterType": "LOT_SIZE",
                    "minQty": "0.00001",
                    "maxQty": "9000",
                    "stepSize": "0.00001",
                },
                {
                    "filterType": "MARKET_LOT_SIZE",
                    "minQty": "0.0001",
                    "maxQty": "1000",
                    "stepSize": "0.0001",
                },
                {"filterType": "NOTIONAL", "minNotional": "5"},
            ],
        }

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).get_symbol_filters("BTCUSDT")

        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["step_size"], 0.00001)
        self.assertEqual(result["data"]["market_step_size"], 0.0001)
        self.assertEqual(result["data"]["market_min_qty"], 0.0001)

    def test_get_asset_balances_only_returns_positive_assets(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {
            "balances": [
                {"asset": "USDT", "free": "100", "locked": "0"},
                {"asset": "BTC", "free": "0.5", "locked": "0.25"},
                {"asset": "ETH", "free": "0", "locked": "0"},
            ]
        }

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).get_asset_balances()

        self.assertTrue(result["success"])
        self.assertEqual(result["data"], {"USDT": 100.0, "BTC": 0.75})

    def test_get_account_overview_values_balances_in_usdt(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {
            "balances": [
                {"asset": "USDT", "free": "1000", "locked": "0"},
                {"asset": "BTC", "free": "0.5", "locked": "0.1"},
                {"asset": "ETH", "free": "0", "locked": "0"},
            ]
        }
        mock_sdk.get_all_tickers.return_value = [
            {"symbol": "BTCUSDT", "price": "50000"}
        ]

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).get_account_overview()

        self.assertTrue(result["success"])
        data = result["data"]
        # 1000 USDT + 0.6 BTC * 50000.
        self.assertAlmostEqual(data["total_usdt"], 31000.0)
        self.assertAlmostEqual(data["available_usdt"], 26000.0)
        self.assertAlmostEqual(data["cash_usdt"], 1000.0)
        self.assertAlmostEqual(data["invested_usdt"], 30000.0)
        self.assertAlmostEqual(data["balances"]["BTC"]["value_usdt"], 30000.0)
        self.assertNotIn("ETH", data["balances"])
        self.assertEqual(data["unpriced_assets"], [])
        mock_sdk.get_all_tickers.assert_called_once()

    def test_get_account_overview_converts_inverse_fiat_pairs(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {
            "balances": [
                {"asset": "BRL", "free": "100", "locked": "0"},
                {"asset": "USD", "free": "50", "locked": "0"},
            ]
        }
        # USDTBRL = 5 -> 1 BRL vale 0,20 USDT.
        mock_sdk.get_all_tickers.return_value = [
            {"symbol": "USDTBRL", "price": "5.0"}
        ]

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).get_account_overview()

        data = result["data"]
        self.assertAlmostEqual(data["total_usdt"], 70.0)
        self.assertAlmostEqual(data["cash_usdt"], 50.0)
        self.assertAlmostEqual(data["invested_usdt"], 20.0)
        self.assertAlmostEqual(data["balances"]["BRL"]["value_usdt"], 20.0)
        self.assertEqual(data["unpriced_assets"], [])

    def test_get_account_overview_converts_via_btc_and_reports_unpriced(self):
        factory = MagicMock()
        mock_sdk = factory.return_value
        mock_sdk.timestamp_offset = 0
        mock_sdk.get_server_time.return_value = {"serverTime": 1_700_000_000_000}
        mock_sdk.get_account.return_value = {
            "balances": [
                {"asset": "JPY", "free": "1000000", "locked": "0"},
                {"asset": "MYSTERY", "free": "5", "locked": "0"},
            ]
        }
        # 1 BTC = 50.000 USDT = 10.000.000 JPY -> 1 JPY = 0,005 USDT.
        mock_sdk.get_all_tickers.return_value = [
            {"symbol": "BTCUSDT", "price": "50000"},
            {"symbol": "BTCJPY", "price": "10000000"},
        ]

        result = BinanceClient(
            Settings("k" * 25, "s" * 25), client_factory=factory
        ).get_account_overview()

        data = result["data"]
        self.assertAlmostEqual(data["total_usdt"], 5000.0)
        self.assertAlmostEqual(data["balances"]["JPY"]["value_usdt"], 5000.0)
        self.assertEqual(
            data["unpriced_assets"],
            [{"asset": "MYSTERY", "quantity": 5.0}],
        )


if __name__ == "__main__":
    unittest.main()
