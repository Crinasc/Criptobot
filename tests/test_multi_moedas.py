"""Testes do Lote 10 — Multi-moedas: o robô opera 5 moedas em vez de só BTC.

Cobre: duas moedas com posição aberta ao mesmo tempo; stop numa moeda
não travando entrada na outra; pausa pós-stop por símbolo (inclusive
migração do valor global antigo); índice único por (estratégia, moeda)
com migração do banco antigo; regra diária global travando novas
entradas em todas as moedas; lista de moedas guardada e mudada na tela
(via settings); motor varrendo as 5 moedas; reconciliação cobrindo as
5 moedas.

Nenhum teste toca a rede nem envia ordens reais.
"""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.backtest import report as report_module  # noqa: F401  (ordem do import evita o ciclo runner<->report)
from cryptobot_lab.backtest.runner import run_backtest
from cryptobot_lab.core.background_engine import BackgroundEngine
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.risk import RiskGate
from cryptobot_lab.core.strategy import SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import (
    DEFAULT_SYMBOLS,
    Database,
    Position,
    Settings,
    normalize_symbols,
)

try:
    from tests.conftest import FakeFuturesClient
except ImportError:  # unittest discover -s tests
    from conftest import FakeFuturesClient

BASE_TS = 1_800_000_000_000  # abertura de um candle de 5m
CANDLE_5M = 300_000


def _position(strategy_id: str, symbol: str) -> Position:
    return Position(
        id=0,
        symbol=symbol,
        side="long",
        quantity=0.01,
        entry_price=50000.0,
        avg_entry_price=50000.0,
        current_price=50000.0,
        stop_price=49000.0,
        strategy_id=strategy_id,
        status="open",
        opened_at="",
        closed_at="",
        realized_pnl=0.0,
        fees_paid=0.0,
        exchange_stop_id="",
    )


def _has_index(db, name: str) -> bool:
    with sqlite3.connect(str(db.path)) as connection:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
            (name,),
        ).fetchone()
    return row is not None


def _events(db, kind="Sistema"):
    with sqlite3.connect(str(db.path)) as connection:
        return [
            description
            for (description,) in connection.execute(
                "SELECT description FROM app_events WHERE kind = ? ORDER BY id",
                (kind,),
            ).fetchall()
        ]


class FakeMarketClient:
    """Cliente de mercado falso, sem rede (mesmo padrão dos outros testes)."""

    def __init__(self, base_price: float = 50000.0):
        self.base_price = base_price
        self.klines = []
        for i in range(160):
            close = base_price - i * 5
            self.klines.append([
                1_700_000_000_000 + i * 300_000,
                close + 2,
                close + 3,
                close - 3,
                close,
                100.0,
            ])
        self.klines_symbols: set[str] = set()

    def futures_symbol_ticker(self, symbol: str):
        return {"price": str(self.base_price)}

    def futures_klines(self, symbol: str, interval: str, limit: int):
        self.klines_symbols.add(symbol)
        return self.klines[-limit:]


def _build_engine(database: Database, market) -> BackgroundEngine:
    def fake_init(self):
        self.market_client = market

    with patch.object(BackgroundEngine, "_init_market_client", fake_init):
        return BackgroundEngine(database, Settings(), poll_interval_seconds=3600)


