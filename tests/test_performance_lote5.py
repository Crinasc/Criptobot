"""Testes do Lote 5 (desempenho): cache do dashboard, leituras filtradas,
escrita só quando muda, klines perto do fechamento e cache de custos.

Nenhum teste muda comportamento de trade: só garante que os mesmos
resultados passam a custar menos leituras/escritas/chamadas de rede.
"""

import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.core.background_engine import BackgroundEngine
from cryptobot_lab.core.daily_loss import daily_loss_status
from cryptobot_lab.data.database import Database, Position, Settings
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.data.transaction_view import (
    DashboardCache,
    load_transaction_rows,
    realized_pnl_series,
    realized_pnl_today,
)


def _open_position(db: Database, strategy_id: str) -> Position:
    position = Position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.04,
        entry_price=50000.0,
        avg_entry_price=50000.0,
        current_price=50000.0,
        stop_price=49000.0,
        strategy_id=strategy_id,
        status="open",
    )
    position_id = db.create_position(position)
    return replace(position, id=position_id)


def _close_position(db: Database, position: Position) -> Position:
    closed = replace(position, status="closed", closed_at="2026-12-05T10:00:00+00:00")
    db.update_position(closed)
    return closed


class FilteredReadsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()

    def test_get_open_positions_returns_only_open(self):
        open_pos = _open_position(self.db, "trend_trail")
        closed = _close_position(
            self.db, _open_position(self.db, "binance")
        )
        self.assertEqual([p.id for p in self.db.get_open_positions()], [open_pos.id])
        self.assertEqual(
            [p.id for p in self.db.get_open_positions("trend_trail")],
            [open_pos.id],
        )
        self.assertEqual(self.db.get_open_positions("binance"), [])
        self.assertEqual(len(self.db.get_all_positions()), 2)
        self.assertEqual(closed.status, "closed")

    def test_count_trades_without_reading_rows(self):
        self.assertEqual(self.db.count_trades(), 0)
        engine = ExecutionEngine(self.db)
        engine.execute_buy("trend_trail", "BTCUSDT", 50000.0, 0.04, stop_price=49000.0)
        engine.execute_sell("trend_trail", "BTCUSDT", 51000.0, close_position=True)
        self.assertEqual(self.db.count_trades(), 2)

    def test_status_index_exists(self):
        with self.db.connection() as connection:
            row = connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'index' AND name = 'idx_positions_status'"
            ).fetchone()
        self.assertIsNotNone(row)


class DashboardCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        engine = ExecutionEngine(self.db)
        engine.execute_buy("trend_trail", "BTCUSDT", 50000.0, 0.04, stop_price=49000.0)
        engine.execute_sell("trend_trail", "BTCUSDT", 51000.0, close_position=True)
        engine.execute_buy("trend_trail", "BTCUSDT", 51000.0, 0.04, stop_price=50000.0)

    def test_cache_returns_same_results_as_fresh_reads(self):
        cache = DashboardCache(self.db)
        self.assertEqual(realized_pnl_today(self.db, cache=cache), realized_pnl_today(self.db))
        self.assertEqual(realized_pnl_series(self.db, cache=cache), realized_pnl_series(self.db))
        self.assertEqual(
            load_transaction_rows(self.db, limit=6, cache=cache),
            load_transaction_rows(self.db, limit=6),
        )

    def test_cache_reads_trades_and_positions_once_per_refresh(self):
        calls = {"trades": 0, "positions": 0}
        orig_trades = Database.get_all_trades
        orig_positions = Database.get_all_positions

        def counted_trades(self, *args, **kwargs):
            calls["trades"] += 1
            return orig_trades(self, *args, **kwargs)

        def counted_positions(self, *args, **kwargs):
            calls["positions"] += 1
            return orig_positions(self, *args, **kwargs)

        cache = DashboardCache(self.db)
        with (
            patch.object(Database, "get_all_trades", counted_trades),
            patch.object(Database, "get_all_positions", counted_positions),
        ):
            realized_pnl_today(self.db, cache=cache)
            realized_pnl_series(self.db, cache=cache)
            load_transaction_rows(self.db, limit=6, cache=cache)
            daily_loss_status(
                self.db,
                self.db.load_settings(),
                wallet=self.db.load_wallet(),
                trades=cache.trades(10000),
                positions=cache.positions(),
                entry_fee_totals=cache.entry_fee_totals(),
            )
        # Antes: 3x get_all_trades(limit=10000) + 2x limit=500 + 1x limit=6
        # e 4x get_all_positions. Depois: 1x cada.
        self.assertEqual(calls["trades"], 1)
        self.assertEqual(calls["positions"], 1)

    def test_daily_loss_status_with_preloaded_data_matches(self):
        settings = self.db.load_settings()
        cache = DashboardCache(self.db)
        expected = daily_loss_status(self.db, settings)
        got = daily_loss_status(
            self.db,
            settings,
            wallet=self.db.load_wallet(),
            trades=cache.trades(10000),
            positions=cache.positions(),
            entry_fee_totals=cache.entry_fee_totals(),
        )
        self.assertEqual(got, expected)


class UpdatePositionPriceSkipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.04, stop_price=49000.0
        )

    def _count_updates(self, func):
        counts = {"positions": 0, "wallet": 0}
        real_connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)

            def trace(statement: str):
                upper = statement.strip().upper()
                if upper.startswith("UPDATE POSITIONS"):
                    counts["positions"] += 1
                elif upper.startswith("UPDATE SIMULATED_WALLET"):
                    counts["wallet"] += 1

            connection.set_trace_callback(trace)
            return connection

        with patch("sqlite3.connect", traced_connect):
            func()
        return counts

    def test_same_price_writes_nothing(self):
        counts = self._count_updates(
            lambda: self.engine.update_position_price("trend_trail", 50000.0)
        )
        self.assertEqual(counts, {"positions": 0, "wallet": 0})
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.current_price, 50000.0)

    def test_changed_price_writes_position_and_wallet(self):
        counts = self._count_updates(
            lambda: self.engine.update_position_price("trend_trail", 50100.0)
        )
        self.assertEqual(counts, {"positions": 1, "wallet": 1})
        position = self.db.get_open_position("trend_trail")
        self.assertEqual(position.current_price, 50100.0)
        self.assertAlmostEqual(self.db.load_wallet().unrealized_pnl, 4.0)


class FakeMarketClient:
    """Cliente de mercado falso, sem rede; candles avançam com o relógio."""

    def __init__(self):
        self.klines_calls = 0

    def futures_symbol_ticker(self, symbol: str):
        return {"price": "50000.0"}

    def futures_klines(self, symbol: str, interval: str, limit: int):
        self.klines_calls += 1
        tf_ms = 900_000 if interval == "15m" else 300_000
        now_ms = int(time.time() * 1000)
        end_open = (now_ms // tf_ms) * tf_ms
        klines = []
        for i in range(160):
            open_ms = end_open - (159 - i) * tf_ms
            close = 50000.0 - i * 5
            klines.append([open_ms, close + 2, close + 3, close - 3, close, 100.0])
        return klines[-limit:]


def _build_engine(database: Database, market: FakeMarketClient) -> BackgroundEngine:
    def fake_init(self):
        self.market_client = market

    with patch.object(BackgroundEngine, "_init_market_client", fake_init):
        return BackgroundEngine(database, Settings(), poll_interval_seconds=3600)


class KlineSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.market = FakeMarketClient()
        self.engine = _build_engine(self.db, self.market)

    def tearDown(self):
        self.engine.stop()

    def test_no_fetch_mid_candle_after_processing(self):
        # Candle das 10:00-10:05 processado; 10:02 não precisa buscar.
        boundary = 1_800_000_000_000  # múltiplo de 300.000
        self.engine._last_candle_time_by_stream[("BTCUSDT", "5m")] = boundary - 300_000
        self.engine._last_kline_fetch_ms[("BTCUSDT", "5m")] = boundary + 10_000
        self.assertFalse(
            self.engine._should_fetch_candle_stream("BTCUSDT", "5m", boundary + 120_000)
        )

    def test_fetch_right_after_close_when_candle_unprocessed(self):
        boundary = 1_800_000_000_000
        self.engine._last_candle_time_by_stream[("BTCUSDT", "5m")] = boundary - 600_000
        self.engine._last_kline_fetch_ms[("BTCUSDT", "5m")] = boundary - 300_000 + 10_000
        self.assertTrue(
            self.engine._should_fetch_candle_stream("BTCUSDT", "5m", boundary + 10_000)
        )

    def test_safety_net_fetches_after_a_full_timeframe_without_fetch(self):
        boundary = 1_800_000_000_000
        self.engine._last_candle_time_by_stream[("BTCUSDT", "5m")] = boundary - 300_000
        self.engine._last_kline_fetch_ms[("BTCUSDT", "5m")] = boundary - 600_000
        self.assertTrue(
            self.engine._should_fetch_candle_stream("BTCUSDT", "5m", boundary + 120_000)
        )

    def test_30_minutes_of_cycles_fetch_only_near_closes(self):
        # Agendamento por stream: roda com uma só moeda para o limite
        # continuar medindo o agendamento (e não a quantidade de moedas
        # — com 5 moedas seriam ~5x mais buscas, uma por fechamento de
        # cada moeda, o que é o comportamento esperado do Lote 10).
        self.db.save_settings(
            replace(
                self.db.load_settings(),
                bot_enabled=True,
                symbols=("BTCUSDT",),
            )
        )
        self.db.toggle_strategy("trend_trail", True)
        self.engine.reload_strategies()
        self.assertIn("trend_trail@BTCUSDT", self.engine.strategies)
        calls_before = self.market.klines_calls

        base = (int(time.time() * 1000) // 300_000) * 300_000 + 5_000
        state = {"now_ms": base}

        def fake_time():
            return state["now_ms"] / 1000.0

        with patch("cryptobot_lab.core.background_engine.time.time", fake_time):
            for _ in range(180):  # 30 min em ciclos de 10 s
                self.engine._check_and_process_candle()
                state["now_ms"] += 10_000

        # Antes: 2 streams x 180 ciclos = 360 buscas. Depois: ~1 por
        # fechamento (6 de 5m + 2 de 15m). Margem folgada no limite.
        self.assertLessEqual(self.market.klines_calls - calls_before, 30)
        self.assertGreater(self.engine.last_candle_time, 0)


class FakeCostClient:
    """Cliente Futures falso para o cache de custos, com falhas injetáveis."""

    def __init__(self):
        self.commission_calls = 0
        self.book_calls = 0
        self.depth_calls = 0
        self.fail_commission = False
        self.fail_book = False

    def get_account_commission(self, symbol: str):
        self.commission_calls += 1
        if self.fail_commission:
            return {"success": False, "message": "falha simulada"}
        return {
            "success": True,
            "data": {
                "maker_commission": 0.001,
                "taker_commission": 0.001,
                "buyer_commission": 0.001,
                "seller_commission": 0.001,
                "discount_enabled_account": False,
                "discount_enabled_symbol": False,
                "discount_asset": "",
                "discount_rate": 0.0,
            },
        }

    def get_book_ticker(self, symbol: str):
        self.book_calls += 1
        if self.fail_book:
            return {"success": False, "message": "falha simulada"}
        return {
            "success": True,
            "data": {
                "bid_price": 49999.0,
                "bid_qty": 1.0,
                "ask_price": 50001.0,
                "ask_qty": 1.0,
                "spread": 2.0,
                "spread_pct": 0.004,
                "mid_price": 50000.0,
            },
        }

    def get_depth(self, symbol: str):
        self.depth_calls += 1
        return {
            "success": True,
            "data": {
                "bids": [(49999.0, 1.0)],
                "asks": [(50001.0, 1.0)],
                "estimate_avg_price": lambda levels, quantity: levels[0][0],
            },
        }


class CostCalculatorCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.market = FakeMarketClient()
        self.engine = _build_engine(self.db, self.market)
        self.cost_client = FakeCostClient()

    def tearDown(self):
        self.engine.stop()

    def _validate_demo_account(self):
        settings = replace(
            self.db.load_settings(),
            binance_api_key="k" * 30,
            binance_api_secret="s" * 30,
            binance_connected=True,
            binance_last_checked_at="2026-12-05 12:00:00",
        )
        self.db.save_settings(settings)

    def test_commission_cached_book_fetched_fresh(self):
        self._validate_demo_account()
        with patch(
            "cryptobot_lab.exchange.futures_client.BinanceFuturesClient",
            return_value=self.cost_client,
        ):
            first = self.engine._cost_calculator_for_symbol("BTCUSDT")
            second = self.engine._cost_calculator_for_symbol("BTCUSDT")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual(self.cost_client.commission_calls, 1)
        self.assertEqual(self.cost_client.book_calls, 2)
        self.assertEqual(second.commission.taker_commission, 0.001)

    def test_book_failure_falls_back_to_last_calculator(self):
        self._validate_demo_account()
        with patch(
            "cryptobot_lab.exchange.futures_client.BinanceFuturesClient",
            return_value=self.cost_client,
        ):
            first = self.engine._cost_calculator_for_symbol("BTCUSDT")
            self.cost_client.fail_book = True
            fallback = self.engine._cost_calculator_for_symbol("BTCUSDT")
        self.assertIsNotNone(first)
        self.assertIs(fallback, first)

    def test_first_call_without_commission_returns_none(self):
        self._validate_demo_account()
        self.cost_client.fail_commission = True
        with patch(
            "cryptobot_lab.exchange.futures_client.BinanceFuturesClient",
            return_value=self.cost_client,
        ):
            self.assertIsNone(self.engine._cost_calculator_for_symbol("BTCUSDT"))


if __name__ == "__main__":
    unittest.main()
