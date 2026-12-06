"""Testes do cálculo de resultado a partir das ordens reais (FIFO)."""

import unittest
from datetime import datetime, timezone

from cryptobot_lab.data.account_analytics import (
    holdings_from_snapshot,
    prices_from_snapshot,
    realized_pnl_map,
    realized_series,
    summarize,
    unrealized_pnl_map,
)
from cryptobot_lab.data.database import Trade


def _trade(
    side: str,
    quantity: float,
    price: float,
    fee: float = 0.0,
    executed_at: str = "2026-12-03T10:00:00+00:00",
    environment: str = "demo",
    order_id: str = "1",
) -> Trade:
    return Trade(
        position_id=0,
        symbol="BTCUSDT",
        side=side,
        quantity=quantity,
        price=price,
        fee=fee,
        is_entry=side == "buy",
        executed_at=executed_at,
        strategy_id="binance",
        cost_breakdown={"mode": environment, "order_id": order_id},
        exchange_order_id=f"{environment}:{order_id}",
    )


class AccountAnalyticsTests(unittest.TestCase):
    def test_fifo_realized_and_unrealized(self):
        trades = [
            _trade("buy", 1.0, 100.0, fee=0.0, order_id="1"),
            _trade("buy", 1.0, 200.0, fee=0.0, order_id="2"),
            _trade("sell", 1.0, 150.0, fee=0.0, order_id="3"),
        ]
        result = summarize(trades, prices={"BTCUSDT": 300.0})

        # Vende 1 unidade consumindo o lote de 100 -> +50 realizado.
        self.assertAlmostEqual(result["realized_total"], 50.0)
        # Sobra o lote de 200; a 300 -> +100 aberto.
        self.assertAlmostEqual(result["unrealized_total"], 100.0)
        self.assertAlmostEqual(result["total"], 150.0)

    def test_fifo_subtracts_fees(self):
        trades = [
            _trade("buy", 1.0, 100.0, fee=1.0, order_id="1"),
            _trade("sell", 1.0, 110.0, fee=2.0, order_id="2"),
        ]
        result = summarize(trades)

        # Custo = 101, venda líquida = 108 -> +7.
        self.assertAlmostEqual(result["realized_total"], 7.0)

    def test_fifo_same_second_uses_exchange_order_sequence(self):
        same_time = "2026-12-03T10:00:00+00:00"
        # A consulta pode devolver a execução mais nova primeiro. Como o horário
        # importado tem precisão de segundos, o ID da ordem desempata a sequência.
        trades = [
            _trade("sell", 1.0, 110.0, executed_at=same_time, order_id="2"),
            _trade("buy", 1.0, 100.0, executed_at=same_time, order_id="1"),
        ]

        result = summarize(trades)

        self.assertAlmostEqual(result["realized_total"], 10.0)

    def test_filters_by_environment(self):
        trades = [
            _trade("buy", 1.0, 100.0, environment="demo", order_id="1"),
            _trade("sell", 1.0, 120.0, environment="demo", order_id="2"),
            _trade("buy", 1.0, 500.0, environment="testnet", order_id="1"),
        ]
        demo = summarize(trades, environment="demo")
        testnet = summarize(trades, environment="testnet")

        self.assertAlmostEqual(demo["realized_total"], 20.0)
        self.assertAlmostEqual(testnet["realized_total"], 0.0)

    def test_ignores_simulated_trades(self):
        simulated = Trade(
            position_id=1,
            symbol="BTCUSDT",
            side="sell",
            quantity=1.0,
            price=200.0,
            is_entry=False,
            executed_at="2026-12-03T10:00:00+00:00",
        )
        result = summarize([simulated])
        self.assertEqual(result["realized_total"], 0.0)

    def test_realized_today_respects_reference_date(self):
        trades = [
            _trade("buy", 1.0, 100.0, executed_at="2026-12-01T10:00:00+00:00", order_id="1"),
            _trade("sell", 1.0, 130.0, executed_at="2026-12-03T10:00:00+00:00", order_id="2"),
        ]
        today = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
        result = summarize(trades, today=today)
        self.assertAlmostEqual(result["realized_today"], 30.0)

    def test_realized_series_accumulates_fifo_sales(self):
        trades = [
            _trade("buy", 1.0, 100.0, order_id="1"),
            _trade("buy", 1.0, 200.0, order_id="2"),
            _trade("sell", 1.0, 150.0, order_id="3"),
            _trade("sell", 1.0, 260.0, order_id="4"),
        ]
        series = realized_series(trades)

        # Ponto inicial zerado + duas vendas (+50 e +60).
        self.assertEqual(len(series), 3)
        self.assertEqual(series[0]["value"], 0.0)
        self.assertAlmostEqual(series[1]["value"], 50.0)
        self.assertAlmostEqual(series[2]["value"], 110.0)

    def test_realized_series_filters_environment(self):
        trades = [
            _trade("buy", 1.0, 100.0, environment="demo", order_id="1"),
            _trade("sell", 1.0, 120.0, environment="demo", order_id="2"),
            _trade("buy", 1.0, 500.0, environment="testnet", order_id="1"),
        ]
        demo = realized_series(trades, environment="demo")
        testnet = realized_series(trades, environment="testnet")

        self.assertAlmostEqual(demo[-1]["value"], 20.0)
        self.assertEqual(testnet, [])

    def test_short_profit_is_realized(self):
        # Caso da revisão: vende 1 @160 (abre short), compra 1 @100
        # (fecha short) -> lucro real +60. Antes da correção dava 0.
        trades = [
            _trade("sell", 1.0, 160.0, executed_at="2026-12-03T10:00:00+00:00", order_id="1"),
            _trade("buy", 1.0, 100.0, executed_at="2026-12-03T11:00:00+00:00", order_id="2"),
        ]
        result = summarize(trades)

        self.assertAlmostEqual(result["realized_total"], 60.0)
        self.assertAlmostEqual(result["unrealized_total"], 0.0)

    def test_short_loss_is_realized(self):
        trades = [
            _trade("sell", 1.0, 100.0, order_id="1"),
            _trade("buy", 1.0, 130.0, order_id="2"),
        ]
        result = summarize(trades)

        self.assertAlmostEqual(result["realized_total"], -30.0)

    def test_short_partial_close_keeps_open_short(self):
        trades = [
            _trade("sell", 2.0, 160.0, order_id="1"),
            _trade("buy", 1.0, 100.0, order_id="2"),
        ]
        result = summarize(trades, prices={"BTCUSDT": 120.0})

        # Fecha metade do short -> +60 realizado; sobra 1 short, a 120 -> +40 aberto.
        self.assertAlmostEqual(result["realized_total"], 60.0)
        self.assertAlmostEqual(result["unrealized_total"], 40.0)
        self.assertAlmostEqual(result["total"], 100.0)

    def test_short_open_unrealized_follows_price(self):
        trades = [_trade("sell", 1.0, 160.0, order_id="1")]

        profit = summarize(trades, prices={"BTCUSDT": 100.0})
        self.assertAlmostEqual(profit["unrealized_total"], 60.0)

        loss = summarize(trades, prices={"BTCUSDT": 200.0})
        self.assertAlmostEqual(loss["unrealized_total"], -40.0)

    def test_short_subtracts_fees(self):
        trades = [
            _trade("sell", 1.0, 160.0, fee=2.0, order_id="1"),
            _trade("buy", 1.0, 100.0, fee=4.0, order_id="2"),
        ]
        result = summarize(trades)

        # Bruto +60, taxas 2 + 4 -> +54.
        self.assertAlmostEqual(result["realized_total"], 54.0)

    def test_short_then_long_reversal(self):
        trades = [
            _trade("sell", 1.0, 160.0, executed_at="2026-12-03T10:00:00+00:00", order_id="1"),
            _trade("buy", 1.0, 100.0, executed_at="2026-12-03T11:00:00+00:00", order_id="2"),
            _trade("buy", 1.0, 100.0, executed_at="2026-12-03T12:00:00+00:00", order_id="3"),
            _trade("sell", 1.0, 150.0, executed_at="2026-12-03T13:00:00+00:00", order_id="4"),
        ]
        result = summarize(trades)

        # Short +60 e long +50 -> +110.
        self.assertAlmostEqual(result["realized_total"], 110.0)

    def test_long_imported_with_futures_snapshot_keeps_unrealized(self):
        # Caso da revisão: compra 1 @100, preço atual 180, snapshot Futures
        # só com USDT. Lucro aberto real +80. Antes da correção dava 0,0,
        # porque o saldo era lido como "0 BTC em carteira".
        trades = [_trade("buy", 1.0, 100.0, order_id="1")]
        result = summarize(
            trades, prices={"BTCUSDT": 180.0}, holdings={"USDT": 10000.0}
        )

        self.assertAlmostEqual(result["realized_total"], 0.0)
        self.assertAlmostEqual(result["unrealized_total"], 80.0)

    def test_short_open_with_futures_snapshot_keeps_unrealized(self):
        trades = [_trade("sell", 1.0, 160.0, order_id="1")]
        result = summarize(
            trades, prices={"BTCUSDT": 100.0}, holdings={"USDT": 10000.0}
        )

        self.assertAlmostEqual(result["unrealized_total"], 60.0)

    def test_realized_series_accumulates_short_close(self):
        trades = [
            _trade("sell", 1.0, 160.0, order_id="1"),
            _trade("buy", 1.0, 100.0, order_id="2"),
        ]
        series = realized_series(trades)

        self.assertEqual(len(series), 2)
        self.assertEqual(series[0]["value"], 0.0)
        self.assertAlmostEqual(series[1]["value"], 60.0)

    def test_pnl_maps_attribute_short_open_and_close(self):
        trades = [
            _trade("sell", 1.0, 160.0, order_id="1"),
            _trade("buy", 1.0, 100.0, order_id="2"),
        ]
        realized = realized_pnl_map(trades)
        # A venda que abriu o short e a compra que o fechou levam o +60.
        self.assertAlmostEqual(realized["demo:1"], 60.0)
        self.assertAlmostEqual(realized["demo:2"], 60.0)

        open_short = [_trade("sell", 1.0, 160.0, order_id="1")]
        unrealized = unrealized_pnl_map(
            open_short, prices={"BTCUSDT": 100.0}
        )
        # O P&L aberto do short pertence à venda que o abriu.
        self.assertAlmostEqual(unrealized["demo:1"], 60.0)

    def test_holdings_do_not_match_a_sell_against_coins_already_gone(self):
        trades = [
            _trade(
                "buy",
                1.0,
                1000.0,
                executed_at="2026-04-01T00:00:00+00:00",
                order_id="1",
            ),
            _trade(
                "buy",
                1.0,
                100.0,
                executed_at="2026-12-03T00:00:00+00:00",
                order_id="2",
            ),
            _trade(
                "sell",
                1.0,
                110.0,
                executed_at="2026-12-03T01:00:00+00:00",
                order_id="3",
            ),
        ]
        # Sem o saldo real, a venda consome o lote antigo de 1000.
        raw = summarize(trades)
        self.assertAlmostEqual(raw["realized_total"], -890.0)

        # A conta não tem mais o lote antigo: a venda casa com a compra de 100.
        reconciled = summarize(trades, holdings={"BTC": 0.0})
        self.assertAlmostEqual(reconciled["realized_total"], 10.0)
        self.assertAlmostEqual(reconciled["unrealized_total"], 0.0)

    def test_summarize_reconciles_open_lots_with_actual_holdings(self):
        trades = [
            _trade("buy", 1.0, 100.0, order_id="1"),
            _trade("buy", 1.0, 200.0, order_id="2"),
        ]
        raw = summarize(trades, prices={"BTCUSDT": 300.0})
        self.assertAlmostEqual(raw["unrealized_total"], 300.0)

        # Saldo real menor que o FIFO: consome os lotes mais antigos.
        reconciled = summarize(
            trades,
            prices={"BTCUSDT": 300.0},
            holdings={"BTC": 0.5},
        )
        self.assertAlmostEqual(reconciled["realized_total"], 0.0)
        self.assertAlmostEqual(reconciled["unrealized_total"], 50.0)

        empty = summarize(trades, prices={"BTCUSDT": 300.0}, holdings={})
        self.assertAlmostEqual(empty["unrealized_total"], 0.0)

    def test_holdings_from_snapshot_uses_total_quantity(self):
        snapshot = {"balances": {"BTC": {"total": 0.00018, "price_usdt": 50000.0}}}
        self.assertEqual(holdings_from_snapshot(snapshot), {"BTC": 0.00018})
        self.assertEqual(holdings_from_snapshot(None), {})

    def test_prices_from_snapshot_maps_assets_to_symbols(self):
        snapshot = {
            "balances": {
                "BTC": {"price_usdt": 60000.0},
                "USDT": {"price_usdt": 1.0},
            }
        }
        prices = prices_from_snapshot(snapshot)
        self.assertEqual(prices["BTCUSDT"], 60000.0)
        self.assertEqual(prices["USDTUSDT"], 1.0)


if __name__ == "__main__":
    unittest.main()
