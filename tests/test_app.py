import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from cryptobot_lab.data.database import Database, Position, Settings, Trade


ROOT = Path(__file__).resolve().parents[1]

PAGE_SCRIPT = """
from pathlib import Path
import logging
import os

from cryptobot_lab.data.database import Database

base = Path(os.environ["CRYPTOBOT_DATA_DIR"])
db = Database(base / "cryptobot.sqlite3")
db.initialize()

{body}
"""


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"CRYPTOBOT_DATA_DIR": self.temporary.name})
        self.environment.start()
        self.db = Database(Path(self.temporary.name) / "cryptobot.sqlite3")
        self.db.initialize()

    def tearDown(self):
        from cryptobot_lab.exchange.auto_sync import stop_auto_sync

        stop_auto_sync(self.db)
        logger = logging.getLogger("cryptobot_lab")
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        self.environment.stop()
        self.temporary.cleanup()

    def _run_page(self, body: str) -> AppTest:
        script = PAGE_SCRIPT.format(body=body)
        return AppTest.from_string(script, default_timeout=30).run()

    def test_dashboard_renders_without_fake_data(self):
        self.db.save_settings(
            Settings(
                binance_api_key="k" * 30,
                binance_api_secret="s" * 30,
                binance_connected=True,
                binance_environment="demo",
            )
        )
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position_id = self.db.create_position(
            Position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.01,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=51000.0,
                stop_price=49000.0,
                strategy_id="ema_trend",
                status="closed",
                opened_at=now,
                closed_at=now,
                realized_pnl=9.9,
                fees_paid=0.1,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="buy",
                quantity=0.01,
                price=50000.0,
                fee=0.05,
                is_entry=True,
                executed_at=now,
                strategy_id="ema_trend",
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="sell",
                quantity=0.01,
                price=51000.0,
                fee=0.05,
                is_entry=False,
                executed_at=now,
                strategy_id="ema_trend",
            )
        )

        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)

        body = " ".join(item.value for item in app.markdown)
        self.assertIn("Saldo total", body)
        self.assertIn("BTC/USDT", body)
        self.assertNotIn("ilustrativ", body.lower())

    def test_dashboard_shows_open_positions_with_live_price(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position_id = self.db.create_position(
            Position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.01,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=51000.0,
                stop_price=49000.0,
                strategy_id="trend_trail",
                status="open",
                opened_at=now,
                fees_paid=0.05,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="buy",
                quantity=0.01,
                price=50000.0,
                fee=0.05,
                is_entry=True,
                executed_at=now,
                strategy_id="trend_trail",
            )
        )

        app = self._run_page(
            "from cryptobot_lab.ui.pages.dashboard import dashboard\n"
            "dashboard(db.load_settings(), db)\n"
        )
        self.assertFalse(app.exception)
        self.assertFalse(app.error)

        body = " ".join(item.value for item in app.markdown)
        self.assertIn("Posições abertas", body)
        self.assertIn("trend_trail", body)
        self.assertTrue(
            any("entrada 50.000,00" in item.value for item in app.caption)
        )
        self.assertTrue(
            any("51.000,00" in item.value for item in app.metric)
        )
        self.assertTrue(
            any("49.000,00" in item.value for item in app.metric)
        )

    def test_transactions_page_shows_only_database_trades(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position_id = self.db.create_position(
            Position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.001,
                entry_price=60000.0,
                avg_entry_price=60000.0,
                current_price=61000.0,
                stop_price=59000.0,
                strategy_id="ema_trend",
                status="closed",
                opened_at=now,
                closed_at=now,
                realized_pnl=0.95,
                fees_paid=0.05,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="sell",
                quantity=0.001,
                price=61000.0,
                fee=0.06,
                is_entry=False,
                executed_at=now,
                strategy_id="ema_trend",
            )
        )

        app = self._run_page(
            "from cryptobot_lab.ui.pages.transactions import transactions\n"
            "transactions(db)\n"
        )
        self.assertFalse(app.exception)
        self.assertFalse(app.error)

        body = " ".join(item.value for item in app.markdown)
        self.assertIn("BTC/USDT", body)
        self.assertNotIn("ETH/USDT", body)
        self.assertNotIn("SOL/USDT", body)

    def test_partial_position_transaction_rows_split_realized_and_open_pnl(self):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position_id = self.db.create_position(
            Position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.1,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=51000.0,
                stop_price=49000.0,
                strategy_id="trend_trail",
                status="open",
                opened_at=now,
                realized_pnl=90.0,
                fees_paid=15.0,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="buy",
                quantity=0.2,
                price=50000.0,
                fee=10.0,
                total_cost=10.0,
                is_entry=True,
                executed_at=now,
                strategy_id="trend_trail",
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="sell",
                quantity=0.1,
                price=51000.0,
                fee=5.0,
                total_cost=5.0,
                is_entry=False,
                executed_at=now,
                strategy_id="trend_trail",
            )
        )

        from cryptobot_lab.data.transaction_view import load_transaction_rows

        rows = load_transaction_rows(self.db)
        buy_row = next(row for row in rows if row["side"] == "buy")
        sell_row = next(row for row in rows if row["side"] == "sell")

        self.assertAlmostEqual(buy_row["pnl"], 95.0)
        self.assertAlmostEqual(sell_row["pnl"], 90.0)

    @patch(
        "cryptobot_lab.ui.pages.settings.BinanceFuturesClient.test_connection",
        return_value={
            "success": True,
            "can_trade": True,
            "message": "Conectado e com permissão de negociação.",
        },
    )
    def test_save_and_test_shows_connected(self, _mock_test):
        app = self._run_page(
            "from cryptobot_lab.ui.pages.settings import settings\n"
            "settings(db, db.load_settings(), logging.getLogger('test'))\n"
        )
        app.text_input[0].set_value("k" * 30)
        app.text_input[1].set_value("s" * 30)
        app.button[0].click().run()

        self.assertFalse(app.exception)
        self.assertTrue(
            any("sucesso" in item.value.lower() for item in app.success)
        )
        saved = Database(Path(self.temporary.name) / "cryptobot.sqlite3").load_settings()
        self.assertTrue(saved.binance_connected)

    @patch(
        "cryptobot_lab.ui.pages.settings.BinanceFuturesClient.test_connection",
        return_value={
            "success": False,
            "message": "Erro da Binance: Invalid API-key",
            "error_code": -2015,
        },
    )
    def test_failed_connection_shows_error(self, _mock_test):
        app = self._run_page(
            "from cryptobot_lab.ui.pages.settings import settings\n"
            "settings(db, db.load_settings(), logging.getLogger('test'))\n"
        )
        app.text_input[0].set_value("k" * 30)
        app.text_input[1].set_value("s" * 30)
        app.button[0].click().run()

        self.assertFalse(app.exception)
        self.assertTrue(any("Não foi possível conectar" in item.value for item in app.error))
        self.assertTrue(any("Chave inválida" in item.value for item in app.warning))

    def test_invalid_keys_show_error_without_saving(self):
        app = self._run_page(
            "from cryptobot_lab.ui.pages.settings import settings\n"
            "settings(db, db.load_settings(), logging.getLogger('test'))\n"
        )
        app.text_input[0].set_value("curta")
        app.text_input[1].set_value("s" * 30)
        app.button[0].click().run()

        self.assertFalse(app.exception)
        self.assertIn("20 caracteres", app.error[0].value)
        saved = Database(Path(self.temporary.name) / "cryptobot.sqlite3").load_settings()
        self.assertFalse(saved.binance_connected)
        self.assertEqual(saved.binance_api_key, "")


if __name__ == "__main__":
    unittest.main()
