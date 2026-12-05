"""Testes da idempotência do stop Futures (N1) e da limpeza de órfãos (S2.3).

Cobre: retry após resposta perdida reutiliza o stop já criado em vez de
criar um segundo; retry após falha de verdade usa o mesmo clientAlgoId;
a abertura envia o stop com clientAlgoId único.

Todos os testes usam clientes falsos em memória; nenhuma ordem real é
enviada e nada toca a rede.
"""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.database import Database, Position, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient


class FakeFuturesClient:
    """Conta USD-M Futures em memória, com perda de resposta no stop."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0):
        self.price = price
        self.calls = []
        self.stop_client_algo_ids = []
        self.open_stops = []  # [{"algoId", "triggerPrice", "clientAlgoId"}]
        self.lose_first_stop_response = False
        self.fail_first_stop = False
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
        return {"success": True}

    def get_free_balance(self, asset: str = "USDT"):
        return {"success": True, "data": {"free": 10000.0, "total": 10000.0}}

    def get_position(self, symbol):
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "positionAmt": "0",
                "entryPrice": "0",
                "markPrice": str(self.price),
                "updateTime": 1_700_000_000_000,
            },
        }

    def get_open_algo_orders(self, symbol):
        return {"success": True, "orders": list(self.open_stops)}

    def cancel_algo_order(self, symbol, algo_id):
        self.calls.append(("cancel_stop", symbol, str(algo_id)))
        self.open_stops = [
            item for item in self.open_stops if str(item.get("algoId")) != str(algo_id)
        ]
        return {"success": True}

    def place_market_order(
        self, symbol, side, quantity, reduce_only=False, new_client_order_id=None
    ):
        self.calls.append(("market", side, quantity, reduce_only))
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
        if self.fail_first_stop:
            self.fail_first_stop = False
            return {"success": False, "message": "stop recusado"}
        stop_id = self._next_stop
        self._next_stop += 1
        self.open_stops.append(
            {
                "algoId": stop_id,
                "triggerPrice": stop_price,
                "clientAlgoId": client_algo_id,
            }
        )
        if self.lose_first_stop_response:
            self.lose_first_stop_response = False
            # O stop FOI criado na Binance, mas a resposta se perdeu.
            return {"success": False, "message": "timeout simulado"}
        return {"success": True, "order": {"algoId": stop_id}}


def _futures_settings():
    return Settings(
        execution_mode="demo",
        execution_product="usdm_futures",
        futures_api_key="fake-futures-api-key-123456",
        futures_api_secret="fake-futures-api-secret-123456",
        futures_connected=True,
        futures_can_trade=True,
    )


class StopIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "stop.db")
        self.db.initialize()
        self.db.save_settings(_futures_settings())
        self.fake = FakeFuturesClient()
        self.engine = ExecutionEngine(
            self.db, futures_client_factory=lambda settings: self.fake
        )

    def test_retry_after_lost_response_reuses_existing_stop(self):
        """Resposta perdida: o retry encontra o stop criado e não cria outro."""
        self.fake.lose_first_stop_response = True

        result = self.engine._place_stop_market_with_retry(
            self.fake, "BTCUSDT", "SELL", 49000.0
        )

        self.assertTrue(result["success"])
        self.assertTrue(result.get("reused"))
        self.assertEqual(result["order"]["algoId"], 100)
        # Só UMA criação de stop, apesar da retentativa.
        self.assertEqual(len(self.fake.open_stops), 1)
        self.assertEqual(
            len([call for call in self.fake.calls if call[0] == "stop"]), 1
        )

    def test_retry_after_real_failure_uses_same_client_algo_id(self):
        """Falha de verdade: o retry usa o mesmo clientAlgoId da tentativa."""
        self.fake.fail_first_stop = True

        result = self.engine._place_stop_market_with_retry(
            self.fake, "BTCUSDT", "SELL", 49000.0
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["order"]["algoId"], 100)
        self.assertEqual(len(self.fake.open_stops), 1)
        self.assertEqual(len(self.fake.stop_client_algo_ids), 2)
        first, second = self.fake.stop_client_algo_ids
        self.assertTrue(first.startswith("nxbs"))
        self.assertEqual(first, second)

    def test_open_sends_stop_with_unique_client_algo_id(self):
        """A abertura envia o stop com clientAlgoId único e guarda o algoId."""
        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertTrue(result.success)
        self.assertEqual(len(self.fake.stop_client_algo_ids), 1)
        self.assertTrue(self.fake.stop_client_algo_ids[0].startswith("nxbs"))
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.exchange_stop_id, "100")

    def test_two_openings_use_different_client_algo_ids(self):
        """Cada tentativa de stop tem seu próprio clientAlgoId."""
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        position = self.db.get_open_position("trend_trail")
        self.db.update_position(
            Position(**{**position.__dict__, "status": "closed"})
        )
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertEqual(len(self.fake.stop_client_algo_ids), 2)
        first, second = self.fake.stop_client_algo_ids
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
