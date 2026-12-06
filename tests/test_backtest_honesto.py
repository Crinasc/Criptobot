"""Testes do backtest honesto (Lote 9 — Decisão 6).

Cobre as contas que o relatório mostra: taxas ida+volta e slippage,
motivo de fechamento (stop x trailing), separação dentro/fora da
amostra, Monte Carlo reproduzível com semente fixa, premissas no
relatório e o relógio simulado da regra diária. Um teste roda o runner
de verdade com candles sintéticos (subida + queda que bate no stop).
"""

import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from cryptobot_lab.backtest import report as report_module
from cryptobot_lab.backtest.runner import (
    BacktestResult,
    classify_stop_close,
    fee_for,
    monte_carlo,
    run_backtest,
    simulated_clock,
    slippage_for,
    split_by_close,
    trade_pct_returns,
)
from cryptobot_lab.core import daily_loss as daily_loss_module
from cryptobot_lab.core.daily_loss import realized_pnl_today_utc
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.data.database import Database, Position, Trade

BASE_TS = 1_700_000_000_000


def _candle(timestamp, close, step=10.0, volume=100.0, bearish=False):
    open_price = close + step / 2 if bearish else close - step / 2
    return Candle(
        timestamp=timestamp,
        open=open_price,
        high=max(open_price, close) + step,
        low=min(open_price, close) - step,
        close=close,
        volume=volume,
    )


def _rising_5m(count, start=50000.0, step=10.0, volume=100.0):
    return [
        _candle(BASE_TS + i * 300_000, start + i * step, step=8.0, volume=volume)
        for i in range(count)
    ]


def _rising_15m(count, start=50000.0, step=30.0):
    return [
        _candle(BASE_TS + i * 900_000, start + i * step, step=20.0)
        for i in range(count)
    ]


class FeeAndSlippageTests(unittest.TestCase):
    def test_taxa_ida_e_volta(self):
        # Nocional 100.000 USDT: 0,04% = 40 por perna; ida+volta = 80.
        self.assertEqual(fee_for(Decimal("100000")), Decimal("40.0000"))
        self.assertEqual(fee_for(Decimal("2000")), Decimal("0.8000"))

    def test_slippage_por_perna(self):
        # Nocional 100.000 USDT: 0,05% = 50 por perna; ida+volta = 100.
        self.assertEqual(slippage_for(Decimal("100000")), Decimal("50.0000"))
        self.assertEqual(slippage_for(Decimal("2000")), Decimal("1.0000"))

    def test_slippage_maior_que_taxa(self):
        # A derrapagem tem que custar mais que a taxa por perna: é o
        # modelo conservador (o custo de execução ruim pesa mais que a
        # taxa da corretora).
        notional = Decimal("100000")
        self.assertGreater(slippage_for(notional), fee_for(notional))


class CloseReasonTests(unittest.TestCase):
    def test_stop_original_long(self):
        self.assertEqual(
            classify_stop_close(Decimal("49000"), Decimal("49000"), "long"),
            "stop",
        )

    def test_trailing_long_stop_subiu(self):
        self.assertEqual(
            classify_stop_close(Decimal("49000"), Decimal("49500"), "long"),
            "trailing",
        )

    def test_stop_original_short(self):
        self.assertEqual(
            classify_stop_close(Decimal("51000"), Decimal("51000"), "short"),
            "stop",
        )

    def test_trailing_short_stop_desceu(self):
        self.assertEqual(
            classify_stop_close(Decimal("51000"), Decimal("50500"), "short"),
            "trailing",
        )


class SampleSplitTests(unittest.TestCase):
    def test_corte_separa_por_data_de_fechamento(self):
        cut = BASE_TS + 1000
        records = [
            {"exit_ts": BASE_TS + 10, "net": Decimal("5")},
            {"exit_ts": BASE_TS + 999, "net": Decimal("-2")},
            {"exit_ts": BASE_TS + 1000, "net": Decimal("7")},
            {"exit_ts": BASE_TS + 2000, "net": Decimal("3")},
        ]
        inside, outside = split_by_close(records, cut)
        self.assertEqual(len(inside), 2)
        self.assertEqual(len(outside), 2)
        # A posição que fecha exatamente no corte já é fora da amostra.
        self.assertEqual(outside[0]["net"], Decimal("7"))

    def test_posicao_aberta_no_corte_nao_e_dividida(self):
        # Só entram no corte as posições FECHADAS; a aberta na virada
        # conta inteira no período em que fechar (aqui: fora).
        cut = BASE_TS + 1000
        records = [{"exit_ts": BASE_TS + 1500, "net": Decimal("4")}]
        inside, outside = split_by_close(records, cut)
        self.assertEqual(inside, [])
        self.assertEqual(len(outside), 1)


