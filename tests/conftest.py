"""Fakes compartilhados pelos testes do motor (sem rede, sem Binance).

``FakeFuturesClient`` é a conta USD-M Futures em memória usada pelos testes
de ``ExecutionEngine``. Antes existiam 5 cópias dela (uma em cada arquivo de
teste); esta é a versão única, com a união dos recursos das 5:

- de ``test_futures.py``: ``fail_stop`` no construtor e ``stop_client_algo_ids``.
- de ``test_daily_loss.py``: ``updateTime`` da ordem é o instante real
  (``datetime.now``) — sem isso o fechamento não cairia no dia UTC de hoje
  e a trava de perda diária não bateria nos testes.
- de ``test_binance_truth.py``: ``get_order`` (com ``get_order_status``),
  ``get_position`` (com ``binance_*``), ``get_free_balance`` (com
  ``free_usdt``), ``raise_on_place``, ``next_status``, ``fail_next_place`` /
  ``execute_next_place``, ``fail_reduce_only`` e ``fail_cancel_ids``.
- de ``test_order_idempotency.py``: ``cancel_failures_remaining``.
- de ``test_stop_idempotency.py``: ``lose_first_stop_response`` e
  ``fail_first_stop`` (ambos de uma só vez).

Nenhum teste depende do ``updateTime`` fixo (2023) que 4 das cópias usavam
na ordem de mercado: a única asserção com essa data
(``test_binance_truth.py``, ``opened_at``) vem de ``get_position``
(``binance_update_time``), que continua fixo aqui.
"""

from datetime import datetime, timezone

from cryptobot_lab.exchange.futures_client import BinanceFuturesClient


class FakeFuturesClient:
    """Conta USD-M Futures em memória, com injeção de falhas de envio."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0, fail_stop: bool = False):
        self.price = price
        self.calls = []
        self.client_order_ids = []
        self.stop_client_algo_ids = []
        self.executed = {}  # clientOrderId -> ordem
        self._next_order = 1
        self._next_stop = 100
        self.fail_stop = fail_stop
        self.fail_next_place = False
        self.execute_next_place = True
        self.fail_reduce_only = False
        self.next_status = None
        self.raise_on_place = False  # envio levanta exceção (timeout)
        self.get_order_status = None  # status que get_order devolve
        self.binance_position_amt = 0.0
        self.binance_position_symbol = "BTCUSDT"
        self.binance_entry_price = 50000.0
        self.binance_mark_price = 50000.0
        self.binance_update_time = 1_700_000_000_000
        self.free_usdt = 10000.0
        self.open_stops = []  # [{"algoId": int, "triggerPrice": float}]
        self.open_stops_symbol = "BTCUSDT"
        self.fail_cancel_ids = set()  # algoIds cujo cancelamento falha
        self.cancel_failures_remaining = 0
        self.lose_first_stop_response = False
        self.fail_first_stop = False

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

    def cancel_algo_order(self, symbol, algo_id):
        self.calls.append(("cancel_stop", symbol, str(algo_id)))
        if self.cancel_failures_remaining > 0:
            self.cancel_failures_remaining -= 1
            return {"success": False, "message": "cancelamento recusado"}
        if str(algo_id) in {str(item) for item in self.fail_cancel_ids}:
            return {"success": False, "message": "cancelamento recusado"}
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
        # Lote 10 — Multi-moedas: a posição da Binance é por símbolo.
        # O fake devolve a posição configurada só no símbolo dela
        # (padrão BTCUSDT, como os testes antigos assumiam); nos outros
        # símbolos não há posição. Testes multi-moedas podem apontar
        # ``binance_position_symbol`` para outra moeda.
        if symbol != self.binance_position_symbol:
            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "positionAmt": "0",
                    "entryPrice": "0",
                    "markPrice": str(self.binance_mark_price),
                    "updateTime": self.binance_update_time,
                },
            }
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
        # Lote 10 — Multi-moedas: os stops abertos também são por
        # símbolo (mesma regra da posição: só o símbolo configurado
        # — padrão BTCUSDT — enxerga os stops do fake).
        if symbol != self.open_stops_symbol:
            return {"success": True, "orders": []}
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
        # Instante real (não fixo): o motor usa o updateTime para datar o
        # trade, e a trava de perda diária só conta o dia UTC de hoje.
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        order = {
            "orderId": order_id,
            "clientOrderId": new_client_order_id or f"fake-{order_id}",
            "executedQty": f"{executed_qty:.8f}",
            "avgPrice": f"{self.price:.8f}",
            "cumQuote": f"{quantity * self.price:.8f}",
            "fills": [{"commission": "0.5", "commissionAsset": "USDT"}],
            "updateTime": now_ms,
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
        self.stop_client_algo_ids.append(client_algo_id)
        if self.fail_stop:
            return {"success": False, "message": "stop recusado"}
        if self.fail_first_stop:
            self.fail_first_stop = False
            return {"success": False, "message": "stop recusado"}
        stop_id = self._next_stop
        self._next_stop += 1
        self.open_stops.append(
            {
                "algoId": stop_id,
                "triggerPrice": stop_price,
                "clientAlgoId": client_algo_id,
            }
        )
        if self.lose_first_stop_response:
            self.lose_first_stop_response = False
            # O stop FOI criado na Binance, mas a resposta se perdeu.
            return {"success": False, "message": "timeout simulado"}
        return {"success": True, "order": {"algoId": stop_id}}
