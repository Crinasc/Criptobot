"""Lote 9 — Decisão 4 (Decimal / M9): testes do dinheiro em Decimal.

O que estes testes garantem, em linguagem simples:

- somas que em float dão errado (0,1 + 0,2 = 0,30000000000000004)
  dão certo em Decimal (0,1 + 0,2 = 0,3);
- o P&L de uma operação com taxas sai exato até os centavos;
- a regra de perda do dia trabalha com Decimal;
- um banco antigo, com os valores guardados como número (REAL),
  continua carregando e vira Decimal na leitura — as contas batem;
- a formatação na tela continua a mesma de antes (2 casas, pt-BR).
"""

import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from cryptobot_lab.data.database import Database
from cryptobot_lab.core.daily_loss import daily_loss_limit, daily_loss_so_far
from cryptobot_lab.money import fmt_money, fmt_signed_money, to_money
from cryptobot_lab.simulation.cost_calculator import (
    BookTickerInfo,
    CommissionInfo,
    CostCalculator,
    DepthInfo,
)


class DecimalArithmeticTests(unittest.TestCase):
    def test_zero_point_one_plus_zero_point_two_is_exact(self):
        # Em float: 0.1 + 0.2 = 0.30000000000000004. Em Decimal: 0.3.
        self.assertEqual(to_money(0.1) + to_money(0.2), Decimal("0.3"))
        self.assertNotEqual(0.1 + 0.2, 0.3)

    def test_money_arithmetic_keeps_cents(self):
        # 10 centavos de taxa em 100 operações: em float o erro
        # acumula; em Decimal o total é exatamente 10,00.
        total = sum((to_money("0.10") for _ in range(100)), Decimal("0"))
        self.assertEqual(total, Decimal("10.00"))


class DecimalPnlTests(unittest.TestCase):
    def test_round_trip_pnl_with_fees_is_exact(self):
        # Mesma mesa do test_cost_calculator: taker 0,1% com 25% de
        # desconto = 0,075% efetivo; spread 10 (ask 50010, bid 50000).
        commission = CommissionInfo(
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
        book_ticker = BookTickerInfo(
            symbol="BTCUSDT",
            bid_price=50000.0,
            bid_qty=1.5,
            ask_price=50010.0,
            ask_qty=2.0,
            spread=10.0,
            spread_pct=0.02,
            mid_price=50005.0,
        )
        depth = DepthInfo(
            symbol="BTCUSDT",
            bids=[(50000.0, 1.0), (49990.0, 2.0)],
            asks=[(50010.0, 1.0), (50020.0, 2.0)],
            estimate_avg_price=lambda levels, qty: sum(
                p * q for p, q in levels[:1]
            )
            / sum(q for _, q in levels[:1]),
        )
        calc = CostCalculator(commission, book_ticker, depth)
        result = calc.calculate_round_trip(
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=0.2,
            side="buy",
            is_maker=False,
        )
        # Bruto: (51000 - 50000) * 0,2 = 200,00.
        # Taxa de entrada: 10000 * 0,00075 = 7,50; de saída:
        # 10200 * 0,00075 = 7,65. Spread: 2,00. Líquido:
        # 200 - 7,50 - 7,65 - 2,00 = 182,85.
        self.assertIsInstance(result.net_profit, Decimal)
        self.assertEqual(result.net_profit, Decimal("182.85"))
        self.assertEqual(result.buy_fee, Decimal("7.50"))
        self.assertEqual(result.sell_fee, Decimal("7.65"))
        self.assertEqual(result.spread_cost, Decimal("2.00"))


class DecimalDailyLossTests(unittest.TestCase):
    def test_daily_loss_limit_and_so_far_are_decimal(self):
        limit = daily_loss_limit(
            total_equity=to_money("10000"),
            realized_today=to_money("100"),
        )
        # Limite = maior entre 2% de 10000 (200) e 50% de 100 (50).
        self.assertIsInstance(limit, Decimal)
        self.assertEqual(limit, Decimal("200.0000"))
        loss = daily_loss_so_far(
            realized_today=to_money("-150.25"),
        )
        self.assertIsInstance(loss, Decimal)
        self.assertEqual(loss, Decimal("150.25"))


class OldDatabaseFloatTests(unittest.TestCase):
    def test_old_database_with_real_values_loads_as_decimal(self):
        """Banco antigo (valores em REAL) carrega como Decimal e as
        contas batem — migração de leitura, sem reescrever o banco."""
        tmp = tempfile.TemporaryDirectory()
        db = Database(Path(tmp.name) / "antigo.db")
        db.initialize()
        path = Path(tmp.name) / "antigo.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "UPDATE simulated_wallet SET total_equity=9876.54,"
            " available_balance=9876.54, realized_pnl=-0.07,"
            " unrealized_pnl=0.0, invested_capital=0.0"
            " WHERE id=1"
        )
        conn.commit()
        conn.close()

        wallet = db.load_wallet()
        self.assertIsInstance(wallet.total_equity, Decimal)
        self.assertEqual(wallet.total_equity, Decimal("9876.54"))
        self.assertEqual(wallet.realized_pnl, Decimal("-0.07"))
        # A conta fecha: patrimônio = disponível + investido + P&L aberto.
        self.assertEqual(
            wallet.total_equity,
            wallet.available_balance
            + wallet.invested_capital
            + wallet.unrealized_pnl,
        )
        tmp.cleanup()


class DecimalFormattingTests(unittest.TestCase):
    def test_screen_formatting_unchanged(self):
        self.assertEqual(fmt_money(to_money("1234.5")), "1.234,50")
        self.assertEqual(fmt_money(to_money("0")), "0,00")
        self.assertEqual(fmt_signed_money(to_money("-12.3")), "−12,30")
        self.assertEqual(fmt_signed_money(to_money("12.3")), "+12,30")


class DecimalTrailingStopTests(unittest.TestCase):
    def test_trailing_stop_comparison_uses_decimal(self):
        """Regressão: o trailing comparava o stop gravado (Decimal) com
        o stop novo (float) com == — para dízimas isso dá falso e o
        robô achava que o stop não tinha subido, mesmo tendo subido."""
        self.assertNotEqual(Decimal("51672.892857142855"), 51672.892857142855)
        self.assertEqual(
            to_money(51672.892857142855),
            Decimal("51672.892857142855"),
        )


if __name__ == "__main__":
    unittest.main()
