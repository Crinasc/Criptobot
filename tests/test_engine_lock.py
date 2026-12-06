"""Testes da trava contra dois motores e do índice único (B4.5 + C10).

Cobre: segunda instância do motor sobre o mesmo banco é recusada com
mensagem clara; o arquivo de trava fica ao lado do banco e é liberado
no stop(); tentativa de criar segunda posição aberta para a mesma
estratégia falha com erro claro; banco antigo com duplicata não quebra
a inicialização (só registra o problema) e o índice é criado quando
o banco fica limpo.

Nenhum teste toca a rede nem envia ordens.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.core.background_engine import (
    BackgroundEngine,
    EngineAlreadyRunningError,
)
from cryptobot_lab.data.database import Database, Position, Settings
from cryptobot_lab.core.indicators import Candle


def _position(strategy_id: str, symbol: str = "BTCUSDT") -> Position:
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


def _events(db, kind="Sistema"):
    with sqlite3.connect(str(db.path)) as connection:
        return [
            description
            for (description,) in connection.execute(
                "SELECT description FROM app_events WHERE kind = ? ORDER BY id",
                (kind,),
            ).fetchall()
        ]


def _has_index(db, name: str) -> bool:
    with sqlite3.connect(str(db.path)) as connection:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
            (name,),
        ).fetchone()
    return row is not None


class FakeMarketClient:
    """Cliente de mercado falso, sem rede (mesmo padrão dos outros testes)."""

    def __init__(self, base_price: float = 50000.0):
        self.base_price = base_price
        self.klines = []
        for i in range(160):
            close = base_price - i * 5
            self.klines.append(
                [
                    1_700_000_000_000 + i * 300_000,
                    close + 2,
                    close + 3,
                    close - 3,
                    close,
                    100.0,
                ]
            )

    def futures_symbol_ticker(self, symbol: str):
        return {"price": str(self.base_price)}

    def futures_klines(self, symbol: str, interval: str, limit: int):
        return self.klines[-limit:]


def _build_engine(database: Database) -> BackgroundEngine:
    market = FakeMarketClient()

    def fake_init(self):
        self.market_client = market

    with patch.object(BackgroundEngine, "_init_market_client", fake_init):
        return BackgroundEngine(database, Settings(), poll_interval_seconds=3600)


class UniqueOpenPositionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "lock.db")
        self.db.initialize()

    def test_second_open_position_for_same_strategy_fails(self):
        self.db.create_position(_position("trend_trail"))

        with self.assertRaises(ValueError) as caught:
            self.db.create_position(_position("trend_trail"))

        self.assertIn("Já existe uma posição aberta", str(caught.exception))
        self.assertIn("trend_trail", str(caught.exception))
        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        self.assertEqual(len(open_positions), 1)

    def test_open_positions_for_different_strategies_are_allowed(self):
        self.db.create_position(_position("trend_trail"))
        self.db.create_position(_position("strat_b"))

        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        self.assertEqual(len(open_positions), 2)

    def test_closed_position_does_not_block_new_open(self):
        position_id = self.db.create_position(_position("trend_trail"))
        stored = self.db.get_position(position_id)
        self.db.update_position(
            Position(**{**stored.__dict__, "status": "closed"})
        )

        self.db.create_position(_position("trend_trail"))

        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        self.assertEqual(len(open_positions), 1)

    def test_initialize_creates_unique_index_on_clean_db(self):
        self.assertTrue(_has_index(self.db, "idx_positions_open_per_strategy_symbol"))

    def test_initialize_with_duplicate_does_not_break_and_logs(self):
        # Simula banco antigo com duplicata: tira o índice e insere duas
        # posições abertas para a mesma estratégia por SQL direto.
        with sqlite3.connect(str(self.db.path)) as connection:
            connection.execute("DROP INDEX idx_positions_open_per_strategy_symbol")
            for _ in range(2):
                connection.execute(
                    "INSERT INTO positions (symbol, side, quantity, entry_price,"
                    " avg_entry_price, current_price, stop_price, strategy_id,"
                    " status, opened_at) VALUES "
                    "('BTCUSDT', 'long', 0.01, 50000, 50000, 50000, 49000,"
                    " 'trend_trail', 'open', '')"
                )
            connection.commit()

        # A inicialização NÃO quebra e registra o problema.
        self.db.initialize()
        self.assertFalse(_has_index(self.db, "idx_positions_open_per_strategy_symbol"))
        self.assertTrue(
            any("mais de uma posição aberta" in text for text in _events(self.db))
        )

        # Resolvida a duplicata, a próxima inicialização cria o índice.
        first = self.db.get_open_position("trend_trail")
        stored = self.db.get_position(first.id)
        self.db.update_position(
            Position(**{**stored.__dict__, "status": "closed"})
        )
        self.db.initialize()
        self.assertTrue(_has_index(self.db, "idx_positions_open_per_strategy_symbol"))


class EngineLockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "lock.db")
        self.db.initialize()
        self.engines: list[BackgroundEngine] = []

    def tearDown(self):
        for engine in self.engines:
            engine.stop()

    def test_second_engine_on_same_db_is_refused(self):
        first = _build_engine(self.db)
        self.engines.append(first)
        lock_path = Path(self.temp_dir.name) / "engine.lock"
        self.assertTrue(lock_path.exists())

        with self.assertRaises(EngineAlreadyRunningError) as caught:
            _build_engine(self.db)

        self.assertIn("Outro motor", str(caught.exception))
        self.assertIn("duplicadas", str(caught.exception))

    def test_engine_can_start_after_first_stops(self):
        first = _build_engine(self.db)
        first.stop()

        second = _build_engine(self.db)
        self.engines.append(second)

        self.assertIsNotNone(second)

    def test_engines_on_different_dbs_do_not_block_each_other(self):
        other_dir = tempfile.TemporaryDirectory()
        self.addCleanup(other_dir.cleanup)
        other_db = Database(Path(other_dir.name) / "other.db")
        other_db.initialize()

        first = _build_engine(self.db)
        second = _build_engine(other_db)
        self.engines.extend([first, second])

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)


if __name__ == "__main__":
    unittest.main()