class MonteCarloTests(unittest.TestCase):
    def test_reproduzivel_com_semente_fixa(self):
        returns = [0.02, -0.01, 0.03, -0.02, 0.01]
        first = monte_carlo(returns, runs=50, seed=42)
        second = monte_carlo(returns, runs=50, seed=42)
        self.assertEqual(first, second)

    def test_semente_diferente_muda_o_sorteio(self):
        returns = [
            0.02, -0.01, 0.03, -0.02, 0.01, -0.03, 0.015,
            -0.005, 0.025, -0.015, 0.008, -0.012,
        ]
        one = monte_carlo(returns, runs=100, seed=42)
        other = monte_carlo(returns, runs=100, seed=7)
        self.assertNotEqual(one, other)

    def test_um_retorno_só_dá_conta_exata(self):
        # Uma operação de +10%: qualquer ordem dá o mesmo final.
        result = monte_carlo([0.10], runs=10, seed=42)
        self.assertEqual(result["patrimonio_final_mediana"], 11000.0)
        self.assertEqual(result["patrimonio_final_pior"], 11000.0)
        self.assertEqual(result["patrimonio_final_melhor"], 11000.0)
        self.assertEqual(result["probabilidade_de_prejuizo"], 0.0)

    def test_bootstrap_varia_o_patrimonio_final(self):
        # Regressão: reembaralhar sem reposição dava o MESMO final em
        # todos os sorteios (o produto dos retornos não depende da
        # ordem). Com reposição, o final tem que variar.
        returns = [0.02, -0.01, 0.03, -0.02, 0.01, -0.03, 0.015, -0.005]
        result = monte_carlo(returns, runs=200, seed=42)
        self.assertLess(result["patrimonio_final_pior"], result["patrimonio_final_melhor"])
        self.assertLess(
            result["patrimonio_final_pior"], result["patrimonio_final_mediana"]
        )
        self.assertLess(
            result["patrimonio_final_mediana"], result["patrimonio_final_melhor"]
        )

    def test_tudo_negativo_dá_prejuízo_em_todos_os_caminhos(self):
        result = monte_carlo([-0.05, -0.05], runs=20, seed=42)
        self.assertEqual(result["probabilidade_de_prejuizo"], 1.0)
        self.assertLess(result["patrimonio_final_melhor"], 10000.0)

    def test_sem_operacoes_nao_ha_monte_carlo(self):
        self.assertIsNone(monte_carlo([]))


