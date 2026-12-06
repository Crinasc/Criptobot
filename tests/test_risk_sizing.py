"""Testes do dimensionamento por risco (Lote 9 — Decisão 5).

O tamanho da entrada sai do risco, não de um percentual fixo:

    valor em risco = patrimônio × risco por operação (2%)
    quantidade = valor em risco ÷ (distância até o stop + taxa por unidade)
    quantidade = menor entre (pelo risco, pelo teto de 20%, pelo saldo livre)

Taxa taker 0,04% por lado, já incluída na conta (ideia do Jesse):
a perda no stop é quantidade × distância + taxas de entrada e saída,
então a taxa entra no denominador para a perda caber no risco.

Todos os valores de exemplo foram calculados à mão (Decimal) antes de
escrever o teste — ver os comentários de cada caso.
"""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from cryptobot_lab.core.daily_loss import daily_limit_hit, daily_loss_limit
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.strategy import TrendTrailStrategy
from cryptobot_lab.data.database import Database


class RiskSizingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "risco.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_risco_manda_quando_stop_longe_com_taxa(self):
        """Stop longe: manda a conta do risco (não o teto), com a taxa.

        Conta de 10.000, risco 2% = 200, entrada 50.000, stop 40.000
        (distância 10.000). Taxa por unidade = 0,04% × (50.000 + 40.000)
        = 36. Quantidade = 200 ÷ (10.000 + 36) = 0,019928... -> 0,01992
        no passo de 0,00001 BTC. Sem a taxa seria 0,02 exato.
        Teto (0,04 BTC) e caixa (0,2 BTC) não mandam aqui.
        """
        qty = self.strategy._sized_quantity(50000.0, 40000.0, side="long")
        self.assertEqual(qty, 0.01992)
        breakdown = self.strategy._sizing_breakdown(50000.0, 40000.0, side="long")
        self.assertEqual(breakdown["equity"], Decimal("10000"))
        self.assertEqual(breakdown["risk_amount"], Decimal("200"))
        self.assertEqual(breakdown["stop_distance"], Decimal("10000"))
        self.assertEqual(breakdown["fee_per_unit"], Decimal("36"))
        self.assertFalse(breakdown["capped"])

    def test_taxa_incluida_na_conta(self):
        """A taxa diminui o tamanho: sem ela a conta daria 0,02 BTC."""
        breakdown = self.strategy._sizing_breakdown(50000.0, 40000.0, side="long")
        self.assertLess(breakdown["qty_by_risk"], Decimal("0.02"))
        self.assertEqual(breakdown["qty_by_risk"], Decimal(200) / Decimal(10036))

    def test_teto_de_20_corta(self):
        """Stop perto: a conta do risco daria 0,19238 BTC, o teto corta para 0,04.

        Entrada 50.000, stop 49.000 (distância 1.000): risco daria
        200 ÷ (1.000 + 39,6) = 0,19238 BTC (9.619 USDT, 96% do
        patrimônio). Teto de 20% = 2.000 USDT ÷ 50.000 = 0,04 BTC.
        A entrada sai com 0,04 BTC e o teto é contado.
        """
        qty = self.strategy._sized_quantity(50000.0, 49000.0, side="long")
        self.assertEqual(qty, 0.04)
        breakdown = self.strategy._sizing_breakdown(50000.0, 49000.0, side="long")
        self.assertTrue(breakdown["capped"])
        self.assertEqual(self.strategy._cap_blocks, 1)

    def test_distancia_minima_teto_resolve(self):
        """Stop colado na entrada: o tamanho explode, o teto resolve."""
        qty = self.strategy._sized_quantity(50000.0, 49999.0, side="long")
        self.assertEqual(qty, 0.04)

    def test_stop_distante_entrada_pequena(self):
        """Stop muito longe: a entrada é pequena, mas acontece.

        Entrada 50.000, stop 30.000 (distância 20.000): 200 ÷ (20.000
        + 32) = 0,009984... -> 0,00998 BTC (499 USDT). O risco continua
        limitado a 2%: se o stop bater, a perda é ~200.
        """
        qty = self.strategy._sized_quantity(50000.0, 30000.0, side="long")
        self.assertEqual(qty, 0.00998)
        self.assertGreater(qty, 0)

    def test_tamanho_minimo_arredonda_para_zero(self):
        """Tamanho menor que 1 passo (0,00001 BTC) não entra.

        Conta de 1 USDT, risco 2% = 0,02: 0,02 ÷ 10.036 = 0,00000199
        BTC — arredonda para zero no passo. Sem tamanho não há entrada.
        """
        self.db.reset_wallet(1.0)
        qty = self.strategy._sized_quantity(50000.0, 40000.0, side="long")
        self.assertEqual(qty, 0.0)

    def test_stop_desconhecido_nao_entra(self):
        """Sem stop válido não há conta: a entrada não acontece."""
        self.assertEqual(self.strategy._sized_quantity(50000.0, 0.0, side="long"), 0.0)
        self.assertEqual(self.strategy._sized_quantity(0.0, 40000.0, side="long"), 0.0)
        # Stop do lado errado (long com stop acima da entrada, short
        # com stop abaixo): não há distância válida.
        self.assertEqual(self.strategy._sized_quantity(50000.0, 51000.0, side="long"), 0.0)
        self.assertEqual(self.strategy._sized_quantity(50000.0, 49000.0, side="short"), 0.0)

    def test_short_usa_mesma_conta(self):
        """Short: mesma fórmula, com o stop acima da entrada.

        Entrada 50.000, stop 60.000 (distância 10.000): taxa por unidade
        = 0,04% × (50.000 + 60.000) = 44. Quantidade = 200 ÷ (10.000
        + 44) = 0,019912... -> 0,01991 BTC.
        """
        qty = self.strategy._sized_quantity(50000.0, 60000.0, side="short")
        self.assertEqual(qty, 0.01991)

    def test_risco_personalizado_muda_tamanho(self):
        """Mudar o risco no parâmetro muda o tamanho (sem mexer em código).

        Risco 1% no lugar de 2%: 100 ÷ 10.036 = 0,009964... -> 0,00996
        BTC — metade do tamanho do risco de 2%.
        """
        self.strategy.params["risk_per_trade_pct"] = 1.0
        qty = self.strategy._sized_quantity(50000.0, 40000.0, side="long")
        self.assertEqual(qty, 0.00996)


