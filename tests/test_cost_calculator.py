"""Testes para CostCalculator e integração com BinanceClient."""

import unittest
from unittest.mock import MagicMock, patch

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.cost_calculator import (
    CommissionInfo,
    BookTickerInfo,
    DepthInfo,
    CostCalculator,
)
from cryptobot_lab.database import Settings


class CostCalculatorTests(unittest.TestCase):
    def setUp(self):
        self.commission = CommissionInfo(
            symbol="BTCUSDT",
            maker_commission=0.001,
            taker_commission=0.001,
            buyer_commission=0.001,
            seller_commission=0.001,
            discount_enabled_account=True,
            discount_enabled_symbol=True,
            discount_asset="BNB",
            discount_rate=0.25,
        )
        self.book_ticker = BookTickerInfo(
            symbol="BTCUSDT",
            bid_price=50000.0,
            bid_qty=1.5,
            ask_price=50010.0,
            ask_qty=2.0,
            spread=10.0,
            spread_pct=0.02,
            mid_price=50005.0,
        )
        self.depth = DepthInfo(
            symbol="BTCUSDT",
            bids=[(50000.0, 1.0), (49990.0, 2.0), (49980.0, 3.0)],
            asks=[(50010.0, 1.0), (50020.0, 2.0), (50030.0, 3.0)],
            estimate_avg_price=lambda levels, qty: self._estimate_avg(levels, qty),
        )
        self.calculator = CostCalculator(self.commission, self.book_ticker, self.depth)

    def _estimate_avg(self, levels: list[tuple[float, float]], target_qty: float) -> float | None:
        remaining = target_qty
        total_cost = 0.0
        total_qty = 0.0
        for price, qty in levels:
            take = min(qty, remaining)
            total_cost += take * price
            total_qty += take
            remaining -= take
            if remaining <= 0:
                break
        return total_cost / total_qty if total_qty > 0 else None

    def test_effective_commission_with_discount(self):
        """Comissão efetiva deve aplicar desconto BNB quando habilitado."""
        eff = self.commission.effective_commission(is_maker=False, is_buyer=True)
        self.assertAlmostEqual(eff, 0.001 * 0.75)  # 0.001 * (1 - 0.25)

    def test_effective_commission_without_discount(self):
        """Sem desconto, comissão deve ser a base."""
        commission_no_discount = CommissionInfo(
            symbol="BTCUSDT",
            maker_commission=0.001,
            taker_commission=0.001,
            buyer_commission=0.001,
            seller_commission=0.001,
            discount_enabled_account=False,
            discount_enabled_symbol=False,
            discount_asset="BNB",
            discount_rate=0.25,
        )
        eff = commission_no_discount.effective_commission(is_maker=False, is_buyer=True)
        self.assertAlmostEqual(eff, 0.001)

    def test_maker_vs_taker_commission(self):
        """Maker deve usar maker_commission, taker deve usar taker_commission."""
        maker_eff = self.commission.effective_commission(is_maker=True, is_buyer=True)
        taker_eff = self.commission.effective_commission(is_maker=False, is_buyer=True)
        self.assertEqual(maker_eff, self.commission.maker_commission * 0.75)
        self.assertEqual(taker_eff, self.commission.taker_commission * 0.75)

    def test_round_trip_long_buy_then_sell(self):
        """Long: compra a 50000, vende a 51000, qty 0.1 BTC."""
        result = self.calculator.calculate_round_trip(
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=0.1,
            side="buy",
            is_maker=False,
        )
        # Gross profit = 0.1 * (51000 - 50000) = 100 USDT
        self.assertAlmostEqual(result.gross_value, 100.0)
        # Fees: buy 0.1*50000*0.00075 + sell 0.1*51000*0.00075 = 3.75 + 3.825 = 7.575
        self.assertAlmostEqual(result.buy_fee, 3.75)
        self.assertAlmostEqual(result.sell_fee, 3.825)
        # Spread: entry (ask-mid)*0.1 + exit (mid-bid)*0.1 = (50010-50005)*0.1 + (50005-50000)*0.1 = 0.5 + 0.5 = 1.0
        self.assertAlmostEqual(result.spread_cost, 1.0)
        # Slippage: 
        # Entry buy at ask: asks[(50010,1), (50020,2)] para 0.1 qty -> avg = 50010
        #   slippage_entry = (50010 - 50000) * 0.1 = 1.0
        # Exit sell at bid: bids[(50000,1), (49990,2), (49980,3)] para 0.1 qty -> avg = 50000
        #   slippage_exit = (51000 - 50000) * 0.1 = 100.0 (exit_price - avg_bid)
        # Total slippage = 101.0
        self.assertAlmostEqual(result.slippage_cost, 101.0)
        # Total costs = 7.575 + 1.0 + 101.0 = 109.575
        self.assertAlmostEqual(result.total_costs, 109.575)
        # Net = 100 - 109.575 = -9.575
        self.assertAlmostEqual(result.net_profit, -9.575)

    def test_round_trip_short_sell_then_buy(self):
        """Short: vende a 50000, compra a 49000, qty 0.1 BTC."""
        result = self.calculator.calculate_round_trip(
            entry_price=50000.0,
            exit_price=49000.0,
            quantity=0.1,
            side="sell",
            is_maker=False,
        )
        # Gross profit = 0.1 * (50000 - 49000) = 100 USDT
        self.assertAlmostEqual(result.gross_value, 100.0)
        # Fees: sell entry 0.1*50000*0.00075 + buy exit 0.1*49000*0.00075 = 3.75 + 3.675 = 7.425
        self.assertAlmostEqual(result.sell_fee, 3.75)
        self.assertAlmostEqual(result.buy_fee, 3.675)
        # Spread: entry (mid-bid)*0.1 + exit (ask-mid)*0.1 = 0.5 + 0.5 = 1.0
        self.assertAlmostEqual(result.spread_cost, 1.0)
        # Slippage: bids para entry (avg 50000), asks para exit (avg 50010)
        # slippage = (50000-50000)*0.1 + (50010-49000)*0.1 = 0 + 101 = 101? Wait...
        # Short entry: sell at bid, avg bid = 50000, ref = 50000 -> 0
        # Short exit: buy at ask, avg ask = 50010, ref = 49000 -> (50010-49000)*0.1 = 101
        # Actually the logic uses exit_price as reference for exit slippage
        self.assertAlmostEqual(result.slippage_cost, 101.0)

    def test_single_leg_buy(self):
        """Calcula custo de uma única compra."""
        result = self.calculator.calculate_single_leg(
            price=50000.0,
            quantity=0.1,
            is_buy=True,
            is_maker=False,
        )
        self.assertAlmostEqual(result["fee"], 3.75)
        self.assertAlmostEqual(result["spread_cost"], 0.5)
        # slippage: asks avg for 0.1 = 50010, ref = 50000 -> (50010-50000)*0.1 = 1.0
        self.assertAlmostEqual(result["slippage_cost"], 1.0)

    def test_single_leg_sell(self):
        """Calcula custo de uma única venda."""
        result = self.calculator.calculate_single_leg(
            price=50000.0,
            quantity=0.1,
            is_buy=False,
            is_maker=False,
        )
        self.assertAlmostEqual(result["fee"], 3.75)
        self.assertAlmostEqual(result["spread_cost"], 0.5)
        # slippage: bids avg for 0.1 = 50000, ref = 50000 -> 0
        self.assertAlmostEqual(result["slippage_cost"], 0.0)

    def test_no_depth_no_slippage(self):
        """Sem depth, slippage deve ser zero."""
        calc_no_depth = CostCalculator(self.commission, self.book_ticker, depth=None)
        result = calc_no_depth.calculate_round_trip(
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=0.1,
            side="buy",
        )
        self.assertEqual(result.slippage_cost, 0.0)

    def test_maker_order_lower_fees(self):
        """Ordem maker deve ter comissão menor (se maker < taker)."""
        commission_maker_lower = CommissionInfo(
            symbol="BTCUSDT",
            maker_commission=0.0008,
            taker_commission=0.001,
            buyer_commission=0.001,
            seller_commission=0.001,
            discount_enabled_account=False,
            discount_enabled_symbol=False,
            discount_asset="BNB",
            discount_rate=0.0,
        )
        calc = CostCalculator(commission_maker_lower, self.book_ticker, self.depth)
        maker_result = calc.calculate_round_trip(50000, 51000, 0.1, "buy", is_maker=True)
        taker_result = calc.calculate_round_trip(50000, 51000, 0.1, "buy", is_maker=False)
        self.assertLess(maker_result.total_costs, taker_result.total_costs)


