"""Testes de contabilidade da carteira: C4, C5, NF4, NF17 e NF19.

Cenário numérico do relatório, com taxa taker de 0,10% e sem
spread/slippage (calculador de custos com bid = ask = mid):

- capital 10.000; compra 10 @100 (taxa de entrada 1,00, reserva 1.001,00);
- vende 5 @120: bruto 100,00 - taxa de saída 0,60 - parte da taxa de
  entrada 0,50 = 98,90 líquido por perna;
- vende os 5 restantes @120: outros 98,90.

Final correto: disponível 10.197,80; investido 0,00; realizado 197,80.
Antes da correção, o fechamento total após o parcial devolvia as taxas e
somava o parcial duas vezes: disponível 10.297,30 e realizado 296,70.
"""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.simulation.cost_calculator import (
    BookTickerInfo,
    CommissionInfo,
    CostCalculator,
    DepthInfo,
)
from cryptobot_lab.data.database import Database, Position, Trade
from cryptobot_lab.core.engine import ExecutionEngine, SimulatedWalletManager
from cryptobot_lab.exchange.futures_client import BinanceFuturesClient

SYMBOL = "BTCUSDT"
STRATEGY = "test_strategy"


def _zero_spread_calculator(symbol: str) -> CostCalculator:
    """Taxa taker 0,10%, sem spread e sem slippage.

    O book fixo em 100,00 só alimenta o cálculo de custos; o preço de
    execução continua sendo o passado a execute_buy/execute_sell.
    """
    commission = CommissionInfo(
        symbol=symbol,
        maker_commission=0.001,
        taker_commission=0.001,
        buyer_commission=0.001,
        seller_commission=0.001,
        discount_enabled_account=False,
        discount_enabled_symbol=False,
        discount_asset="BNB",
        discount_rate=0.0,
    )
    book_ticker = BookTickerInfo(
        symbol=symbol,
        bid_price=100.0,
        bid_qty=1000.0,
        ask_price=100.0,
        ask_qty=1000.0,
        spread=0.0,
        spread_pct=0.0,
        mid_price=100.0,
    )
    depth = DepthInfo(
        symbol=symbol,
        bids=[(100.0, 1000.0)],
        asks=[(100.0, 1000.0)],
        estimate_avg_price=lambda levels, qty: levels[0][0] if levels else None,
    )
    return CostCalculator(commission, book_ticker, depth)