class SymbolsSettingsTests(unittest.TestCase):
    """A lista de moedas vive no banco e é mudada sem mexer em código."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "symbols.db")
        self.db.initialize()

    def test_banco_novo_nasce_com_as_5_moedas(self):
        self.assertEqual(
            tuple(self.db.load_settings().symbols), tuple(DEFAULT_SYMBOLS)
        )
        self.assertEqual(
            list(DEFAULT_SYMBOLS),
            ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"],
        )

    def test_banco_antigo_migra_sozinho_para_a_lista_nova(self):
        """Banco sem a coluna ``symbols``: initialize() cria e preenche."""
        db_path = Path(self.temp_dir.name) / "antigo.db"
        connection = sqlite3.connect(db_path)
        connection.execute(
            "CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1),"
            " binance_api_key TEXT NOT NULL DEFAULT '')"
        )
        connection.commit()
        connection.close()
        old_db = Database(db_path)
        old_db.initialize()
        self.assertEqual(
            tuple(old_db.load_settings().symbols), tuple(DEFAULT_SYMBOLS)
        )

    def test_lista_guardada_e_mudada_sem_mexer_em_codigo(self):
        self.db.save_settings(
            replace(self.db.load_settings(), symbols=("BTCUSDT", "ETHUSDT"))
        )
        self.assertEqual(
            tuple(self.db.load_settings().symbols), ("BTCUSDT", "ETHUSDT")
        )
        self.db.save_settings(
            replace(
                self.db.load_settings(),
                symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
            )
        )
        self.assertEqual(
            tuple(self.db.load_settings().symbols),
            ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        )

    def test_lista_vazia_e_rejeitada(self):
        with self.assertRaises(ValueError):
            self.db.save_settings(replace(self.db.load_settings(), symbols=()))

    def test_tirar_moeda_com_posicao_aberta_e_liberado(self):
        # Tirar a moeda da lista com posição aberta é liberado: a
        # posição continua sendo gerenciada (stop/trailing) até fechar,
        # só sem novas entradas naquela moeda.
        engine = ExecutionEngine(self.db)
        result = engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        self.db.save_settings(
            replace(
                self.db.load_settings(),
                symbols=("ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"),
            )
        )
        self.assertEqual(
            tuple(self.db.load_settings().symbols),
            ("ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"),
        )
        self.assertIsNotNone(self.db.get_open_position("trend_trail", "BTCUSDT"))

    def test_normalize_symbols_aceita_texto_e_tira_repetido(self):
        self.assertEqual(
            normalize_symbols("btcusdt, ETHUSDT, BTCUSDT"),
            ["BTCUSDT", "ETHUSDT"],
        )
        self.assertEqual(
            normalize_symbols('["SOLUSDT", "XRPUSDT"]'),
            ["SOLUSDT", "XRPUSDT"],
        )
        self.assertEqual(normalize_symbols(""), list(DEFAULT_SYMBOLS))


class UniqueOpenPositionPerSymbolTests(unittest.TestCase):
    """Índice único por (estratégia, moeda), com migração do banco antigo."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "index.db")
        self.db.initialize()

    def test_initialize_cria_indice_novo_e_remove_o_velho(self):
        self.assertTrue(
            _has_index(self.db, "idx_positions_open_per_strategy_symbol")
        )
        self.assertFalse(_has_index(self.db, "idx_positions_open_per_strategy"))

    def test_banco_antigo_com_indice_velho_e_migrado(self):
        with sqlite3.connect(str(self.db.path)) as connection:
            connection.execute(
                "DROP INDEX idx_positions_open_per_strategy_symbol"
            )
            connection.execute(
                "CREATE UNIQUE INDEX idx_positions_open_per_strategy "
                "ON positions(strategy_id) WHERE status = 'open'"
            )
            connection.commit()
        self.db.initialize()
        self.assertFalse(_has_index(self.db, "idx_positions_open_per_strategy"))
        self.assertTrue(
            _has_index(self.db, "idx_positions_open_per_strategy_symbol")
        )

    def test_duas_moedas_com_posicao_aberta_ao_mesmo_tempo(self):
        self.db.create_position(_position("trend_trail", "BTCUSDT"))
        self.db.create_position(_position("trend_trail", "ETHUSDT"))
        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        self.assertEqual(len(open_positions), 2)
        self.assertEqual(
            {p.symbol for p in open_positions}, {"BTCUSDT", "ETHUSDT"}
        )

    def test_segunda_posicao_na_mesma_moeda_falha(self):
        self.db.create_position(_position("trend_trail", "BTCUSDT"))
        with self.assertRaises(ValueError) as caught:
            self.db.create_position(_position("trend_trail", "BTCUSDT"))
        self.assertIn("Já existe uma posição aberta", str(caught.exception))
        self.assertIn("BTCUSDT", str(caught.exception))

    def test_duplicata_na_mesma_moeda_nao_quebra_a_inicializacao(self):
        with sqlite3.connect(str(self.db.path)) as connection:
            connection.execute(
                "DROP INDEX idx_positions_open_per_strategy_symbol"
            )
            for _ in range(2):
                connection.execute(
                    "INSERT INTO positions (symbol, side, quantity, entry_price,"
                    " avg_entry_price, current_price, stop_price, strategy_id,"
                    " status, opened_at) VALUES "
                    "('BTCUSDT', 'long', 0.01, 50000, 50000, 50000, 49000,"
                    " 'trend_trail', 'open', '')"
                )
            connection.commit()
        self.db.initialize()
        self.assertFalse(
            _has_index(self.db, "idx_positions_open_per_strategy_symbol")
        )
        self.assertTrue(
            any("mais de uma posição aberta" in text for text in _events(self.db))
        )
        # Resolvida a duplicata, a próxima inicialização cria o índice.
        first = self.db.get_open_position("trend_trail", "BTCUSDT")
        stored = self.db.get_position(first.id)
        self.db.update_position(
            Position(**{**stored.__dict__, "status": "closed"})
        )
        self.db.initialize()
        self.assertTrue(
            _has_index(self.db, "idx_positions_open_per_strategy_symbol")
        )


