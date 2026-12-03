import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from cryptobot_lab.database import Database, Settings


ROOT = Path(__file__).resolve().parents[1]


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"CRYPTOBOT_DATA_DIR": self.temporary.name})
        self.environment.start()
        self.app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()

    def tearDown(self):
        logger = logging.getLogger("cryptobot_lab")
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        self.environment.stop()
        self.temporary.cleanup()

    def test_all_menu_pages_render_without_exceptions(self):
        self.assertFalse(self.app.exception)
        for page in ("Dashboard", "Estratégias", "Histórico", "Configurações"):
            with self.subTest(page=page):
                self.app.sidebar.radio[0].set_value(page).run()
                self.assertFalse(self.app.exception)
                self.assertFalse(self.app.error)
                self.assertEqual(self.app.title[0].value, page)

    @patch("cryptobot_lab.pages.settings.BinanceClient.test_connection", return_value={"success": True, "message": "Conectado ao Binance Demo com sucesso."})
    def test_save_and_test_shows_connected_across_sessions(self, _mock_test):
        self.app.sidebar.radio[0].set_value("Configurações").run()
        self.app.text_input[0].set_value("k" * 30)
        self.app.text_input[1].set_value("s" * 30)
        self.app.button[0].click().run()

        self.assertFalse(self.app.exception)
        self.assertTrue(any("Conectado" in item.value for item in self.app.success))

        reopened = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        reopened.sidebar.radio[0].set_value("Configurações").run()
        self.assertTrue(any("Conectado" in item.value for item in reopened.success))

    @patch(
        "cryptobot_lab.pages.settings.BinanceClient.test_connection",
        return_value={"success": False, "message": "Erro da Binance: Invalid API-key", "error_code": -2015},
    )
    def test_failed_connection_shows_error_and_disconnected_status(self, _mock_test):
        self.app.sidebar.radio[0].set_value("Configurações").run()
        self.app.text_input[0].set_value("k" * 30)
        self.app.text_input[1].set_value("s" * 30)
        self.app.button[0].click().run()

        self.assertFalse(self.app.exception)
        self.assertTrue(any("Não foi possível conectar" in item.value for item in self.app.error))
        self.assertTrue(any("Desconectado" in item.value for item in self.app.warning))

    def test_invalid_keys_show_error_without_saving(self):
        self.app.sidebar.radio[0].set_value("Configurações").run()
        self.app.text_input[0].set_value("curta")
        self.app.text_input[1].set_value("s" * 30)
        self.app.button[0].click().run()

        self.assertFalse(self.app.exception)
        self.assertIn("20 caracteres", self.app.error[0].value)
        database = Database(Path(self.temporary.name) / "cryptobot.sqlite3")
        self.assertEqual(database.load_settings(), Settings())

    @patch(
        "cryptobot_lab.pages.dashboard.BinanceClient.get_dashboard_snapshot",
        return_value={
            "success": True,
            "data": {
                "can_trade": True,
                "balances": {
                    "USDT": {"free": 5000.0, "locked": 0.0, "total": 5000.0},
                    "BTC": {"free": 0.25, "locked": 0.0, "total": 0.25},
                },
                "btc_usdt_price": 100000.0,
                "ticker_24h": {
                    "last_price": 100000.0,
                    "change_percent": 1.25,
                    "high_24h": 101000.0,
                    "low_24h": 98500.0,
                    "volume_24h": 1234.5,
                },
            },
        },
    )
    def test_dashboard_displays_usdt_and_btc_when_connected(self, _mock_snapshot):
        database = Database(Path(self.temporary.name) / "cryptobot.sqlite3")
        database.save_settings(Settings("k" * 30, "s" * 30, True, "02/12/2026 14:33:44"))

        # Reset wallet to known state
        from cryptobot_lab.engine import SimulatedWalletManager
        SimulatedWalletManager(database).set_initial_capital(10000.0)

        connected_app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        self.assertFalse(connected_app.exception)
        metrics = {metric.label: metric.value for metric in connected_app.metric}

        # Verifica métricas da carteira simulada (novas)
        self.assertIn("Capital Inicial", metrics)
        self.assertIn("Saldo Disponível", metrics)
        self.assertIn("Capital Investido", metrics)
        self.assertIn("Patrimônio Total", metrics)
        self.assertIn("P&L Realizado", metrics)
        self.assertIn("P&L Não Realizado", metrics)
        self.assertIn("Retorno Total", metrics)

        # Verifica métricas da conta Binance (ainda presentes)
        self.assertIn("Saldo USDT (Demo)", metrics)
        self.assertIn("Saldo BTC (Demo)", metrics)
        self.assertIn("Negociação (Trade)", metrics)


if __name__ == "__main__":
    unittest.main()
