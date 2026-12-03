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
        factory.assert_called_once_with(
            "k" * 25,
            "s" * 25,
            {"timeout": 20},
            demo=True,
            ping=False,
        )
        mock_sdk.ping.assert_called_once()
        mock_sdk.get_account.assert_called_once()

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


if __name__ == "__main__":
    unittest.main()
