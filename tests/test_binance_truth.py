"""Testes da frente "Binance como fonte da verdade" (reconciliação).

Cobre: fechamento local com a margem correta (sem devolver taxas),
importação Futures/Spot de posição externa, adoção de stop da Binance,
alerta de saldo sem sobrescrever a carteira, alerta de posição
desprotegida e a garantia de que ordem sem confirmação não cria
posição nem trade.

Todos os testes usam clientes falsos em memória; nenhuma ordem real é
enviada e nada toca a rede.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient

STEP = 0.00001


def _events(db):
    """Eventos de app_events (kind, description), em ordem de gravação."""
    with sqlite3.connect(str(db.path)) as connection:
        return connection.execute(
            "SELECT kind, description FROM app_events ORDER BY id"
        ).fetchall()


def _event_texts(db, kind="Reconciliação"):
    return [desc for event_kind, desc in _events(db) if event_kind == kind]


# ==================== cliente Spot falso ====================
class FakeSpotClient:
    """Conta Spot Demo em memória, com injeção de falhas de envio."""

    parse_order_fill = staticmethod(BinanceClient.parse_order_fill)

    def __init__(self, price: float = 50000.0, usdt: float = 5000.0):
        self.price = price
        self.usdt = usdt
        self.btc = 0.0
        self.buy_count = 0
        self.sell_count = 0
        self.client_order_ids = []
        self.executed = {}  # clientOrderId -> ordem (o que a Binance "tem")
        self.fail_next_place = False  # simula timeout: envio falha
        self.execute_next_place = True  # ... mas a ordem executou na Binance
        self.next_status = None  # força o status da próxima ordem
        self.raise_on_place = False  # envio levanta exceção (timeout)
        self.get_order_status = None  # status que get_order devolve
        self.open_orders = []
        self.trade_history = []  # fills p/ get_trade_history

    def is_configured(self) -> bool:
        return True

    def get_symbol_filters(self, symbol: str = "BTCUSDT") -> dict:
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "status": "TRADING",
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "step_size": STEP,
                "min_qty": STEP,
                "min_notional": 5.0,
            },
        }

    def get_balances(self, assets=("USDT", "BTC")) -> dict:
        data = {
            "USDT": {"free": self.usdt, "locked": 0.0, "total": self.usdt},
            "BTC": {"free": self.btc, "locked": 0.0, "total": self.btc},
        }
        return {"success": True, "data": {asset: data[asset] for asset in assets}}

    def get_open_orders(self, symbol: str) -> dict:
        return {"success": True, "orders": list(self.open_orders)}

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict:
        return {"success": True, "data": list(self.trade_history)}

    def get_order(self, symbol, order_id=None, client_order_id=None) -> dict:
        order = self.executed.get(client_order_id)
        if order is None and order_id is not None:
            order = next(
                (
                    item
                    for item in self.executed.values()
                    if str(item.get("orderId")) == str(order_id)
                ),
                None,
            )
        if order is None and self.get_order_status is not None:
            return {
                "success": True,
                "order": {
                    "orderId": 9999,
                    "clientOrderId": client_order_id,
                    "status": self.get_order_status,
                    "executedQty": "0.00000000",
                    "cummulativeQuoteQty": "0.00000000",
                    "transactTime": 1_700_000_000_000,
                    "fills": [],
                },
            }
        if order is None:
            return {
                "success": False,
                "not_found": True,
                "message": "Ordem não encontrada na Binance.",
            }
        return {"success": True, "order": dict(order)}

    def _build_order(self, number, executed_qty, quote_qty, fee, status, coid):
        return {
            "orderId": number,
            "clientOrderId": coid or f"fake-{number}",
            "status": status,
            "executedQty": f"{executed_qty:.8f}",
            "cummulativeQuoteQty": f"{quote_qty:.8f}",
            "transactTime": 1_700_000_000_000 + number,
            "fills": [{"commission": f"{fee:.8f}", "commissionAsset": "BTC"}],
        }

    def place_market_buy(
        self, symbol: str, quote_amount: float, new_client_order_id=None
    ) -> dict:
        self.buy_count += 1
        self.client_order_ids.append(new_client_order_id)
        if self.raise_on_place:
            raise RuntimeError("timeout simulado")
        qty = quote_amount / self.price
        status = self.next_status or "FILLED"
        self.next_status = None
        fee = qty * 0.001
        order = self._build_order(
            1000 + self.buy_count,
            qty,
            qty * self.price,
            fee,
            status,
            new_client_order_id,
        )
        if self.fail_next_place:
            self.fail_next_place = False
            if self.execute_next_place:
                self.executed[new_client_order_id] = order
                self.btc += qty - fee
                self.usdt -= quote_amount
            return {"success": False, "message": "timeout simulado"}
        if status in ("FILLED", "PARTIALLY_FILLED"):
            self.btc += qty - fee
            self.usdt -= qty * self.price
        self.executed[new_client_order_id] = order
        return {"success": True, "order": order}

    def place_market_sell(
        self, symbol: str, quantity: float, new_client_order_id=None
    ) -> dict:
        self.sell_count += 1
        self.client_order_ids.append(new_client_order_id)
        if self.raise_on_place:
            raise RuntimeError("timeout simulado")
        status = self.next_status or "FILLED"
        self.next_status = None
        proceeds = quantity * self.price
        fee = proceeds * 0.001
        order = {
            "orderId": 2000 + self.sell_count,
            "clientOrderId": new_client_order_id or f"fake-sell-{self.sell_count}",
            "status": status,
            "executedQty": f"{quantity:.8f}",
            "cummulativeQuoteQty": f"{proceeds:.8f}",
            "transactTime": 1_700_000_100_000 + self.sell_count,
            "fills": [{"commission": f"{fee:.8f}", "commissionAsset": "USDT"}],
        }
        if self.fail_next_place:
            self.fail_next_place = False
            if self.execute_next_place:
                self.executed[new_client_order_id] = order
                self.btc -= quantity
                self.usdt += proceeds - fee
            return {"success": False, "message": "timeout simulado"}
        if status in ("FILLED", "PARTIALLY_FILLED"):
            self.btc -= quantity
            self.usdt += proceeds - fee
        self.executed[new_client_order_id] = order
        return {"success": True, "order": order}


# ==================== cliente Futures falso ====================
class FakeFuturesClient:
    """Conta USD-M Futures em memória, com injeção de falhas de envio."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0):
        self.price = price
        self.calls = []
        self.client_order_ids = []
        self.executed = {}  # clientOrderId -> ordem
        self._next_order = 1
        self._next_stop = 100
        self.fail_stop = False
        self.fail_next_place = False
        self.execute_next_place = True
        self.fail_reduce_only = False
        self.next_status = None
        self.raise_on_place = False  # envio levanta exceção (timeout)
        self.get_order_status = None  # status que get_order devolve
        self.binance_position_amt = 0.0
        self.binance_entry_price = 50000.0
        self.binance_mark_price = 50000.0
        self.binance_update_time = 1_700_000_000_000
        self.free_usdt = 10000.0
        self.open_stops = []  # [{"algoId": int, "triggerPrice": float}]

    def is_configured(self):
        return True

    def get_symbol_filters(self, symbol):
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "status": "TRADING",
                "step_size": 0.001,
                "min_qty": 0.001,
                "market_step_size": 0.001,
                "market_min_qty": 0.001,
                "tick_size": 0.1,
                "min_notional": 5.0,
            },
        }

    def ensure_account_configuration(self, symbol, leverage=1):
        self.calls.append(("configure", symbol, leverage))
        return {"success": True}

    def cancel_all_algo_orders(self, symbol):
        self.calls.append(("cancel_all", symbol))
        return {"success": True}

    def cancel_algo_order(self, symbol, algo_id):
        self.calls.append(("cancel_stop", symbol, str(algo_id)))
        self.open_stops = [
            item for item in self.open_stops if str(item.get("algoId")) != str(algo_id)
        ]
        return {"success": True}

    def get_free_balance(self, asset: str = "USDT") -> dict:
        return {
            "success": True,
            "data": {"free": self.free_usdt, "total": self.free_usdt},
        }

    def get_order(self, symbol, order_id=None, client_order_id=None) -> dict:
        order = self.executed.get(client_order_id)
        if order is None and order_id is not None:
            order = next(
                (
                    item
                    for item in self.executed.values()
                    if str(item.get("orderId")) == str(order_id)
                ),
                None,
            )
        if order is None and self.get_order_status is not None:
            return {
                "success": True,
                "order": {
                    "orderId": 9999,
                    "clientOrderId": client_order_id,
                    "status": self.get_order_status,
                    "executedQty": "0.00000000",
                    "avgPrice": "0.00000000",
                    "cumQuote": "0.00000000",
                    "updateTime": 1_700_000_000_000,
                    "fills": [],
                },
            }
        if order is None:
            return {
                "success": False,
                "not_found": True,
                "message": "Ordem não encontrada na Binance Futures.",
            }
        return {"success": True, "order": dict(order)}

    def get_position(self, symbol):
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "positionAmt": str(self.binance_position_amt),
                "entryPrice": str(self.binance_entry_price),
                "markPrice": str(self.binance_mark_price),
                "updateTime": self.binance_update_time,
            },
        }

    def get_open_algo_orders(self, symbol):
        return {"success": True, "orders": list(self.open_stops)}

    def place_market_order(
        self, symbol, side, quantity, reduce_only=False, new_client_order_id=None
    ):
        self.calls.append(("market", side, quantity, reduce_only))
        self.client_order_ids.append(new_client_order_id)
        if self.raise_on_place:
            raise RuntimeError("timeout simulado")
        order_id = self._next_order
        self._next_order += 1
        status = self.next_status or "FILLED"
        self.next_status = None
        executed_qty = quantity if status in ("FILLED", "PARTIALLY_FILLED") else 0.0
        order = {
            "orderId": order_id,
            "clientOrderId": new_client_order_id or f"fake-{order_id}",
            "executedQty": f"{executed_qty:.8f}",
            "avgPrice": f"{self.price:.8f}",
            "cumQuote": f"{quantity * self.price:.8f}",
            "fills": [{"commission": "0.5", "commissionAsset": "USDT"}],
            "updateTime": 1_700_000_000_000,
            "status": status,
        }
        if self.fail_next_place:
            self.fail_next_place = False
            if self.execute_next_place:
                self.executed[new_client_order_id] = order
            return {"success": False, "message": "timeout simulado"}
        if reduce_only and self.fail_reduce_only:
            return {"success": False, "message": "timeout simulado"}
        self.executed[new_client_order_id] = order
        return {"success": True, "order": order}

    def place_stop_market(self, symbol, side, stop_price, close_position=True):
        self.calls.append(("stop", side, stop_price, close_position))
        if self.fail_stop:
            return {"success": False, "message": "stop recusado"}
        stop_id = self._next_stop
        self._next_stop += 1
        self.open_stops.append({"algoId": stop_id, "triggerPrice": stop_price})
        return {"success": True, "order": {"algoId": stop_id}}


