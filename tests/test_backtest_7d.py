"""Testes do backtest de 7 dias (Lote 12).

A janela virou um parâmetro: 30 dias continua sendo o padrão (a régua,
sem mudar nenhum número dela) e 7 dias é o ciclo semanal, com a mesma
janela final (05/12/2026), o mesmo aquecimento e as mesmas premissas.
A divisão dentro/fora da amostra é proporcional à janela (primeiros
~2/3 dentro, o resto fora).
"""

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from cryptobot_lab.backtest import report as report_module
from cryptobot_lab.backtest.runner import (
    BacktestResult,
    build_parser,
    default_out,
    run_backtest,
    split_days,
    window_candle_counts,
    window_dates,
)
from cryptobot_lab.core.indicators import Candle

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


def _rising_5m(count, start=50000.0, step=10.0):
    return [
        _candle(BASE_TS + i * 300_000, start + i * step, step=8.0)
        for i in range(count)
    ]


def _rising_15m(count, start=50000.0, step=30.0):
    return [
        _candle(BASE_TS + i * 900_000, start + i * step, step=20.0)
        for i in range(count)
    ]


class SplitDaysTests(unittest.TestCase):
    def test_30_dias_continua_20_dentro_e_10_fora(self):
        # A régua não muda: 30 dias continua 20 + 10, como antes.
        self.assertEqual(split_days(30), (20, 10))

    def test_7_dias_da_5_dentro_e_2_fora(self):
        # Proporcional: ~2/3 de 7 dias dentro (5), o resto fora (2).
        self.assertEqual(split_days(7), (5, 2))

    def test_divisao_sempre_soma_a_janela(self):
        for days in (1, 2, 3, 5, 7, 14, 21, 30, 60):
            inside, outside = split_days(days)
            self.assertEqual(inside + outside, days)
            self.assertGreaterEqual(inside, 1)

    def test_1_dia_nao_tem_fora_da_amostra(self):
        # Não inventa divisão que não existe: tudo dentro, zero fora.
        self.assertEqual(split_days(1), (1, 0))


class WindowDatesTests(unittest.TestCase):
    def test_7_dias_termina_em_05_12_e_comeca_em_28_11(self):
        start, end = window_dates(7)
        self.assertEqual(end, datetime(2026, 12, 5, 21, 52, tzinfo=timezone.utc))
        self.assertEqual(start, datetime(2026, 11, 28, 21, 52, tzinfo=timezone.utc))

    def test_30_dias_comeca_em_05_11(self):
        start, end = window_dates(30)
        self.assertEqual(end, datetime(2026, 12, 5, 21, 52, tzinfo=timezone.utc))
        self.assertEqual(start, datetime(2026, 11, 5, 21, 52, tzinfo=timezone.utc))

    def test_toda_janela_termina_no_mesmo_dia(self):
        # Só o começo muda; o fim é sempre 05/12/2026.
        for days in (7, 14, 30):
            _, end = window_dates(days)
            self.assertEqual(
                end, datetime(2026, 12, 5, 21, 52, tzinfo=timezone.utc)
            )

    def test_quantidade_de_candles(self):
        # 7 dias: 2016 operados + 300 de aquecimento; 30 dias: 8640 + 300.
        self.assertEqual(window_candle_counts(7), (2016, 2316))
        self.assertEqual(window_candle_counts(30), (8640, 8940))


class CliTests(unittest.TestCase):
    def test_padrao_e_30_dias(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.days, 30)

    def test_days_7_e_aceito(self):
        args = build_parser().parse_args(["--days", "7"])
        self.assertEqual(args.days, 7)

    def test_nome_do_arquivo_muda_com_a_janela(self):
        self.assertEqual(default_out(7), "backtest_7d_honesto.json")
        self.assertEqual(default_out(30), "backtest_30d_honesto.json")


class RunnerWindowTests(unittest.TestCase):
    def _synthetic(self, count_5m):
        candles_5m = _rising_5m(300, start=50000.0, step=10.0)
        candles_5m += _rising_5m(
            count_5m - 300, start=50000.0 + 300 * 10.0, step=10.0
        )
        drop_start = 50000.0 + count_5m * 10.0
        for i in range(60):
            candles_5m.append(
                _candle(
                    BASE_TS + (count_5m + i) * 300_000,
                    drop_start - i * 120.0,
                    step=8.0,
                    bearish=True,
                )
            )
        candles_15m = _rising_15m(300, start=50000.0, step=30.0)
        return candles_5m, candles_15m

    def test_padrao_sem_days_e_30(self):
        candles_5m, candles_15m = self._synthetic(120)
        result = run_backtest(candles_5m, candles_15m, warmup=300)
        self.assertEqual(result.days, 30)
        self.assertEqual(result.in_sample_days, 20)
        self.assertEqual(result.out_sample_days, 10)

    def test_janela_de_2_dias_tem_corte_proporcional(self):
        # 2 dias: 1 dentro + 1 fora; o corte cai no candle 300 + 288.
        candles_5m, candles_15m = self._synthetic(700)
        result = run_backtest(candles_5m, candles_15m, warmup=300, days=2)
        self.assertEqual(result.days, 2)
        self.assertEqual(result.in_sample_days, 1)
        self.assertEqual(result.out_sample_days, 1)
        self.assertEqual(result.cut_ts, candles_5m[300 + 288].timestamp)

    def test_janela_de_7_dias_com_poucos_candles_limita_o_corte(self):
        # 7 dias precisam de 2316 candles; com menos, o corte é
        # limitado ao último candle (tudo dentro da amostra) — o mesmo
        # comportamento de antes para janelas curtas de teste.
        candles_5m, candles_15m = self._synthetic(400)
        result = run_backtest(candles_5m, candles_15m, warmup=300, days=7)
        self.assertEqual(result.days, 7)
        self.assertEqual(result.in_sample_days, 5)
        self.assertEqual(result.out_sample_days, 2)


