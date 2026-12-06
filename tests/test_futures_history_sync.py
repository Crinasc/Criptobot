"""Testes do histórico Futures (NF20) e dos snapshots Futures no auto_sync.

Tudo com fakes, sem rede: o cliente Futures real nunca é construído aqui.
O Spot foi removido: não há mais sync Spot nem snapshots Spot.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab.exchange import auto_sync
from cryptobot_lab.data.database import Database, Settings
from cryptobot_lab.exchange.futures_client import BinanceFuturesClient
from cryptobot_lab.exchange.history_sync import (
    _candidate_symbols,
    _to_futures_trade,
    sync_binance_history,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class FakeFuturesRaw:
    """Bruto da python-binance para testar get_trade_history sem rede."""

    def __init__(self, fills: list[dict]):
        self.fills = fills
        self.calls: list[dict] = []
        self.timestamp_offset = 0

    def futures_time(self):
        return {"serverTime": 1_700_000_000_000}

    def futures_account_trades(self, **kwargs):
        self.calls.append(kwargs)
        return list(self.fills)


def _futures_settings() -> Settings:
    return Settings(
        binance_api_key="k" * 25,
        binance_api_secret="s" * 25,
        binance_connected=True,
        binance_environment="demo",
    )


def _raw_fill(**overrides) -> dict:
    fill = {
        "symbol": "BTCUSDT",
        "id": 1,
        "orderId": 101,
        "side": "BUY",
        "price": "50000",
        "qty": "0.01",
        "quoteQty": "500",
        "commission": "0.5",
        "commissionAsset": "USDT",
        "time": 1_700_000_000_000,
        "positionSide": "LONG",
        "maker": False,
    }
    fill.update(overrides)
    return fill


class FakeFuturesSyncClient:
    """Cliente Futures normalizado (get_trade_history) para o history_sync."""

    def __init__(self, settings: Settings, orders: list[dict] | None = None):
        self.settings = settings
        self.orders = orders if orders is not None else [
            {
                "order_id": "111",
                "symbol": "BTCUSDT",
                "side": "buy",
                "quantity": 0.01,
                "price": 50000.0,
                "quote_qty": 500.0,
                "fee_quote": 0.5,
                "time": 1_700_000_000_000,
                "is_maker": False,
                "position_side": "LONG",
                "commission": 0.5,
                "commission_asset": "USDT",
            },
            {
                "order_id": "112",
                "symbol": "BTCUSDT",
                "side": "sell",
                "quantity": 0.01,
                "price": 51000.0,
                "quote_qty": 510.0,
                "fee_quote": 0.51,
                "time": 1_700_000_300_000,
                "is_maker": True,
                "position_side": "SHORT",
                "commission": 0.51,
                "commission_asset": "USDT",
            },
            {
                "order_id": "113",
                "symbol": "BTCUSDT",
                "side": "buy",
                "quantity": 0.01,
                "price": 50500.0,
                "quote_qty": 505.0,
                "fee_quote": 0.5,
                "time": 1_700_000_600_000,
                "is_maker": False,
                "position_side": "SHORT",
                "commission": 0.5,
                "commission_asset": "USDT",
            },
        ]

    def is_configured(self) -> bool:
        return True

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict:
        if symbol.upper() != "BTCUSDT":
            return {"success": True, "data": []}
        return {"success": True, "data": list(self.orders)}


class FailingFuturesSyncClient:
    """Cliente Futures que falha: o sync não importa nada dele."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def is_configured(self) -> bool:
        return True

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict:
        return {"success": False, "message": "Futures indisponível"}


def _settings_with_both_accounts() -> Settings:
    return Settings(
        binance_api_key="k" * 25,
        binance_api_secret="s" * 25,
        binance_connected=True,
        binance_environment="demo",
        futures_api_key="fk" * 15,
        futures_api_secret="fs" * 15,
        futures_connected=True,
        futures_last_checked_at="03/12/2026 10:00:00",
    )