class RiskSizingConfigTests(unittest.TestCase):
    """Risco de 2% e teto de 20% guardados no banco + regra diária intacta."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "risco-config.db")
        self.db.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _params(self):
        return json.loads(self.db.get_strategy("trend_trail").parameters)

    def test_risco_2_e_teto_20_no_banco_novo(self):
        """Banco novo já nasce com risco 2% e teto 20%."""
        params = self._params()
        self.assertEqual(params["risk_per_trade_pct"], 2.0)
        self.assertEqual(params["max_position_pct"], 20.0)

    def test_migracao_banco_antigo_1_para_2(self):
        """Banco com o padrão antigo (1%) passa para 2% ao abrir o app."""
        params = self._params()
        params["risk_per_trade_pct"] = 1.0
        with self.db.connection() as connection:
            connection.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
        self.db.initialize()
        self.assertEqual(self._params()["risk_per_trade_pct"], 2.0)

    def test_migracao_nao_mexe_em_risco_personalizado(self):
        """Quem já mudou o risco para outro valor mantém o valor dele."""
        params = self._params()
        params["risk_per_trade_pct"] = 3.0
        with self.db.connection() as connection:
            connection.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
        self.db.initialize()
        self.assertEqual(self._params()["risk_per_trade_pct"], 3.0)

    def test_migracao_preenche_parametro_ausente(self):
        """Parâmetro de risco/teto ausente é preenchido com o padrão novo."""
        params = self._params()
        del params["risk_per_trade_pct"]
        del params["max_position_pct"]
        with self.db.connection() as connection:
            connection.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
        self.db.initialize()
        self.assertEqual(self._params()["risk_per_trade_pct"], 2.0)
        self.assertEqual(self._params()["max_position_pct"], 20.0)

    def test_regra_diaria_nao_mudou(self):
        """A regra diária continua a mesma: max(2% do total, 50% do lucro).

        Com risco de 2% por operação, UM único stop já é uma perda de
        ~2% — num dia sem lucro acumulado, isso já bate o limite diário
        e o robô não entra mais nesse dia. É consequência da escolha
        de 2%, não é bug — e a regra NÃO foi mudada para acomodar.
        """
        settings = self.db.load_settings()
        self.assertEqual(settings.daily_loss_pct, 2.0)
        self.assertEqual(settings.daily_loss_profit_share_pct, 50.0)
        # Conta de 10.000, dia sem lucro: limite = max(200, 0) = 200.
        self.assertEqual(daily_loss_limit(10000, 0), Decimal("200"))
        # Perder 200 (um stop de 2%) já bate o limite do dia.
        self.assertTrue(daily_limit_hit(-200, 10000))
        # Perder 199 ainda não bate.
        self.assertFalse(daily_limit_hit(-199, 10000))


if __name__ == "__main__":
    unittest.main()