class BinanceClientCostIntegrationTests(unittest.TestCase):
    """Testes de integração mockados para BinanceClient + CostCalculator."""

    def setUp(self):
        self.settings = Settings(
            binance_api_key="test_key_1234567890123456789012345678",
            binance_api_secret="test_secret_1234567890123456789012345678",
            binance_environment="demo",
        )

    def _create_mock_client(self, mock_responses: dict):
        """Cria um mock client com respostas pré-definidas."""
        mock_client = MagicMock()
        for method, response in mock_responses.items():
            getattr(mock_client, method).return_value = response
        return mock_client

    def test_get_account_commission_parses_correctly(self):
        mock_client = self._create_mock_client({
            "get_account_commission": {
                "symbol": "BTCUSDT",
                "standardCommission": {
                    "maker": "0.00100000",
                    "taker": "0.00120000",
                    "buyer": "0.00100000",
                    "seller": "0.00100000",
                },
                "discount": {
                    "enabledForAccount": True,
                    "enabledForSymbol": True,
                    "discountAsset": "BNB",
                    "discount": "0.25000000",
                },
            }
        })
        client = BinanceClient(self.settings, client_factory=lambda *a, **kw: mock_client)
        result = client.get_account_commission("BTCUSDT")
        self.assertTrue(result["success"])
        data = result["data"]
        self.assertAlmostEqual(data["maker_commission"], 0.001)
        self.assertAlmostEqual(data["taker_commission"], 0.0012)
        self.assertTrue(data["discount_enabled_account"])
        self.assertAlmostEqual(data["discount_rate"], 0.25)

    def test_get_book_ticker_parses_correctly(self):
        mock_client = self._create_mock_client({
            "get_orderbook_ticker": {
                "symbol": "BTCUSDT",
                "bidPrice": "50000.00",
                "bidQty": "1.5",
                "askPrice": "50010.00",
                "askQty": "2.0",
            }
        })
        client = BinanceClient(self.settings, client_factory=lambda *a, **kw: mock_client)
        result = client.get_book_ticker("BTCUSDT")
        self.assertTrue(result["success"])
        data = result["data"]
        self.assertEqual(data["bid_price"], 50000.0)
        self.assertEqual(data["ask_price"], 50010.0)
        self.assertEqual(data["spread"], 10.0)
        self.assertAlmostEqual(data["spread_pct"], 0.02)
        self.assertEqual(data["mid_price"], 50005.0)

    def test_get_depth_parses_correctly(self):
        mock_client = self._create_mock_client({
            "get_order_book": {
                "lastUpdateId": 123,
                "bids": [["50000.00", "1.0"], ["49990.00", "2.0"]],
                "asks": [["50010.00", "1.0"], ["50020.00", "2.0"]],
            }
        })
        client = BinanceClient(self.settings, client_factory=lambda *a, **kw: mock_client)
        result = client.get_depth("BTCUSDT", limit=10)
        self.assertTrue(result["success"])
        data = result["data"]
        self.assertEqual(len(data["bids"]), 2)
        self.assertEqual(len(data["asks"]), 2)
        self.assertEqual(data["bids"][0], (50000.0, 1.0))
        self.assertEqual(data["asks"][0], (50010.0, 1.0))
        # Testa estimate_avg_price
        avg_ask = data["estimate_avg_price"](data["asks"], 1.5)
        self.assertAlmostEqual(avg_ask, (50010.0 * 1.0 + 50020.0 * 0.5) / 1.5)


if __name__ == "__main__":
    unittest.main()