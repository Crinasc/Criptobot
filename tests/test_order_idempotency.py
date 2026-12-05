"""Testes de idempotência e reconciliação de ordens (C3, NF1–NF3, NF8–NF10).

Todos os testes usam clientes falsos em memória; nenhuma ordem real é
enviada e nada toca a rede.
"""

import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

from binance.exceptions import BinanceAPIException

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient

STEP = 0.00001


def _api_error(code: int, message: str) -> BinanceAPIException:
    response = MagicMock()
    response.status_code = 400
    response.text = f'{{"code": {code}, "msg": "{message}"}}'
    return BinanceAPIException(response, 400, response.text)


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
        self.binance_position_amt = 0.0
        self.binance_mark_price = 50000.0
        self.open_stops = []  # [{"algoId": int}]
        self.cancel_failures_remaining = 0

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
        if self.cancel_failures_remaining > 0:
            self.cancel_failures_remaining -= 1
            return {"success": False, "message": "cancelamento recusado"}
        self.open_stops = [
            item for item in self.open_stops if str(item.get("algoId")) != str(algo_id)
        ]
        return {"success": True}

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
                "markPrice": str(self.binance_mark_price),
            },
        }

    def get_open_algo_orders(self, symbol):
        return {"success": True, "orders": list(self.open_stops)}

    def place_market_order(
        self, symbol, side, quantity, reduce_only=False, new_client_order_id=None
    ):
        self.calls.append(("market", side, quantity, reduce_only))
        self.client_order_ids.append(new_client_order_id)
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

    def place_stop_market(
        self, symbol, side, stop_price, close_position=True, client_algo_id=None
    ):
        self.calls.append(("stop", side, stop_price, close_position))
        if self.fail_stop:
            return {"success": False, "message": "stop recusado"}
        stop_id = self._next_stop
        self._next_stop += 1
        self.open_stops.append({"algoId": stop_id})
        return {"success": True, "order": {"algoId": stop_id}}


def _futures_settings():
    return Settings(
        execution_mode="demo",
        execution_product="usdm_futures",
        futures_api_key="k" * 25,
        futures_api_secret="s" * 25,
        futures_connected=True,
        futures_can_trade=True,
    )


class IdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Database(Path(self.temp_dir.name) / "idem.db")
        self.db.initialize()

    def test_new_client_order_id_format_is_unique(self):
        ids = {ExecutionEngine._new_client_order_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)
        for value in ids:
            self.assertRegex(value, r"^nxb[0-9a-f]{32}$")
            self.assertEqual(len(value), 35)

    # ---------- Futures ----------
    def _futures_engine(self):
        self.futures = FakeFuturesClient()
        engine = ExecutionEngine(
            self.db, futures_client_factory=lambda s: self.futures
        )
        self.db.save_settings(_futures_settings())
        return engine

    def test_futures_open_and_close_send_unique_client_order_ids(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        engine.execute_buy(
            "strat_b", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        engine.execute_sell("strat_a", "BTCUSDT", 50000.0, close_position=True)

        self.assertEqual(len(self.futures.client_order_ids), 3)
        self.assertEqual(len(set(self.futures.client_order_ids)), 3)
        for value in self.futures.client_order_ids:
            self.assertTrue(value.startswith("nxb"))

    def test_futures_timeout_after_execution_recovers_without_duplicate_order(self):
        engine = self._futures_engine()
        self.futures.fail_next_place = True  # timeout, mas a ordem executou

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertTrue(result.success, result.message)
        self.assertIsNotNone(self.db.get_open_position("strat_a"))
        market_calls = [c for c in self.futures.calls if c[0] == "market"]
        self.assertEqual(len(market_calls), 1)  # nenhuma segunda ordem

    def test_futures_new_order_with_zero_fill_opens_nothing_and_releases_margin(self):
        engine = self._futures_engine()
        self.futures.next_status = "NEW"
        before = self.db.load_wallet().available_balance

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("strat_a"))
        self.assertAlmostEqual(
            self.db.load_wallet().available_balance, before, places=2
        )

    def test_open_and_close_never_cancel_other_positions_stop(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        engine.execute_buy(
            "strat_b", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.assertEqual(self.db.get_open_position("strat_a").exchange_stop_id, "100")
        self.assertEqual(self.db.get_open_position("strat_b").exchange_stop_id, "101")

        result = engine.execute_sell(
            "strat_a", "BTCUSDT", 50000.0, close_position=True
        )

        self.assertTrue(result.success, result.message)
        self.assertNotIn(("cancel_all", "BTCUSDT"), self.futures.calls)
        cancelled = [
            call[2] for call in self.futures.calls if call[0] == "cancel_stop"
        ]
        self.assertEqual(cancelled, ["100"])  # só o stop da própria posição
        other = self.db.get_open_position("strat_b")
        self.assertIsNotNone(other)
        self.assertEqual(other.exchange_stop_id, "101")

    def test_reconcile_closes_local_position_gone_on_binance_without_order(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        position = self.db.get_open_position("strat_a")
        self.futures.binance_position_amt = 0.0  # stop disparou na Binance
        self.futures.binance_mark_price = 51000.0
        market_calls_before = len(
            [c for c in self.futures.calls if c[0] == "market"]
        )

        summary = engine.reconcile_futures_positions()

        self.assertEqual(len(summary["closed_locally"]), 1)
        self.assertEqual(summary["closed_locally"][0]["position_id"], position.id)
        closed = self.db.get_position(position.id)
        self.assertEqual(closed.status, "closed")
        self.assertEqual(closed.current_price, 51000.0)
        market_calls_after = len(
            [c for c in self.futures.calls if c[0] == "market"]
        )
        self.assertEqual(market_calls_after, market_calls_before)

    def test_reconcile_only_alerts_on_mismatch_and_cancels_orphan_stop(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.futures.binance_position_amt = 0.02  # Binance tem mais que o local

        summary = engine.reconcile_futures_positions()

        self.assertTrue(summary["alerts"])
        self.assertEqual(summary["closed_locally"], [])
        self.assertIsNotNone(self.db.get_open_position("strat_a"))

        self.futures.binance_position_amt = 0.01
        self.futures.open_stops.append({"algoId": 999})  # stop sem registro local
        summary = engine.reconcile_futures_positions()
        # S2.3: o órfão 999 é cancelado (o stop local 100 é conhecido e
        # fica), não só alertado — e a posição local continua aberta.
        self.assertEqual(
            summary["orphan_stops_cancelled"],
            [{"symbol": "BTCUSDT", "stop_id": "999"}],
        )
        self.assertIn(("cancel_stop", "BTCUSDT", "999"), self.futures.calls)
        self.assertNotIn(("cancel_stop", "BTCUSDT", "100"), self.futures.calls)
        self.assertIsNotNone(self.db.get_open_position("strat_a"))

    def test_safety_close_unconfirmed_keeps_local_position_open(self):
        engine = self._futures_engine()
        self.futures.fail_stop = True
        self.futures.fail_reduce_only = True  # fechamento falha sem executar

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        position = self.db.get_open_position("strat_a")
        self.assertIsNotNone(position)  # mantida aberta, não marcada fechada
        self.assertEqual(position.quantity, 0.01)
        self.assertEqual(position.exchange_stop_id, "")
        market_calls = [c for c in self.futures.calls if c[0] == "market"]
        self.assertEqual(len(market_calls), 2)  # abertura + segurança, sem duplicata

    def test_safety_close_confirmed_releases_margin(self):
        engine = self._futures_engine()
        self.futures.fail_stop = True
        before = self.db.load_wallet().available_balance

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("strat_a"))
        self.assertAlmostEqual(
            self.db.load_wallet().available_balance, before, places=2
        )

    def test_futures_open_with_insufficient_margin_for_fee_fails_before_order(self):
        engine = self._futures_engine()
        wallet = self.db.load_wallet()
        # Nocional (500) cabe, mas nocional + taxa estimada (500,50) não.
        self.db.save_wallet(replace(wallet, available_balance=500.4))

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertEqual(
            [c for c in self.futures.calls if c[0] == "market"], []
        )
        self.assertAlmostEqual(
            self.db.load_wallet().available_balance, 500.4, places=2
        )

    def test_futures_open_releases_reservation_when_order_fails(self):
        engine = self._futures_engine()
        self.futures.fail_next_place = True
        self.futures.execute_next_place = False
        before = self.db.load_wallet().available_balance

        result = engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )

        self.assertFalse(result.success)
        self.assertIsNone(self.db.get_open_position("strat_a"))
        self.assertAlmostEqual(
            self.db.load_wallet().available_balance, before, places=2
        )

    def test_partial_close_without_stop_replacement_fails_keeping_old_stop(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.02, stop_price=49000.0
        )
        self.futures.fail_stop = True
        self.futures.price = 51000.0

        result = engine.execute_sell(
            "strat_a", "BTCUSDT", 51000.0, quantity=0.01
        )

        self.assertFalse(result.success)  # não tratado como sucesso
        position = self.db.get_open_position("strat_a")
        self.assertIsNotNone(position)
        self.assertAlmostEqual(position.quantity, 0.01)
        self.assertEqual(position.exchange_stop_id, "100")  # stop antigo mantido
        stops = [c for c in self.futures.calls if c[0] == "stop"]
        self.assertEqual(len(stops), 3)  # 1 abertura + 2 tentativas (retry)

    def test_trailing_stop_cancel_failure_retries_then_rolls_back(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        # As 2 tentativas de cancelar o stop antigo falham; o rollback do
        # stop novo funciona.
        self.futures.cancel_failures_remaining = 2

        updated = engine.update_trailing_stop("strat_a", 49500.0)

        self.assertAlmostEqual(updated.stop_price, 49000.0)  # não aplicado
        self.assertEqual(updated.exchange_stop_id, "100")
        cancels = [c for c in self.futures.calls if c[0] == "cancel_stop"]
        self.assertEqual(
            [c[2] for c in cancels], ["100", "100", "101"]
        )  # 2 tentativas + rollback do novo

    def test_trailing_stop_cancel_and_rollback_failure_signals_unsafe(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        position = self.db.get_open_position("strat_a")
        self.futures.cancel_failures_remaining = 100  # nada cancela

        ok, error, new_stop, new_stop_id = engine._replace_futures_stop(
            _futures_settings(), position, 49500.0
        )

        self.assertFalse(ok)  # trailing não aplicado com segurança
        self.assertIn("segurança", error)
        self.assertEqual(new_stop_id, "101")  # novo stop vivo, sem rollback
        kept = engine.update_trailing_stop("strat_a", 49500.0)
        self.assertAlmostEqual(kept.stop_price, 49000.0)

    def test_trailing_stop_cancel_failure_then_success_applies_trailing(self):
        engine = self._futures_engine()
        engine.execute_buy(
            "strat_a", "BTCUSDT", 50000.0, 0.01, stop_price=49000.0
        )
        self.futures.cancel_failures_remaining = 1  # falha 1x, retry funciona

        updated = engine.update_trailing_stop("strat_a", 49500.0)

        self.assertAlmostEqual(updated.stop_price, 49500.0)
        self.assertEqual(updated.exchange_stop_id, "101")


class ClientGetOrderTests(unittest.TestCase):
    def test_futures_get_order_returns_order(self):
        factory = MagicMock()
        sdk = factory.return_value
        sdk.timestamp_offset = 0
        sdk.futures_time.return_value = {"serverTime": 1_700_000_000_000}
        sdk.futures_get_order.return_value = {
            "orderId": 9,
            "clientOrderId": "nxbxyz",
            "status": "FILLED",
        }

        client = BinanceFuturesClient(
            Settings(futures_api_key="fk" * 15, futures_api_secret="fs" * 15),
            client_factory=factory,
        )
        result = client.get_order("BTCUSDT", client_order_id="nxbxyz")

        self.assertTrue(result["success"])
        self.assertEqual(result["order"]["orderId"], 9)
        kwargs = sdk.futures_get_order.call_args.kwargs
        self.assertEqual(kwargs["origClientOrderId"], "nxbxyz")

    def test_futures_get_order_not_found_returns_not_found_flag(self):
        factory = MagicMock()
        sdk = factory.return_value
        sdk.timestamp_offset = 0
        sdk.futures_time.return_value = {"serverTime": 1_700_000_000_000}
        sdk.futures_get_order.side_effect = _api_error(
            -2013, "Order does not exist."
        )

        client = BinanceFuturesClient(
            Settings(futures_api_key="fk" * 15, futures_api_secret="fs" * 15),
            client_factory=factory,
        )
        result = client.get_order("BTCUSDT", client_order_id="nxbmissing")

        self.assertFalse(result["success"])
        self.assertTrue(result["not_found"])


if __name__ == "__main__":
    unittest.main()