# ---------------------------------------------------------------------------
# get_trade_history do cliente Futures
# ---------------------------------------------------------------------------
class FuturesTradeHistoryClientTests(unittest.TestCase):
    def _client(self, fills):
        raw = FakeFuturesRaw(fills)
        client = BinanceFuturesClient(
            _futures_settings(),
            client_factory=lambda *args, **kwargs: raw,
        )
        return client, raw

    def test_maps_long_short_and_closing_fills(self):
        fills = [
            _raw_fill(orderId=101, side="BUY", positionSide="LONG"),
            _raw_fill(
                id=2, orderId=102, side="SELL", price="51000", qty="0.02",
                quoteQty="1020", commission="1.02", time=1_700_000_300_000,
                positionSide="SHORT", maker=True,
            ),
            _raw_fill(
                id=3, orderId=103, side="BUY", price="50500", qty="0.01",
                quoteQty="505", commission="0.5", time=1_700_000_600_000,
                positionSide="SHORT",
            ),
        ]
        client, raw = self._client(fills)
        result = client.get_trade_history("BTCUSDT")

        self.assertTrue(result["success"])
        self.assertEqual(raw.calls[0]["symbol"], "BTCUSDT")
        by_order = {item["order_id"]: item for item in result["data"]}
        self.assertEqual(by_order["101"]["side"], "buy")
        self.assertEqual(by_order["101"]["position_side"], "LONG")
        self.assertEqual(by_order["101"]["quantity"], 0.01)
        self.assertEqual(by_order["101"]["price"], 50000.0)
        self.assertEqual(by_order["101"]["fee_quote"], 0.5)
        self.assertEqual(by_order["101"]["quote_qty"], 500.0)
        self.assertFalse(by_order["101"]["is_maker"])
        self.assertEqual(by_order["102"]["side"], "sell")
        self.assertEqual(by_order["102"]["position_side"], "SHORT")
        self.assertTrue(by_order["102"]["is_maker"])
        self.assertEqual(by_order["103"]["position_side"], "SHORT")

    def test_aggregates_fills_of_the_same_order(self):
        fills = [
            _raw_fill(orderId=101, qty="0.01", quoteQty="500", commission="0.5"),
            _raw_fill(
                id=2, orderId=101, qty="0.02", quoteQty="1000",
                commission="1.0", time=1_700_000_100_000,
            ),
        ]
        client, _ = self._client(fills)
        result = client.get_trade_history("BTCUSDT")

        self.assertEqual(len(result["data"]), 1)
        order = result["data"][0]
        self.assertEqual(order["quantity"], 0.03)
        self.assertEqual(order["quote_qty"], 1500.0)
        self.assertEqual(order["fee_quote"], 1.5)
        self.assertEqual(order["price"], 50000.0)
        self.assertEqual(order["time"], 1_700_000_100_000)

    def test_non_usdt_commission_is_not_converted(self):
        fills = [
            _raw_fill(
                orderId=104, commission="0.001", commissionAsset="BNB",
            ),
            _raw_fill(
                id=2, orderId=105, commission="0.0001",
                commissionAsset="BTC",
            ),
        ]
        client, _ = self._client(fills)
        result = client.get_trade_history("BTCUSDT")

        by_order = {item["order_id"]: item for item in result["data"]}
        # BNB não é USDT nem base: taxa fica zerada e o bruto é registrado.
        self.assertEqual(by_order["104"]["fee_quote"], 0.0)
        self.assertEqual(by_order["104"]["commission"], 0.001)
        self.assertEqual(by_order["104"]["commission_asset"], "BNB")
        # BTC é o ativo base: convertido pelo preço do fill.
        self.assertEqual(by_order["105"]["fee_quote"], 5.0)
        self.assertEqual(by_order["105"]["commission"], 0.0001)

    def test_unconfigured_account_returns_failure(self):
        client = BinanceFuturesClient(Settings())
        result = client.get_trade_history("BTCUSDT")
        self.assertFalse(result["success"])

    def test_api_error_returns_error_result(self):
        class ExplodingRaw(FakeFuturesRaw):
            def futures_account_trades(self, **kwargs):
                raise RuntimeError("rede caiu")

        raw = ExplodingRaw([])
        client = BinanceFuturesClient(
            _futures_settings(),
            client_factory=lambda *args, **kwargs: raw,
        )
        result = client.get_trade_history("BTCUSDT")
        self.assertFalse(result["success"])