class ReportTests(unittest.TestCase):
    def _result(self):
        result = BacktestResult()
        result.records = [
            {
                "position_id": 1,
                "side": "long",
                "qty": 0.04,
                "entry_price": 50000.0,
                "entry_ts": BASE_TS,
                "exit_price": 51000.0,
                "exit_ts": BASE_TS + 300_000,
                "reason": "trailing",
                "gross": Decimal("40"),
                "fees": Decimal("4.04"),
                "slippage": Decimal("5.05"),
                "net": Decimal("30.91"),
                "equity_before": Decimal("10000"),
            },
            {
                "position_id": 2,
                "side": "short",
                "qty": 0.04,
                "entry_price": 51000.0,
                "entry_ts": BASE_TS + 600_000,
                "exit_price": 50500.0,
                "exit_ts": BASE_TS + 20 * 288 * 300_000 + 900_000,
                "reason": "stop",
                "gross": Decimal("20"),
                "fees": Decimal("4.06"),
                "slippage": Decimal("5.08"),
                "net": Decimal("10.86"),
                "equity_before": Decimal("10030.91"),
            },
        ]
        result.signals = {"BUY": 1, "SELL": 1}
        result.stops = 1
        result.closes_close = 0
        result.total_fees = Decimal("8.10")
        result.total_slippage = Decimal("10.13")
        result.gross_equity_final = Decimal("10060")
        result.gross_realized = Decimal("60")
        result.net_equity_final = Decimal("10041.77")
        result.net_realized = Decimal("41.77")
        result.peak_gross_equity = Decimal("10060")
        result.max_drawdown_gross = Decimal("0")
        result.operated_start_ts = BASE_TS
        result.operated_end_ts = BASE_TS + 30 * 288 * 300_000
        result.window_start_ts = BASE_TS
        result.window_end_ts = BASE_TS + 30 * 288 * 300_000
        result.candles_5m = 8940
        result.candles_operated = 8640
        result.cut_ts = BASE_TS + 20 * 288 * 300_000
        result.equity_at_cut = Decimal("10030.91")
        result.sizing = {"risk_per_trade_pct": 2.0, "max_position_pct": 20.0}
        return result

    def test_relatorio_tem_premissas_escritas(self):
        report = report_module.build_report(self._result())
        text = "\n".join(report["premissas"])
        self.assertGreaterEqual(len(report["premissas"]), 6)
        self.assertIn("stop é conferido só dentro de cada candle", text)
        self.assertIn("funding", text.lower())
        self.assertIn("Liquidez infinita", text)
        self.assertIn("0,05%", text)

    def test_relatorio_traz_motivo_de_cada_fechamento(self):
        report = report_module.build_report(self._result())
        reasons = report["fechamentos_por_motivo"]
        self.assertEqual(reasons["trailing"]["quantidade"], 1)
        self.assertEqual(reasons["stop"]["quantidade"], 1)
        self.assertEqual(reasons["close"]["quantidade"], 0)
        self.assertEqual(reasons["manual"]["quantidade"], 0)
        self.assertEqual(reasons["trailing"]["resultado_liquido"], 30.91)

    def test_relatorio_separa_dentro_e_fora_da_amostra(self):
        report = report_module.build_report(self._result())
        self.assertEqual(report["dentro_da_amostra"]["posicoes_fechadas"], 1)
        self.assertEqual(report["fora_da_amostra"]["posicoes_fechadas"], 1)
        self.assertEqual(report["dentro_da_amostra"]["resultado_liquido"], 30.91)
        self.assertEqual(report["fora_da_amostra"]["resultado_liquido"], 10.86)

    def test_relatorio_compara_com_a_regua_e_guarda_o_antes(self):
        report = report_module.build_report(self._result())
        comparison = report["comparacao_com_regua"]
        self.assertEqual(
            comparison["regua_main_antes"]["patrimonio_final_liquido"], 9615.93
        )
        self.assertEqual(
            comparison["regua_main_antes"]["posicoes_fechadas"], 103
        )
        self.assertEqual(
            comparison["backtest_honesto_depois"]["patrimonio_final_liquido"],
            10041.77,
        )
        self.assertIn("slippage", comparison["por_que_mudou"])
        self.assertIn("relógio", comparison["por_que_mudou"])

    def test_relatorio_diz_o_que_nao_prova(self):
        report = report_module.build_report(self._result())
        self.assertIn("Não prova", report["o_que_este_backtest_nao_prova"])
        text = report_module.render_text(report)
        self.assertIn("BACKTEST HONESTO", text)
        self.assertIn("PREMISSAS", text)

    def test_retornos_em_pct_usam_patrimonio_da_hora(self):
        result = self._result()
        returns = trade_pct_returns(result.records)
        self.assertAlmostEqual(returns[0], 30.91 / 10000, places=6)
        self.assertAlmostEqual(returns[1], 10.86 / 10030.91, places=6)


class SimulatedClockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "clock.db")
        self.db.initialize()
        self.db.reset_wallet(Decimal("10000"))
        # Posição long fechada com prejuízo de 10 USDT no dia 10/11/2026.
        position = Position(
            id=0,
            symbol="BTCUSDT",
            side="long",
            quantity=0.04,
            entry_price=Decimal("50000"),
            avg_entry_price=Decimal("50000"),
            current_price=Decimal("49750"),
            stop_price=Decimal("49000"),
            strategy_id="trend_trail",
            status="closed",
            opened_at="2026-11-10T10:00:00+00:00",
            closed_at="2026-11-10T12:00:00+00:00",
            realized_pnl=Decimal("-10"),
            fees_paid=Decimal("0"),
        )
        position_id = self.db.create_position(position)
        self.db.create_trade(
            Trade(
                id=0,
                position_id=position_id,
                symbol="BTCUSDT",
                side="buy",
                quantity=0.04,
                price=Decimal("50000"),
                fee=Decimal("0"),
                spread_cost=Decimal("0"),
                slippage_cost=Decimal("0"),
                total_cost=Decimal("0"),
                is_entry=True,
                executed_at="2026-11-10T10:00:00+00:00",
                strategy_id="trend_trail",
            )
        )
        self.db.create_trade(
            Trade(
                id=0,
                position_id=position_id,
                symbol="BTCUSDT",
                side="sell",
                quantity=0.04,
                price=Decimal("49750"),
                fee=Decimal("0"),
                spread_cost=Decimal("0"),
                slippage_cost=Decimal("0"),
                total_cost=Decimal("0"),
                is_entry=False,
                executed_at="2026-11-10T12:00:00+00:00",
                strategy_id="trend_trail",
            )
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_sem_relogio_simulado_o_dia_do_backtest_nao_existe(self):
        # Sem o relógio simulado, "hoje" é o dia real — o trade de
        # novembro não cai nele e o realizado do dia é zero.
        self.assertEqual(realized_pnl_today_utc(self.db), Decimal("0.0000"))

    def test_com_relogio_simulado_a_regra_olha_o_dia_do_candle(self):
        with simulated_clock() as clock:
            clock._now = datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc)
            self.assertEqual(
                realized_pnl_today_utc(self.db), Decimal("-10.0000")
            )
            clock._now = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)
            self.assertEqual(realized_pnl_today_utc(self.db), Decimal("0.0000"))

    def test_relogio_e_restaurado_depois_do_uso(self):
        original = daily_loss_module.datetime
        with simulated_clock():
            self.assertIsNot(daily_loss_module.datetime, original)
        self.assertIs(daily_loss_module.datetime, original)


class RunnerSyntheticTests(unittest.TestCase):
    def test_runner_com_candles_sinteticos(self):
        # Subida forte (aquece, entra comprado) e depois queda que bate
        # no stop: tem que haver pelo menos 1 posição fechada por stop.
        candles_5m = _rising_5m(300, start=50000.0, step=10.0)
        # Lote 11: os candles operados (após o aquecimento) precisam de
        # volume acima de 1,5x a média dos 20 anteriores, senão o filtro
        # barra a entrada e o teste não exercita o runner.
        candles_5m += _rising_5m(
            60, start=50000.0 + 300 * 10.0, step=10.0, volume=200.0
        )
        drop_start = 50000.0 + 360 * 10.0
        for i in range(60):
            candles_5m.append(
                _candle(
                    BASE_TS + (360 + i) * 300_000,
                    drop_start - i * 120.0,
                    step=8.0,
                    bearish=True,
                )
            )
        candles_15m = _rising_15m(200, start=50000.0, step=30.0)
        result = run_backtest(candles_5m, candles_15m, warmup=300)
        self.assertEqual(result.candles_5m, 420)
        self.assertEqual(result.candles_operated, 120)
        self.assertGreaterEqual(len(result.records), 1)
        # A queda bateu no stop — que já tinha subido com o trailing
        # durante a alta, por isso o motivo é "trailing" (o stop
        # original, sem andar, é coberto pelo teste unitário de
        # classify_stop_close).
        reasons = {record["reason"] for record in result.records}
        self.assertTrue(reasons <= {"stop", "trailing", "close"})
        self.assertIn("trailing", reasons)
        # Custos cobrados: cada posição paga taxa + slippage.
        self.assertGreater(result.total_fees, 0)
        self.assertGreater(result.total_slippage, 0)
        # Líquido = bruto − taxas − slippage, até os centavos.
        self.assertAlmostEqual(
            float(result.net_equity_final),
            float(result.gross_equity_final)
            - float(result.total_fees)
            - float(result.total_slippage),
            places=2,
        )
        report = report_module.build_report(result)
        self.assertIn("premissas", report)
        self.assertIn("monte_carlo", report)


if __name__ == "__main__":
    unittest.main()