def _futures_settings():
    return Settings(
        execution_mode="demo",
        execution_product="usdm_futures",
        futures_api_key="fake-futures-api-key-123456",
        futures_api_secret="fake-futures-api-secret-123456",
        futures_connected=True,
        futures_can_trade=True,
    )


class BinanceTruthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "truth.db")
        self.db.initialize()

    # ---------- helpers ----------
    def _spot_engine(self):
        self.spot = FakeSpotClient()
        engine = ExecutionEngine(self.db, demo_client_factory=lambda s: self.spot)
        self.db.set_execution_mode("demo")
        return engine

    def _futures_engine(self):
        self.futures = FakeFuturesClient()
        engine = ExecutionEngine(
            self.db, futures_client_factory=lambda s: self.futures
        )
        self.db.save_settings(_futures_settings())
        return engine

    # ---------- 1. margem correta no fechamento pela reconciliação ----------
    def test_close_gone_releases_only_entry_fee_share_and_keeps_realized(self):
        engine = self._futures_engine()
        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.02, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        # Fechamento parcial: 0,01 sai com taxa de saída de 0,5 USDT, que
        # passa a constar em fees_paid (0,5 entrada + 0,5 saída = 1,0).
        result = engine.execute_sell(
            "strat_a", "BTCUSDT", 50000.0, quantity=0.01, close_position=False
        )
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("strat_a")
        self.assertAlmostEqual(position.quantity, 0.01)
        self.assertAlmostEqual(position.fees_paid, 1.0)
        realized_before = self.db.load_wallet().realized_pnl
        self.assertAlmostEqual(realized_before, -0.75, places=2)

        self.futures.binance_position_amt = 0.0  # stop disparou na Binance
        self.futures.binance_mark_price = 51000.0
        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["closed_locally"]), 1)
        # Margem correta: 0,01 x 50000 + taxa de entrada proporcional
        # (0,5 x 0,01/0,02 = 0,25) = 500,25. A fórmula antiga devolveria
        # 500 + fees_paid (1,0) = 501,00, reembolsando taxas de saída.
        self.assertAlmostEqual(
            summary["closed_locally"][0]["margin_released"], 500.25, places=2
        )
        wallet = self.db.load_wallet()
        # 10000 - 1001 (reserva) + 0,5 (ajuste) + 500,25 (parcial, já com
        # o P&L -0,75) + 500,25 (reconciliação) = 9999,25: o prejuízo de
        # 0,75 do fechamento parcial continua contabilizado.
        self.assertAlmostEqual(wallet.available_balance, 9999.25, places=2)
        self.assertNotAlmostEqual(wallet.available_balance, 10000.0, places=2)
        self.assertAlmostEqual(wallet.realized_pnl, realized_before, places=2)
        self.assertAlmostEqual(wallet.invested_capital, 0.0, places=2)
        closed = self.db.get_position(position.id)
        self.assertEqual(closed.status, "closed")
        self.assertTrue(
            any("fechada pela reconciliação" in text for text in _event_texts(self.db))
        )

    # ---------- 2. importação Futures ----------
    def test_futures_imports_external_position_with_real_entry_price(self):
        engine = self._futures_engine()
        # Posição manual na Binance, sem registro local. O saldo livre do
        # fake (7600) já é o saldo após a margem da posição importada
        # (0,05 x 48000 = 2400), para não gerar alerta de saldo no teste.
        self.futures.binance_position_amt = 0.05
        self.futures.binance_entry_price = 48000.0
        self.futures.binance_mark_price = 52000.0
        self.futures.binance_update_time = 1_700_000_000_000
        self.futures.free_usdt = 7600.0
        self.futures.open_stops = [{"algoId": 777, "triggerPrice": 47000.0}]

        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["imported_external"]), 1)
        imported = summary["imported_external"][0]
        self.assertEqual(imported["entry_price"], 48000.0)
        self.assertFalse(imported["estimated_entry"])
        self.assertEqual(imported["stop_id"], "777")
        positions = [p for p in self.db.get_all_positions() if p.status == "open"]
        self.assertEqual(len(positions), 1)
        position = positions[0]
        self.assertEqual(position.strategy_id, "binance")
        self.assertEqual(position.side, "long")
        self.assertAlmostEqual(position.quantity, 0.05)
        self.assertAlmostEqual(position.avg_entry_price, 48000.0)
        self.assertAlmostEqual(position.current_price, 52000.0)
        self.assertAlmostEqual(position.stop_price, 47000.0)
        self.assertEqual(position.exchange_stop_id, "777")
        self.assertEqual(position.opened_at, "2023-11-14T22:13:20+00:00")
        self.assertAlmostEqual(position.fees_paid, 0.0)
        wallet = self.db.load_wallet()
        self.assertAlmostEqual(wallet.invested_capital, 2400.0, places=2)
        self.assertAlmostEqual(wallet.available_balance, 7600.0, places=2)
        trades = self.db.get_all_trades()
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].strategy_id, "binance")
        self.assertEqual(trades[0].cost_breakdown["source"], "binance")
        self.assertTrue(trades[0].cost_breakdown["external"])
        self.assertTrue(
            any("importada" in text for text in _event_texts(self.db))
        )
        # Nenhuma ordem foi enviada pela reconciliação.
        self.assertNotIn("market", [call[0] for call in self.futures.calls])
        self.assertNotIn("stop", [call[0] for call in self.futures.calls])
        # Segunda reconciliação não duplica a importação.
        summary2 = engine.reconcile_futures_positions()
        self.assertEqual(summary2["imported_external"], [])
        self.assertEqual(
            len([p for p in self.db.get_all_positions() if p.status == "open"]), 1
        )

    # ---------- 2b. stop da Binance adotado ----------
    def test_futures_stop_from_binance_updates_local_stop_id(self):
        engine = self._futures_engine()
        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        self.assertEqual(self.db.get_open_position("strat_a").exchange_stop_id, "100")
        market_before = len([c for c in self.futures.calls if c[0] == "market"])
        # O stop 100 sumiu e outro stop (201) está aberto: foi recriado
        # fora do app (ex.: trailing). Vale a Binance.
        self.futures.binance_position_amt = 0.01
        self.futures.open_stops = [{"algoId": 201, "triggerPrice": 49000.0}]

        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["stops_updated"]), 1)
        self.assertEqual(summary["stops_updated"][0]["stop_id"], "201")
        self.assertEqual(summary["stops_updated"][0]["old_stop_id"], "100")
        self.assertEqual(self.db.get_open_position("strat_a").exchange_stop_id, "201")
        self.assertEqual(summary["alerts"], [])
        self.assertTrue(
            any("adotado" in text for text in _event_texts(self.db))
        )
        market_after = len([c for c in self.futures.calls if c[0] == "market"])
        self.assertEqual(market_after, market_before)

    # ---------- 2c. posição desprotegida ----------
    def test_futures_unprotected_position_alerts_and_records_event(self):
        engine = self._futures_engine()
        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        self.futures.binance_position_amt = 0.01
        self.futures.open_stops = []  # nenhum stop na Binance

        summary = engine.reconcile_futures_positions()

        self.assertTrue(any("DESPROTEGIDA" in alert for alert in summary["alerts"]))
        self.assertTrue(
            any("DESPROTEGIDA" in text for text in _event_texts(self.db))
        )
        position = self.db.get_open_position("strat_a")
        self.assertIsNotNone(position)  # nada foi fechado nem operado
        self.assertEqual(position.exchange_stop_id, "100")

    # ---------- 2d. divergência de saldo ----------
    def test_futures_balance_divergence_alerts_without_overwriting_wallet(self):
        engine = self._futures_engine()
        self.futures.free_usdt = 9000.0  # local tem 10000 disponíveis

        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["balance_alerts"]), 1)
        alert = summary["balance_alerts"][0]
        self.assertAlmostEqual(alert["binance_free"], 9000.0)
        self.assertAlmostEqual(alert["local_available"], 10000.0)
        # A carteira local NÃO foi sobrescrita com o saldo da Binance.
        self.assertAlmostEqual(self.db.load_wallet().available_balance, 10000.0)
        self.assertTrue(
            any("Divergência de saldo" in text for text in _event_texts(self.db))
        )
        # Diferença dentro da tolerância (5 USDT < 10; 50 USDT < 1% de
        # 10000) não gera alerta.
        self.futures.free_usdt = 9995.0
        self.assertEqual(engine.reconcile_futures_positions()["balance_alerts"], [])
        self.futures.free_usdt = 9950.0
        self.assertEqual(engine.reconcile_futures_positions()["balance_alerts"], [])

    # ---------- 3. importação Spot ----------
    def test_spot_imports_external_position_with_estimated_entry_price(self):
        engine = self._spot_engine()
        self.spot.btc = 0.5
        self.spot.trade_history = [
            {
                "order_id": "77",
                "symbol": "BTCUSDT",
                "side": "buy",
                "quantity": 0.5,
                "price": 49000.0,
                "quote_qty": 24500.0,
                "fee_quote": 0.0,
                "time": 1_700_000_000_000,
                "is_maker": False,
            }
        ]

        summary = engine.reconcile_spot_startup()

        self.assertEqual(len(summary["imported_external"]), 1)
        imported = summary["imported_external"][0]
        self.assertEqual(imported["entry_price"], 49000.0)
        self.assertTrue(imported["estimated_entry"])
        positions = [p for p in self.db.get_all_positions() if p.status == "open"]
        self.assertEqual(len(positions), 1)
        position = positions[0]
        self.assertEqual(position.strategy_id, "binance")
        self.assertEqual(position.side, "long")
        self.assertAlmostEqual(position.quantity, 0.5)
        self.assertAlmostEqual(position.avg_entry_price, 49000.0)
        self.assertAlmostEqual(position.stop_price, 0.0)
        self.assertEqual(position.opened_at, "2023-11-14T22:13:20+00:00")
        trades = self.db.get_all_trades()
        self.assertEqual(len(trades), 1)
        self.assertTrue(trades[0].cost_breakdown["external"])
        self.assertTrue(trades[0].cost_breakdown["estimated_entry"])
        self.assertIsNone(self.db.get_strategy("binance"))
        self.assertTrue(
            any("ESTIMADO" in text for text in _event_texts(self.db))
        )
        self.assertEqual(self.spot.buy_count, 0)
        self.assertEqual(self.spot.sell_count, 0)
        # Segunda reconciliação não duplica a importação.
        summary2 = engine.reconcile_spot_startup()
        self.assertEqual(summary2["imported_external"], [])
        self.assertEqual(
            len([p for p in self.db.get_all_positions() if p.status == "open"]), 1
        )

    def test_spot_balance_without_buy_fill_only_alerts(self):
        engine = self._spot_engine()
        self.spot.btc = 0.5
        self.spot.trade_history = []  # sem fill: sem preço de entrada

        summary = engine.reconcile_spot_startup()

        self.assertEqual(summary["imported_external"], [])
        self.assertTrue(summary["alerts"])
        self.assertEqual(self.db.get_all_positions(), [])

    def test_spot_open_orders_only_alert_and_never_trade(self):
        engine = self._spot_engine()
        self.spot.open_orders = [{"orderId": 42, "symbol": "BTCUSDT"}]

        summary = engine.reconcile_spot_startup()

        self.assertTrue(summary["alerts"])
        self.assertEqual(self.db.get_all_positions(), [])
        self.assertEqual(self.spot.buy_count, 0)
        self.assertEqual(self.spot.sell_count, 0)
        self.assertTrue(
            any("ordem" in text for text in _event_texts(self.db))
        )

    # ---------- 4. ordem sem confirmação não cria nada ----------
    def test_spot_order_without_confirmation_creates_nothing(self):
        engine = self._spot_engine()
        self.spot.raise_on_place = True  # exceção no envio
        self.spot.get_order_status = "NEW"  # ordem existe, mas sem fill

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, usdt_amount=100.0, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("strat_a"))
        self.assertEqual(self.db.get_all_trades(), [])
        self.assertEqual(self.spot.buy_count, 1)  # uma tentativa, sem reenvio

    def test_futures_order_without_confirmation_creates_nothing(self):
        engine = self._futures_engine()
        self.futures.raise_on_place = True  # exceção no envio
        self.futures.get_order_status = "NEW"  # ordem existe, mas sem fill
        before = self.db.load_wallet().available_balance

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("strat_a"))
        self.assertEqual(self.db.get_all_trades(), [])
        # A margem reservada antes do envio foi devolvida.
        self.assertAlmostEqual(
            self.db.load_wallet().available_balance, before, places=2
        )

    # ---------- 5. posição externa não é de estratégia ----------
    def test_imported_external_position_has_no_strategy_and_no_strategy_stop(self):
        engine = self._futures_engine()
        self.futures.binance_position_amt = 0.05
        self.futures.binance_entry_price = 48000.0
        self.futures.binance_mark_price = 52000.0
        self.futures.free_usdt = 7600.0
        self.futures.open_stops = [{"algoId": 777, "triggerPrice": 47000.0}]

        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["imported_external"]), 1)
        position = self.db.get_open_position("binance")
        self.assertIsNotNone(position)
        self.assertEqual(position.strategy_id, "binance")
        # Não existe estratégia "binance": o motor nunca opera sobre ela.
        self.assertIsNone(self.db.get_strategy("binance"))
        # O stop é o trigger da Binance, não um stop de estratégia: a
        # reconciliação não colocou nenhum stop novo.
        self.assertAlmostEqual(position.stop_price, 47000.0)
        self.assertNotIn("stop", [call[0] for call in self.futures.calls])
        trade = self.db.get_all_trades()[0]
        self.assertEqual(trade.cost_breakdown["source"], "binance")
        self.assertTrue(trade.cost_breakdown["external"])


if __name__ == "__main__":
    unittest.main()