# ---------------------------------------------------------------------------
# Conversão para Trade e sync_binance_history
# ---------------------------------------------------------------------------
class ToFuturesTradeTests(unittest.TestCase):
    def _order(self, **overrides):
        order = {
            "order_id": "201",
            "symbol": "btcusdt",
            "side": "buy",
            "quantity": 0.01,
            "price": 50000.0,
            "quote_qty": 500.0,
            "fee_quote": 0.5,
            "time": 1_700_000_000_000,
            "is_maker": False,
            "position_side": "LONG",
            "commission": 0.5,
            "commission_asset": "USDT",
        }
        order.update(overrides)
        return order

    def test_to_futures_trade_converts_order_fields(self):
        # Portado de test_history_sync.py: conversão campo a campo
        # (símbolo em maiúsculas, is_entry, id, taxa e data).
        order = {
            "order_id": "999",
            "symbol": "ethusdt",
            "side": "sell",
            "quantity": 1.5,
            "price": 2000.0,
            "quote_qty": 3000.0,
            "fee_quote": 3.0,
            "time": 1_700_000_000_000,
            "is_maker": True,
            "position_side": "LONG",
            "commission": 3.0,
            "commission_asset": "USDT",
        }
        trade = _to_futures_trade(order, "demo")

        self.assertEqual(trade.symbol, "ETHUSDT")
        self.assertEqual(trade.side, "sell")
        self.assertFalse(trade.is_entry)
        self.assertEqual(trade.exchange_order_id, "futures:demo:999")
        self.assertEqual(trade.strategy_id, "binance")
        self.assertEqual(trade.total_cost, 3.0)
        self.assertTrue(trade.executed_at.startswith("2023-11-14"))

    def test_is_entry_for_long_short_and_close(self):
        long_entry = _to_futures_trade(self._order(), "demo")
        short_entry = _to_futures_trade(
            self._order(side="sell", position_side="SHORT"), "demo"
        )
        close_short = _to_futures_trade(
            self._order(side="buy", position_side="SHORT"), "demo"
        )
        close_long = _to_futures_trade(
            self._order(side="sell", position_side="LONG"), "demo"
        )
        self.assertTrue(long_entry.is_entry)
        self.assertTrue(short_entry.is_entry)
        self.assertFalse(close_short.is_entry)
        self.assertFalse(close_long.is_entry)

    def test_position_side_both_falls_back_to_buy_is_entry(self):
        # One-way: "BOTH" não diz se abriu ou fechou — cai para buy=entrada.
        buy = _to_futures_trade(self._order(position_side="BOTH"), "demo")
        sell = _to_futures_trade(
            self._order(side="sell", position_side="BOTH"), "demo"
        )
        missing = _to_futures_trade(self._order(position_side=""), "demo")
        self.assertTrue(buy.is_entry)
        self.assertFalse(sell.is_entry)
        self.assertTrue(missing.is_entry)

    def test_prefix_product_and_non_usdt_commission(self):
        trade = _to_futures_trade(
            self._order(commission=0.001, commission_asset="BNB"),
            "testnet",
        )
        self.assertEqual(trade.exchange_order_id, "futures:testnet:201")
        self.assertEqual(trade.strategy_id, "binance")
        self.assertEqual(trade.cost_breakdown["product"], "usdm_futures")
        self.assertEqual(trade.cost_breakdown["mode"], "testnet")
        self.assertEqual(trade.cost_breakdown["position_side"], "LONG")
        self.assertEqual(trade.cost_breakdown["commission"], 0.001)
        self.assertEqual(trade.cost_breakdown["commission_asset"], "BNB")


class FuturesHistorySyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.db.save_settings(_settings_with_both_accounts())

    def _sync(self, futures_factory=FakeFuturesSyncClient):
        return sync_binance_history(
            self.db,
            futures_client_factory=futures_factory,
        )

    def test_sync_without_connected_accounts_reports_failure(self):
        # Portado de test_history_sync.py: sem nenhuma conta configurada,
        # o sync falha sem importar nada.
        self.db.save_settings(Settings())
        result = sync_binance_history(self.db)
        self.assertFalse(result["success"])
        self.assertEqual(result["imported"], 0)
        self.assertEqual(self.db.get_all_trades(), [])

    def test_sync_imports_orders_from_both_accounts(self):
        # Portado de test_history_sync.py: 3 ordens x 2 contas conectadas.
        result = self._sync()
        self.assertTrue(result["success"])
        self.assertEqual(result["imported"], 6)
        self.assertEqual(len(result["accounts"]), 2)
        self.assertEqual(len(self.db.get_all_trades(limit=50)), 6)

    def test_candidate_symbols_include_strategy_and_common(self):
        # Portado de test_history_sync.py: sem cobertura equivalente aqui.
        symbols = _candidate_symbols(self.db)
        self.assertIn("BTCUSDT", symbols)
        self.assertIn("ETHUSDT", symbols)
        self.assertEqual(len(symbols), len(set(symbols)))

    def test_imports_futures_fills_without_duplicating(self):
        first = self._sync()
        second = self._sync()

        # 3 ordens x 2 contas = 6.
        self.assertEqual(first["imported"], 6)
        self.assertEqual(first["futures_imported"], 6)
        self.assertEqual(first["futures_scanned"], 6)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["futures_imported"], 0)
        self.assertEqual(len(self.db.get_all_trades(limit=50)), 6)

    def test_futures_prefix_is_namespaced_per_environment(self):
        self._sync()
        ids = {t.exchange_order_id for t in self.db.get_all_trades(limit=50)}
        # Conjunto exato: 3 ordens x 2 contas (era o teste de metadados do
        # arquivo antigo, com 2 ordens — portado para as 3 ordens do fake).
        self.assertEqual(
            ids,
            {
                "futures:demo:111",
                "futures:demo:112",
                "futures:demo:113",
                "futures:testnet:111",
                "futures:testnet:112",
                "futures:testnet:113",
            },
        )
        # Sem Spot: nenhum id antigo "demo:111" é criado.
        self.assertNotIn("demo:111", ids)
        self.assertNotIn("testnet:111", ids)

    def test_is_entry_uses_position_side(self):
        self._sync()
        futures = {
            t.exchange_order_id: t
            for t in self.db.get_all_trades(limit=50)
            if t.exchange_order_id.startswith("futures:demo:")
        }
        self.assertTrue(futures["futures:demo:111"].is_entry)   # BUY LONG
        self.assertTrue(futures["futures:demo:112"].is_entry)   # SELL SHORT
        self.assertFalse(futures["futures:demo:113"].is_entry)  # BUY fecha short
        self.assertTrue(
            all(t.strategy_id == "binance" for t in futures.values())
        )
        self.assertTrue(all(t.position_id == 0 for t in futures.values()))

    def test_imports_manual_futures_fill_without_local_position(self):
        # Fill manual: sem posição aberta local — a ordem só existe na Binance.
        self.assertEqual(self.db.get_all_trades(), [])
        result = self._sync()
        self.assertTrue(result["success"])
        manual = [
            t for t in self.db.get_all_trades(limit=50)
            if t.exchange_order_id == "futures:demo:111"
        ]
        self.assertEqual(len(manual), 1)
        self.assertEqual(manual[0].symbol, "BTCUSDT")
        self.assertEqual(manual[0].side, "buy")

    def test_futures_failure_imports_nothing(self):
        result = self._sync(futures_factory=FailingFuturesSyncClient)
        self.assertTrue(result["success"])
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["futures_imported"], 0)

    def test_futures_skipped_without_factory_when_not_validated(self):
        self.db.save_settings(
            Settings(
                binance_api_key="k" * 25,
                binance_api_secret="s" * 25,
                binance_connected=True,
                binance_environment="demo",
                futures_connected=False,
            )
        )
        result = sync_binance_history(self.db)
        self.assertFalse(result["success"])
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["futures_imported"], 0)


# ---------------------------------------------------------------------------
# auto_sync: snapshots Futures
# ---------------------------------------------------------------------------
class FakeFuturesSnapshotClient:
    """Cliente Futures falso que devolve a visão da conta."""

    def __init__(self, settings, timeout: int = 8):
        self.settings = settings
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    def get_account_overview(self) -> dict:
        self.calls += 1
        return {
            "success": True,
            "data": {
                "balances": {
                    "USDT": {
                        "free": 900.0,
                        "locked": 100.0,
                        "total": 1000.0,
                        "price_usdt": 1.0,
                        "value_usdt": 1000.0,
                    }
                },
                "total_usdt": 1000.0,
                "available_usdt": 900.0,
                "cash_usdt": 900.0,
                "invested_usdt": 100.0,
                "unrealized_profit_usdt": 0.0,
                "positions": [],
                "open_positions": 1,
            },
        }


class FailingFuturesSnapshotClient:
    def __init__(self, settings, timeout: int = 8):
        self.settings = settings

    def is_configured(self) -> bool:
        return True

    def get_account_overview(self) -> dict:
        return {"success": False, "message": "Futures indisponível"}


