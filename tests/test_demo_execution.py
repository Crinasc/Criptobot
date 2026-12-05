"""Testes da execução real na Binance Demo (com cliente falso, sem rede)."""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database
from cryptobot_lab.engine import ExecutionEngine

STEP = 0.00001


class FakeDemoClient:
    """Simula a conta Demo da Binance em memória."""

    def __init__(self, settings, price: float = 50000.0, usdt: float = 5000.0):
        self.settings = settings
        self.price = price
        self.usdt = usdt
        self.btc = 0.0
        self.buy_count = 0
        self.sell_count = 0
        self.client_order_ids = []

    def is_configured(self) -> bool:
        return True

    def get_symbol_filters(self, symbol: str = "BTCUSDT") -> dict:
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "status": "TRADING",
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "step_size": STEP,
                "min_qty": STEP,
                "min_notional": 5.0,
            },
        }

    def get_balances(self, assets=("USDT", "BTC")) -> dict:
        data = {
            "USDT": {"free": self.usdt, "locked": 0.0, "total": self.usdt},
            "BTC": {"free": self.btc, "locked": 0.0, "total": self.btc},
        }
        return {"success": True, "data": {asset: data[asset] for asset in assets}}

    def place_market_buy(
        self, symbol: str, quote_amount: float, new_client_order_id=None
    ) -> dict:
        self.buy_count += 1
        self.client_order_ids.append(new_client_order_id)
        qty = quote_amount / self.price
        fee = qty * 0.001
        net = qty - fee
        self.btc += net
        self.usdt -= quote_amount
        return {
            "success": True,
            "order": {
                "orderId": 1000 + self.buy_count,
                "clientOrderId": new_client_order_id or f"fake-buy-{self.buy_count}",
                "status": "FILLED",
                "executedQty": f"{qty:.8f}",
                "cummulativeQuoteQty": f"{quote_amount:.8f}",
                "transactTime": 1_700_000_000_000 + self.buy_count,
                "fills": [{"commission": f"{fee:.8f}", "commissionAsset": "BTC"}],
            },
        }

    def place_market_sell(
        self, symbol: str, quantity: float, new_client_order_id=None
    ) -> dict:
        self.sell_count += 1
        self.client_order_ids.append(new_client_order_id)
        proceeds = quantity * self.price
        fee = proceeds * 0.001
        self.btc -= quantity
        self.usdt += proceeds - fee
        return {
            "success": True,
            "order": {
                "orderId": 2000 + self.sell_count,
                "clientOrderId": new_client_order_id or f"fake-sell-{self.sell_count}",
                "status": "FILLED",
                "executedQty": f"{quantity:.8f}",
                "cummulativeQuoteQty": f"{proceeds:.8f}",
                "transactTime": 1_700_000_100_000 + self.sell_count,
                "fills": [{"commission": f"{fee:.8f}", "commissionAsset": "USDT"}],
            },
        }

    parse_order_fill = staticmethod(BinanceClient.parse_order_fill)


class DemoExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.fake = FakeDemoClient(None)
        self.engine = ExecutionEngine(
            self.db, demo_client_factory=lambda settings: self.fake
        )

    def test_simulated_mode_does_not_call_demo_client(self):
        def explode(settings):
            raise AssertionError("cliente Demo não deve ser criado no modo simulado")

        engine = ExecutionEngine(self.db, demo_client_factory=explode)
        result = engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, usdt_amount=100.0, stop_price=49000.0
        )
        self.assertTrue(result.success)
        self.assertEqual(self.fake.buy_count, 0)

    def test_demo_buy_uses_real_fill_and_syncs_wallet(self):
        self.db.set_execution_mode("demo")

        result = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, usdt_amount=100.0, stop_price=49000.0
        )

        self.assertTrue(result.success, result.message)
        self.assertEqual(self.fake.buy_count, 1)
        position = self.db.get_open_position("ema_trend")
        self.assertIsNotNone(position)
        # 100 USDT / 50000 = 0.002 BTC; 0.1% de taxa em BTC => ~0.001998 BTC
        # líquido, arredondado para o step negociável => 0.00199 BTC.
        self.assertAlmostEqual(position.quantity, 0.00199, places=8)
        self.assertAlmostEqual(position.avg_entry_price, 50000.0, places=2)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(wallet.available_balance, 4900.0, places=2)
        self.assertAlmostEqual(wallet.invested_capital, 99.5, places=2)

        trades = self.db.get_all_trades()
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].side, "buy")
        self.assertEqual(trades[0].cost_breakdown["mode"], "demo")

    def test_demo_sell_closes_position_and_records_realized_pnl(self):
        self.db.set_execution_mode("demo")
        self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, usdt_amount=100.0, stop_price=49000.0
        )

        result = self.engine.execute_sell(
            "ema_trend", "BTCUSDT", 50000.0, close_position=True
        )

        self.assertTrue(result.success, result.message)
        self.assertEqual(self.fake.sell_count, 1)
        self.assertIsNone(self.db.get_open_position("ema_trend"))

        trades = self.db.get_all_trades()
        self.assertEqual([trade.side for trade in trades], ["sell", "buy"])
        # Sem variação de preço, o resultado é apenas o custo das taxas.
        self.assertLess(trades[0].price, 50000.01)
        wallet = self.db.load_wallet()
        self.assertAlmostEqual(wallet.available_balance, 4999.4, places=1)

    def test_demo_buy_respects_available_balance_and_min_notional(self):
        self.db.set_execution_mode("demo")
        self.fake.usdt = 3.0

        result = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, usdt_amount=100.0, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIn("mínimo", result.message.lower())
        self.assertEqual(self.fake.buy_count, 0)


if __name__ == "__main__":
    unittest.main()