class TwoSymbolsOpenAtOnceTests(unittest.TestCase):
    """Duas moedas com posição aberta ao mesmo tempo, sem interferência."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "duas.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)

    def test_btc_e_eth_abertos_juntos_e_fechados_separados(self):
        btc = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(btc.success, btc.message)
        eth = self.engine.execute_buy(
            "trend_trail", "ETHUSDT", 3000.0, 0.1, stop_price=2900.0
        )
        self.assertTrue(eth.success, eth.message)

        self.assertIsNotNone(self.db.get_open_position("trend_trail", "BTCUSDT"))
        self.assertIsNotNone(self.db.get_open_position("trend_trail", "ETHUSDT"))
        self.assertEqual(len(self.db.get_open_positions()), 2)

        # Segunda compra na MESMA moeda falha; na outra, não é afetada.
        again = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertFalse(again.success)
        self.assertIn("Já existe posição long", again.message)

        # Fechar BTC não toca ETH.
        closed = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 51000.0, close_position=True
        )
        self.assertTrue(closed.success, closed.message)
        self.assertIsNone(self.db.get_open_position("trend_trail", "BTCUSDT"))
        self.assertIsNotNone(self.db.get_open_position("trend_trail", "ETHUSDT"))


class StopPausePerSymbolTests(unittest.TestCase):
    """Pausa pós-stop por moeda: stop em BTC não trava entradas em ETH."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "pausa.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.btc = TrendTrailStrategy(self.db, self.engine, symbol="BTCUSDT")
        self.eth = TrendTrailStrategy(self.db, self.engine, symbol="ETHUSDT")

    def test_stop_em_btc_nao_trava_eth(self):
        self.btc.notify_stop_out("long", BASE_TS)
        # BTC: trava no candle do stop e no seguinte; libera no terceiro.
        self.assertTrue(self.btc._stop_pause_blocked(BASE_TS))
        self.assertTrue(self.btc._stop_pause_blocked(BASE_TS + CANDLE_5M))
        self.assertFalse(self.btc._stop_pause_blocked(BASE_TS + 2 * CANDLE_5M))
        # ETH: nada travado, no mesmo candle.
        self.assertFalse(self.eth._stop_pause_blocked(BASE_TS))
        self.assertFalse(self.eth._stop_pause_blocked(BASE_TS + CANDLE_5M))

    def test_pausa_por_moeda_gravada_no_banco_e_sobrevive_a_restart(self):
        self.btc.notify_stop_out("long", BASE_TS)
        self.assertEqual(
            self.db.get_last_stop_exit_ms("BTCUSDT"), BASE_TS
        )
        self.assertEqual(self.db.get_last_stop_exit_ms("ETHUSDT"), 0)

        restarted_btc = TrendTrailStrategy(self.db, self.engine, symbol="BTCUSDT")
        restarted_eth = TrendTrailStrategy(self.db, self.engine, symbol="ETHUSDT")
        self.assertEqual(restarted_btc._last_stop_exit_ts, BASE_TS)
        self.assertEqual(restarted_eth._last_stop_exit_ts, 0)
        self.assertTrue(restarted_btc._stop_pause_blocked(BASE_TS + CANDLE_5M))
        self.assertFalse(restarted_eth._stop_pause_blocked(BASE_TS + CANDLE_5M))

    def test_stop_global_antigo_migra_para_o_btc(self):
        """Stop registrado antes do Lote 10 (só coluna global)."""
        self.db.record_last_stop_exit(BASE_TS)
        self.db.initialize()
        self.assertEqual(
            self.db.get_last_stop_exit_ms("BTCUSDT"), BASE_TS
        )
        # O stop antigo só podia ser de BTC (única moeda do robô): as
        # outras moedas não herdam a pausa — e a coluna global é zerada
        # na migração para não vazar para elas.
        self.assertEqual(self.db.get_last_stop_exit_ms("ETHUSDT"), 0)
        self.assertEqual(self.db.load_settings().last_stop_exit_ms, 0)

    def test_stop_em_btc_nao_impede_entrada_em_eth_no_motor(self):
        # BTC tomou stop: a pausa trava só o BTC.
        self.btc.notify_stop_out("long", BASE_TS)
        self.btc.entries_enabled = True
        self.eth.entries_enabled = True
        # A entrada em ETH passa pelo porteiro e pela trava de 1 posição
        # por moeda — nada disso vê o stop do BTC.
        result = self.engine.execute_buy(
            "trend_trail", "ETHUSDT", 3000.0, 0.1, stop_price=2900.0
        )
        self.assertTrue(result.success, result.message)
        self.assertIsNotNone(self.db.get_open_position("trend_trail", "ETHUSDT"))