def _validated_futures_settings() -> Settings:
    return Settings(
        binance_api_key="k" * 25,
        binance_api_secret="s" * 25,
        binance_connected=True,
        binance_last_checked_at="03/12/2026 10:00:00",
        binance_environment="demo",
        futures_api_key="fk" * 15,
        futures_api_secret="fs" * 15,
        futures_connected=True,
        futures_last_checked_at="03/12/2026 10:00:00",
    )


class FuturesAutoSyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.state: dict = {}

    def test_refresh_futures_snapshots_stores_account_overview(self):
        settings = _validated_futures_settings()
        # Chave legada de snapshot Spot no estado: o refresh não deve lê-la.
        self.state["binance_account_snapshots"] = {
            "demo": {"environment": "demo", "total_usdt": 1500.0}
        }
        with patch.object(
            auto_sync, "BinanceFuturesClient", FakeFuturesSnapshotClient
        ):
            snapshots = auto_sync.refresh_futures_snapshots(
                settings, self.state, environments=["demo"], force=True
            )
        self.assertEqual(snapshots["demo"]["total_usdt"], 1000.0)
        self.assertEqual(snapshots["demo"]["available_usdt"], 900.0)
        self.assertEqual(snapshots["demo"]["invested_usdt"], 100.0)
        self.assertEqual(snapshots["demo"]["open_positions"], 1)
        self.assertEqual(snapshots["demo"]["environment"], "demo")

    def test_refresh_futures_snapshots_respects_ttl(self):
        settings = _validated_futures_settings()
        built: list = []

        def factory(settings, timeout=8):
            client = FakeFuturesSnapshotClient(settings, timeout)
            built.append(client)
            return client

        with patch.object(auto_sync, "BinanceFuturesClient", factory):
            auto_sync.refresh_futures_snapshots(
                settings, self.state, environments=["demo"], force=True
            )
            auto_sync.refresh_futures_snapshots(
                settings, self.state, environments=["demo"]
            )
        self.assertEqual(len(built), 1)
        self.assertEqual(built[0].calls, 1)

    def test_refresh_futures_snapshots_skipped_when_not_validated(self):
        settings = Settings(binance_api_key="k" * 25, binance_api_secret="s" * 25)
        with patch.object(
            auto_sync, "BinanceFuturesClient", FakeFuturesSnapshotClient
        ):
            snapshots = auto_sync.refresh_futures_snapshots(
                settings, self.state, environments=["demo"], force=True
            )
        self.assertEqual(snapshots, {})

    def test_ensure_auto_sync_includes_futures_in_summary(self):
        settings = _validated_futures_settings()
        with patch.object(
            auto_sync,
            "sync_binance_history",
            return_value={
                "success": True,
                "imported": 3,
                "futures_imported": 2,
                "message": "3 importadas",
            },
        ), patch.object(
            auto_sync, "BinanceFuturesClient", FakeFuturesSnapshotClient
        ):
            result = auto_sync.ensure_auto_sync(self.db, settings, self.state)
        self.assertEqual(result["history"]["futures_imported"], 2)
        self.assertIn("demo", result["futures_snapshots"])
        self.assertEqual(result["futures_snapshots"]["demo"]["total_usdt"], 1000.0)
        self.assertNotIn("snapshots", result)

    def test_futures_snapshot_failure_returns_empty_snapshots_but_keeps_history(self):
        settings = _validated_futures_settings()
        with patch.object(
            auto_sync,
            "sync_binance_history",
            return_value={"success": True, "imported": 1, "message": "1 importada"},
        ), patch.object(
            auto_sync, "BinanceFuturesClient", FailingFuturesSnapshotClient
        ):
            result = auto_sync.ensure_auto_sync(self.db, settings, self.state)
        self.assertEqual(result["history"]["imported"], 1)
        self.assertEqual(result["futures_snapshots"], {})

    def test_futures_snapshots_persist_in_cache(self):
        auto_sync.save_sync_cache(
            self.db,
            {
                auto_sync.FUTURES_SNAPSHOTS_KEY: {
                    "demo": {"environment": "demo", "total_usdt": 1000.0}
                },
            },
        )
        cache = auto_sync.load_sync_cache(self.db)
        self.assertEqual(
            cache[auto_sync.FUTURES_SNAPSHOTS_KEY]["demo"]["total_usdt"], 1000.0
        )
        # A chave legada de snapshot Spot não é mais persistida.
        self.assertNotIn("binance_account_snapshots", cache)


if __name__ == "__main__":
    unittest.main()
