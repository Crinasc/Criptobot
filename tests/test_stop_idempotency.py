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

from cryptobot_lab.data.database import Database, Position, Settings
from cryptobot_lab.core.engine import ExecutionEngine

try:
    from tests.conftest import FakeFuturesClient
except ImportError:  # unittest discover -s tests
    from conftest import FakeFuturesClient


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