class ReportWindowTests(unittest.TestCase):
    def _result(self, days=7):
        result = BacktestResult()
        result.days = days
        inside, outside = split_days(days)
        result.in_sample_days = inside
        result.out_sample_days = outside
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
        ]
        result.signals = {"BUY": 1, "SELL": 0}
        result.stops = 0
        result.closes_close = 0
        result.total_fees = Decimal("4.04")
        result.total_slippage = Decimal("5.05")
        result.gross_equity_final = Decimal("10040")
        result.gross_realized = Decimal("40")
        result.net_equity_final = Decimal("10030.91")
        result.net_realized = Decimal("30.91")
        result.peak_gross_equity = Decimal("10040")
        result.max_drawdown_gross = Decimal("0")
        result.operated_start_ts = BASE_TS
        result.operated_end_ts = BASE_TS + days * 288 * 300_000
        result.window_start_ts = BASE_TS
        result.window_end_ts = BASE_TS + days * 288 * 300_000
        result.candles_5m = days * 288 + 300
        result.candles_operated = days * 288
        result.cut_ts = BASE_TS + inside * 288 * 300_000
        result.equity_at_cut = Decimal("10030.91")
        result.sizing = {"risk_per_trade_pct": 2.0, "max_position_pct": 20.0}
        return result

    def test_relatorio_de_7_dias_mostra_a_janela(self):
        report = report_module.build_report(self._result(days=7))
        self.assertEqual(
            report["titulo"], "Backtest honesto — 7 dias (trend_trail, BTCUSDT)"
        )
        self.assertEqual(report["janela"]["dias_operados"], 7)
        self.assertEqual(report["janela"]["dentro_da_amostra_dias"], 5)
        self.assertEqual(report["janela"]["fora_da_amostra_dias"], 2)
        text = report_module.render_text(report)
        self.assertIn("7 DIAS", text)
        self.assertIn("NÃO é a régua de 30 dias", text)

    def test_relatorio_de_30_dias_continua_igual(self):
        report = report_module.build_report(self._result(days=30))
        self.assertEqual(
            report["titulo"], "Backtest honesto — 30 dias (trend_trail, BTCUSDT)"
        )
        self.assertEqual(report["janela"]["dias_operados"], 30)
        self.assertEqual(report["janela"]["dentro_da_amostra_dias"], 20)
        self.assertEqual(report["janela"]["fora_da_amostra_dias"], 10)
        text = report_module.render_text(report)
        self.assertIn("a régua de calibração", text)

    def test_premissas_falam_da_janela_real(self):
        report = report_module.build_report(self._result(days=7))
        text = "\n".join(report["premissas"])
        self.assertIn("7 dias operados", text)
        self.assertIn("Não é a régua de 30 dias", text)
        self.assertIn("sorteando 1 operação", text)
        self.assertIn("5 dias dentro", text)
        self.assertIn("2 dias fora", text)
        self.assertIn("validação é fraca", text)

    def test_premissas_de_30_dias_nao_mudam(self):
        report = report_module.build_report(self._result(days=30))
        text = "\n".join(report["premissas"])
        self.assertIn("30 dias operados", text)
        self.assertIn("mesma da régua dos lotes anteriores", text)
        self.assertNotIn("validação é fraca", text)

    def test_comparacao_com_regua_so_vale_para_30_dias(self):
        report_7 = report_module.build_report(self._result(days=7))
        comparison = report_7["comparacao_com_regua"]
        self.assertFalse(comparison["aplicavel"])
        self.assertIn("não vale", comparison["motivo"])
        text = report_module.render_text(report_7)
        self.assertIn("não se aplica", text)

        report_30 = report_module.build_report(self._result(days=30))
        self.assertTrue(report_30["comparacao_com_regua"]["aplicavel"])
        self.assertEqual(
            report_30["comparacao_com_regua"]["regua_main_antes"][
                "patrimonio_final_liquido"
            ],
            9615.93,
        )

    def test_divisao_dentro_fora_usa_a_janela(self):
        report = report_module.build_report(self._result(days=7))
        self.assertEqual(
            report["dentro_da_amostra"]["periodo"],
            "primeiros 5 dias operados (para observar)",
        )
        self.assertEqual(
            report["fora_da_amostra"]["periodo"],
            "últimos 2 dias operados (para validar)",
        )

    def test_o_que_nao_prova_fala_dos_dias_reais(self):
        report = report_module.build_report(self._result(days=7))
        self.assertIn("7 dias são pouco", report["o_que_este_backtest_nao_prova"])
        self.assertIn(
            "últimos 2 dias", report["o_que_este_backtest_nao_prova"]
        )
        report_30 = report_module.build_report(self._result(days=30))
        self.assertIn(
            "30 dias são pouco", report_30["o_que_este_backtest_nao_prova"]
        )


if __name__ == "__main__":
    unittest.main()