class DailyLossGlobalTests(unittest.TestCase):
    """Regra diária continua global: bateu, trava TODAS as moedas."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "diaria.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.gate = RiskGate(self.db)

    def _lose_300_today(self):
        # Perda de ~300 USDT hoje (limite do dia: 2% de 10.000 = 200).
        bought = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(bought.success, bought.message)
        closed = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 47000.0, close_position=True
        )
        self.assertTrue(closed.success, closed.message)

    def test_regra_diaria_trava_todas_as_moedas(self):
        self._lose_300_today()
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"):
            decision = self.gate.authorize_entry(symbol=symbol)
            self.assertFalse(decision.allowed, symbol)
            self.assertIn("Limite de perda do dia", decision.reason)

    def test_regra_diaria_nao_trava_fechamentos(self):
        self._lose_300_today()
        self.assertTrue(self.gate.authorize_close().allowed)


class EngineSweepsFiveSymbolsTests(unittest.TestCase):
    """O motor varre as 5 moedas a cada ciclo, cada uma independente."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "varredura.db")
        self.db.initialize()
        self.market = FakeMarketClient()
        self.engine = _build_engine(self.db, self.market)

    def tearDown(self):
        self.engine.stop()

    def test_cinco_instancias_uma_por_moeda(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()

        self.assertEqual(len(self.engine.strategies), 5)
        symbols = {s.symbol for s in self.engine.strategies.values()}
        self.assertEqual(symbols, set(DEFAULT_SYMBOLS))
        for key, strategy in self.engine.strategies.items():
            self.assertEqual(key, f"trend_trail@{strategy.symbol}")
            self.assertTrue(strategy.entries_enabled)
            self.assertTrue(strategy.indicators.is_ready())

    def test_candle_de_uma_moeda_nao_toca_as_outras(self):
        self.db.save_settings(replace(self.db.load_settings(), bot_enabled=True))
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        self.assertEqual(self.market.klines_symbols, set(DEFAULT_SYMBOLS))

        last_btc = self.engine._strategy_last_ts["trend_trail@BTCUSDT"]
        last_eth = self.engine._strategy_last_ts["trend_trail@ETHUSDT"]
        self.engine._process_candle(
            Candle(
                timestamp=last_eth + CANDLE_5M,
                open=50000,
                high=50100,
                low=49900,
                close=50050,
                volume=100,
            ),
            symbol="ETHUSDT",
            timeframe="5m",
        )
        # Só a instância de ETH avançou; a de BTC ficou onde estava.
        self.assertEqual(
            self.engine._strategy_last_ts["trend_trail@ETHUSDT"],
            last_eth + CANDLE_5M,
        )
        self.assertEqual(
            self.engine._strategy_last_ts["trend_trail@BTCUSDT"], last_btc
        )

    def test_moeda_retirada_da_lista_sem_posicao_sai_do_motor(self):
        # Robô desligado no setup: o warm-up não abre posições surpresa
        # (a avaliação inicial com o robô ligado poderia abrir short
        # na tendência de baixa do fake) e a lista pode ser mudada livre.
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        self.assertEqual(len(self.engine.strategies), 5)

        self.db.save_settings(
            replace(self.db.load_settings(), symbols=("BTCUSDT", "ETHUSDT"))
        )
        self.engine.reload_strategies()
        self.assertEqual(
            {s.symbol for s in self.engine.strategies.values()},
            {"BTCUSDT", "ETHUSDT"},
        )

    def test_moeda_retirada_com_posicao_aberta_continua_gerenciada(self):
        # Robô desligado no setup (ver teste acima): nenhuma posição
        # surpresa do warm-up — só a de SOL, aberta à mão.
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        bought = self.engine.engine.execute_buy(
            "trend_trail", "SOLUSDT", 200.0, 1.0, stop_price=190.0
        )
        self.assertTrue(bought.success, bought.message)

        self.db.save_settings(
            replace(self.db.load_settings(), symbols=("BTCUSDT", "ETHUSDT"))
        )
        self.engine.reload_strategies()
        # SOL continua no motor (gestão da posição), mas sem novas entradas.
        self.assertIn("trend_trail@SOLUSDT", self.engine.strategies)
        self.assertFalse(
            self.engine.strategies["trend_trail@SOLUSDT"].entries_enabled
        )
        self.assertIsNotNone(self.db.get_open_position("trend_trail", "SOLUSDT"))


class ReconcileCoversFiveSymbolsTests(unittest.TestCase):
    """A reconciliação com a Binance cobre as 5 moedas."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "reconcilia.db")
        self.db.initialize()
        self.futures = FakeFuturesClient()
        self.engine = ExecutionEngine(
            self.db, futures_client_factory=lambda s: self.futures
        )
        self.db.save_settings(
            Settings(
                execution_mode="demo",
                execution_product="usdm_futures",
                futures_api_key="k" * 30,
                futures_api_secret="s" * 30,
                futures_connected=True,
                futures_can_trade=True,
            )
        )

    def test_posicao_externa_em_eth_e_importada(self):
        # Posição manual na Binance só em ETH: o robô descobre e importa.
        self.futures.binance_position_symbol = "ETHUSDT"
        self.futures.binance_position_amt = 0.05
        self.futures.binance_entry_price = 3000.0
        self.futures.binance_mark_price = 3100.0
        self.futures.open_stops_symbol = "ETHUSDT"
        self.futures.open_stops = [{"algoId": 777, "triggerPrice": 2900.0}]
        self.futures.free_usdt = 9850.0  # 10000 - 150 de margem

        summary = self.engine.reconcile_futures_positions()

        self.assertEqual(summary["checked_symbols"], sorted(DEFAULT_SYMBOLS))
        self.assertEqual(len(summary["imported_external"]), 1)
        imported = summary["imported_external"][0]
        self.assertEqual(imported["symbol"], "ETHUSDT")
        position = self.db.get_open_position("binance", "ETHUSDT")
        self.assertIsNotNone(position)
        self.assertIsNone(self.db.get_open_position("binance", "BTCUSDT"))


class BacktestPerSymbolTests(unittest.TestCase):
    """O backtest honesto roda por moeda (mesma janela, mesmo código)."""

    def test_relatorio_por_moeda_usa_o_simbolo_certo(self):
        from cryptobot_lab.backtest import report as report_module
        from cryptobot_lab.backtest.runner import BacktestResult

        result = BacktestResult(symbol="ETHUSDT")
        report = report_module.build_report(result)
        self.assertIn("ETHUSDT", report["titulo"])
        self.assertEqual(report["janela"]["simbolo"], "ETHUSDT")
        # A régua da main só existe para BTC: ETH não compara com o BTC.
        self.assertIsNone(report["comparacao_com_regua"]["regua_main_antes"])
        text = "\n".join(report["premissas"])
        self.assertIn("ETHUSDT", text)
        self.assertNotIn("BTCUSDT", text)

    def test_relatorio_btc_mantem_a_comparacao_com_a_regua(self):
        from cryptobot_lab.backtest import report as report_module
        from cryptobot_lab.backtest.runner import BacktestResult

        result = BacktestResult(symbol="BTCUSDT")
        report = report_module.build_report(result)
        self.assertEqual(
            report["comparacao_com_regua"]["regua_main_antes"][
                "patrimonio_final_liquido"
            ],
            9615.93,
        )

    def test_run_backtest_aceita_symbol(self):
        from cryptobot_lab.core.indicators import Candle as BT_Candle

        candles_5m = []
        candles_15m = []
        price = 3000.0
        for i in range(700):
            price += 1.0 if i % 2 == 0 else -0.5
            candles_5m.append(
                BT_Candle(
                    timestamp=1_700_000_000_000 + i * 300_000,
                    open=price - 1,
                    high=price + 2,
                    low=price - 2,
                    close=price,
                    volume=100.0,
                )
            )
        for i in range(234):
            candles_15m.append(
                BT_Candle(
                    timestamp=1_700_000_000_000 + i * 900_000,
                    open=price - 1,
                    high=price + 2,
                    low=price - 2,
                    close=price,
                    volume=100.0,
                )
            )
        result = run_backtest(candles_5m, candles_15m, warmup=300, symbol="ETHUSDT")
        self.assertEqual(result.symbol, "ETHUSDT")
        self.assertEqual(result.candles_operated, 400)


if __name__ == "__main__":
    unittest.main()