class FakeFuturesCloseClient:
    """Cliente Futures falso: executa fechamentos a mercado com taxa taker 0,10%."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 80.0):
        self.price = price
        self._next_order = 1

    def is_configured(self) -> bool:
        return True

    def get_symbol_filters(self, symbol: str) -> dict:
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "status": "TRADING",
                "step_size": 0.00001,
                "min_qty": 0.00001,
                "market_step_size": 0.00001,
                "market_min_qty": 0.00001,
                "tick_size": 0.01,
                "min_notional": 5.0,
            },
        }

    def place_market_order(
        self, symbol, side, quantity, reduce_only=False, new_client_order_id=None
    ) -> dict:
        order_id = self._next_order
        self._next_order += 1
        notional = quantity * self.price
        fee = notional * 0.001  # taker 0,10%
        return {
            "success": True,
            "order": {
                "orderId": order_id,
                "clientOrderId": new_client_order_id or f"fake-{order_id}",
                "status": "FILLED",
                "executedQty": f"{quantity:.8f}",
                "avgPrice": f"{self.price:.8f}",
                "cumQuote": f"{notional:.8f}",
                "fills": [{"commission": f"{fee:.8f}", "commissionAsset": "USDT"}],
                "updateTime": 1_700_000_000_000,
            },
        }

    def get_order(self, symbol, order_id=None, client_order_id=None) -> dict:
        return {"success": False, "not_found": True, "message": "Sem consulta."}

    def place_stop_market(
        self, symbol, side, stop_price, close_position=True, client_algo_id=None
    ):
        return {"success": True, "order": {"algoId": 5}}

    def cancel_algo_order(self, symbol, algo_id):
        return {"success": True}


class WalletAccountingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "test.db")
        self.db.initialize()
        self.engine = ExecutionEngine(
            self.db,
            cost_calculator_factory=_zero_spread_calculator,
        )
        self.wallet_manager = SimulatedWalletManager(self.db)
        self.wallet_manager.set_initial_capital(10000.0)

    def test_long_partial_then_total_matches_report_scenario(self):
        """C4 + NF4 + NF17: parcial + total não infla disponível/realizado."""
        opened = self.engine.execute_buy(
            STRATEGY, SYMBOL, 100.0, quantity=10.0, stop_price=90.0
        )
        self.assertTrue(opened.success, opened.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 8999.00, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 1001.00, places=2)

        # Preço sobe para 120: unrealized dos 10 = 200 - 1,00 de taxa.
        self.engine.update_position_price(STRATEGY, 120.0)
        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 199.00, places=2)

        # Parcial: vende 5 @120. A perna devolve 500 + 0,50 de taxa de
        # entrada e soma só o net da perna (98,90); o unrealized dos 5
        # restantes passa a 99,50 (NF4) e nada fica preso no investido.
        partial = self.engine.execute_sell(STRATEGY, SYMBOL, 120.0, quantity=5.0)
        self.assertTrue(partial.success, partial.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 9598.40, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 500.50, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 98.90, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 99.50, places=2)
        self.assertAlmostEqual(float(wallet.total_equity), 10198.40, places=2)

        # Total: vende os 5 restantes @120. Disponível e realizado finais
        # são os do relatório (10.197,80 / 197,80), sem contar o parcial
        # duas vezes e sem reembolsar taxas.
        total = self.engine.execute_sell(STRATEGY, SYMBOL, 120.0, close_position=True)
        self.assertTrue(total.success, total.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 10197.80, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 0.0, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 197.80, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 0.0, places=2)
        self.assertAlmostEqual(float(wallet.total_equity), 10197.80, places=2)

        position = self.db.get_position(opened.position.id)
        self.assertEqual(position.status, "closed")
        self.assertAlmostEqual(float(position.realized_pnl), 197.80, places=2)

    def test_long_total_close_without_partial_has_no_regression(self):
        """Fechamento total sem parcial prévio continua correto."""
        opened = self.engine.execute_buy(
            STRATEGY, SYMBOL, 100.0, quantity=10.0, stop_price=90.0
        )
        self.assertTrue(opened.success, opened.message)

        result = self.engine.execute_sell(STRATEGY, SYMBOL, 120.0, close_position=True)
        self.assertTrue(result.success, result.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 10197.80, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 0.0, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 197.80, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 0.0, places=2)

    def test_short_partial_then_total_simulated(self):
        """NF4 + NF17 no short simulado: parcial + total, uma só vez."""
        opened = self.engine.execute_sell(
            STRATEGY, SYMBOL, 100.0, quantity=10.0, stop_price=110.0
        )
        self.assertTrue(opened.success, opened.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 8999.00, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 1001.00, places=2)

        # Preço cai para 80: unrealized dos 10 = 200 - 1,00 de taxa.
        self.engine.update_position_price(STRATEGY, 80.0)
        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 199.00, places=2)

        # Recompra 5 @80: net da perna 100 - 0,40 - 0,50 = 99,10.
        partial = self.engine.execute_buy(STRATEGY, SYMBOL, 80.0, quantity=5.0)
        self.assertTrue(partial.success, partial.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 9598.60, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 500.50, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 99.10, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 99.50, places=2)
        self.assertAlmostEqual(float(wallet.total_equity), 10198.60, places=2)

        total = self.engine.execute_buy(STRATEGY, SYMBOL, 80.0)
        self.assertTrue(total.success, total.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 10198.20, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 0.0, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 198.20, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 0.0, places=2)

        position = self.db.get_position(opened.position.id)
        self.assertEqual(position.status, "closed")
        self.assertAlmostEqual(float(position.realized_pnl), 198.20, places=2)

    def test_demo_short_close_counts_realized_pnl_once(self):
        """C5: fechar short em Demo Futures soma o P&L uma única vez.

        O short (posição local, sem stop na corretora) é fechado
        recomprando 5 @80 e 5 @80 no Futures Demo. Antes da correção, o
        release_margin e o sync da carteira somavam o mesmo net_pnl:
        realizado 198,20 após o parcial (2x) e 396,40 após o total (4x).
        Sem o sync da carteira, o disponível final é a contabilidade
        local: 10.000 - 1.001 (reserva) + 599,60 x 2 pernas = 10.198,20.
        """
        self.db.set_execution_mode("demo")
        fake = FakeFuturesCloseClient(price=80.0)
        demo_engine = ExecutionEngine(
            self.db,
            cost_calculator_factory=_zero_spread_calculator,
            futures_client_factory=lambda settings: fake,
        )

        # Short legado de 10 @100 com taxa de entrada 1,00 registrada.
        position_id = self.db.create_position(
            Position(
                symbol=SYMBOL,
                side="short",
                quantity=10.0,
                entry_price=100.0,
                avg_entry_price=100.0,
                current_price=100.0,
                stop_price=110.0,
                strategy_id=STRATEGY,
                status="open",
                opened_at="2026-12-05T00:00:00+00:00",
                realized_pnl=0.0,
                fees_paid=1.00,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol=SYMBOL,
                side="sell",
                quantity=10.0,
                price=100.0,
                fee=1.00,
                total_cost=1.00,
                is_entry=True,
                executed_at="2026-12-05T00:00:00+00:00",
                strategy_id=STRATEGY,
            )
        )
        self.wallet_manager.reserve_margin(1001.00)

        partial = demo_engine.execute_buy(STRATEGY, SYMBOL, 80.0, quantity=5.0)
        self.assertTrue(partial.success, partial.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.available_balance), 9598.60, places=2)
        self.assertAlmostEqual(float(wallet.invested_capital), 500.50, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 99.10, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 99.50, places=2)

        total = demo_engine.execute_buy(STRATEGY, SYMBOL, 80.0)
        self.assertTrue(total.success, total.message)

        wallet = self.db.load_wallet()
        self.assertAlmostEqual(float(wallet.invested_capital), 0.0, places=2)
        self.assertAlmostEqual(float(wallet.realized_pnl), 198.20, places=2)
        self.assertAlmostEqual(float(wallet.unrealized_pnl), 0.0, places=2)
        # Sem o sync da carteira (removido com o Spot), o disponível final
        # é a contabilidade local: 10.198,20.
        self.assertAlmostEqual(float(wallet.available_balance), 10198.20, places=2)

        position = self.db.get_position(position_id)
        self.assertEqual(position.status, "closed")
        self.assertAlmostEqual(float(position.realized_pnl), 198.20, places=2)

    def test_release_margin_warns_when_releasing_more_than_invested(self):
        """NF19: devolver mais margem que o investido registra warning."""
        with self.assertLogs("cryptobot_lab.core.engine", level="WARNING") as logs:
            wallet = self.wallet_manager.release_margin(5000.0, 0.0)
        self.assertTrue(
            any("excede o investido" in line for line in logs.output),
            logs.output,
        )
        # O clamp continua existindo: o investido não fica negativo.
        self.assertEqual(wallet.invested_capital, 0.0)


if __name__ == "__main__":
    unittest.main()
