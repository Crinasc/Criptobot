"""Cliente para Binance USD-M Futures Demo (demo-fapi.binance.com).

O robô opera só no Futures: a estratégia de tendência opera comprado e
vendido no Futures Demo, com stop de proteção enviado à corretora como
ordem condicional STOP_MARKET.
"""

import threading
import time
from typing import Any, Callable

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException

from cryptobot_lab.data.database import Settings
from cryptobot_lab.money import EIGHT_DP, ZERO, quantize_money, to_money


# A Binance aceita no máximo 60000 ms para tolerar oscilações do relógio local.
RECV_WINDOW_MS = 60000
TIME_SYNC_INTERVAL_S = 60

# Retry com espera crescente para erros transitórios da Binance (B4.1/I10):
# no máximo 3 tentativas no total; a espera antes da 2ª é 1s e antes da
# 3ª é 2s (a escada continua com 4s caso o limite seja ampliado). Só
# retenta 429/-1003 e timeout/erro de rede; erro de verdade (-2010 saldo
# insuficiente, -1013 ordem inválida etc.) falha na hora, sem retentar.
MAX_SIGNED_ATTEMPTS = 3
SIGNED_RETRY_DELAYS_S = (1.0, 2.0, 4.0)
# Códigos de erro transitórios da Binance que valem uma nova tentativa.
RETRYABLE_API_CODES = frozenset({-1003})

# Cache de filtros compartilhado por símbolo entre instâncias (I10):
# validade de 1h, com trava de thread. O motor cria um cliente novo a
# cada execução; sem o cache compartilhado, cada um buscava as regras
# do par na rede e o cache nascia vazio toda vez.
FILTERS_CACHE_TTL_S = 3600.0
_filters_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_filters_cache_lock = threading.Lock()


def clear_filters_cache() -> None:
    """Limpa o cache compartilhado de filtros (usado nos testes)."""
    with _filters_cache_lock:
        _filters_cache.clear()


def _cached_filters(symbol: str) -> dict[str, Any] | None:
    with _filters_cache_lock:
        entry = _filters_cache.get(symbol)
    if entry is None:
        return None
    cached_at, data = entry
    if time.monotonic() - cached_at > FILTERS_CACHE_TTL_S:
        return None
    return data


def _store_filters(symbol: str, data: dict[str, Any]) -> None:
    with _filters_cache_lock:
        _filters_cache[symbol] = (time.monotonic(), data)


class BinanceFuturesClient:
    """Acesso assinado ao USD-M Futures.

    No Demo (``binance_environment == "demo"``) a chave do Demo vale para
    o Futures. No Testnet são ambientes distintos e as chaves Futures vêm
    de ``settings.futures_api_key`` / ``settings.futures_api_secret``.
    """

    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[..., Any] = Client,
        timeout: int = 20,
        sleep: Callable[[float], None] | None = None,
    ):
        self.settings = settings
        self.client = None
        self._last_time_sync = 0.0
        # Espera entre retentativas (injetável para os testes não demorarem).
        self._sleep = sleep or time.sleep
        if self.is_configured():
            environment_kwargs = (
                {"demo": True}
                if settings.binance_environment == "demo"
                else {"testnet": True}
            )
            self.client = client_factory(
                settings.effective_futures_api_key,
                settings.effective_futures_api_secret,
                {"timeout": timeout},
                ping=False,
                **environment_kwargs,
            )

    def is_configured(self) -> bool:
        return bool(
            self.settings.effective_futures_api_key
            and self.settings.effective_futures_api_secret
        )

    # ---------- infraestrutura ----------
    def sync_time(self, force: bool = False) -> int:
        if self.client is None:
            return 0
        now = time.monotonic()
        if (
            not force
            and self._last_time_sync
            and (now - self._last_time_sync) < TIME_SYNC_INTERVAL_S
        ):
            return self.client.timestamp_offset
        try:
            started = time.time() * 1000
            server_time = self.client.futures_time()["serverTime"]
            finished = time.time() * 1000
            local_time = (started + finished) / 2
            self.client.timestamp_offset = int(round(server_time - local_time))
            self._last_time_sync = now
        except Exception:
            pass
        return self.client.timestamp_offset

    @staticmethod
    def _is_retryable_api_error(exc: BinanceAPIException) -> bool:
        """True só para erro transitório: 429 ou -1003 (muitas requisições)."""
        if exc.code in RETRYABLE_API_CODES:
            return True
        return getattr(exc, "status_code", None) == 429

    def _signed_request(self, func: Callable[..., Any], **kwargs: Any) -> Any:
        """Chamada assinada com retry e espera crescente (B4.1/I10).

        - Erro de relógio (-1021): sincroniza e tenta de novo na hora
          (comportamento anterior, uma vez só).
        - 429/-1003 e timeout/erro de rede: espera 1s, depois 2s, no
          máximo 3 tentativas no total.
        - Qualquer outro erro da Binance (-2010, -1013 etc.): falha na
          hora, sem retentar.
        """
        self.sync_time()
        time_synced = False
        for attempt in range(MAX_SIGNED_ATTEMPTS):
            try:
                return func(recvWindow=RECV_WINDOW_MS, **kwargs)
            except BinanceAPIException as exc:
                if exc.code == -1021 and not time_synced:
                    time_synced = True
                    self.sync_time(force=True)
                    if attempt + 1 < MAX_SIGNED_ATTEMPTS:
                        continue
                    raise
                if (
                    self._is_retryable_api_error(exc)
                    and attempt + 1 < MAX_SIGNED_ATTEMPTS
                ):
                    self._sleep(SIGNED_RETRY_DELAYS_S[attempt])
                    continue
                raise
            except (BinanceRequestException, TimeoutError, ConnectionError):
                if attempt + 1 < MAX_SIGNED_ATTEMPTS:
                    self._sleep(SIGNED_RETRY_DELAYS_S[attempt])
                    continue
                raise

    @staticmethod
    def _error_result(exc: Exception, action: str) -> dict[str, Any]:
        if isinstance(exc, BinanceAPIException):
            return {
                "success": False,
                "message": f"Erro da Binance Futures: {exc.message}",
                "error_code": exc.code,
            }
        if isinstance(exc, BinanceRequestException):
            return {
                "success": False,
                "message": f"Falha de rede ao acessar a Binance Futures: {exc}",
            }
        return {
            "success": False,
            "message": f"Erro inesperado ao {action} na Binance Futures: {exc}",
        }

    # ---------- conexão e conta ----------
    def test_connection(self) -> dict[str, Any]:
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        label = (
            "Futures Demo"
            if self.settings.binance_environment == "demo"
            else "Futures Testnet"
        )
        try:
            self.client.futures_ping()
            account = self._signed_request(self.client.futures_account)
            can_trade = bool(account.get("canTrade", False))
            position_mode = "desconhecido"
            try:
                mode = self._signed_request(self.client.futures_get_position_mode)
                position_mode = "hedge" if mode.get("dualSidePosition") else "one-way"
            except Exception:
                pass
            return {
                "success": True,
                "can_trade": can_trade,
                "position_mode": position_mode,
                "message": (
                    f"{label} conectado ({position_mode}) e com permissão de negociação."
                    if can_trade
                    else f"{label} conectado para leitura; a chave não tem permissão de negociação."
                ),
            }
        except Exception as exc:
            return self._error_result(exc, "conectar")

    def get_free_balance(self, asset: str = "USDT") -> dict[str, Any]:
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        try:
            balances = self._signed_request(self.client.futures_account_balance)
            for item in balances:
                if item.get("asset") == asset:
                    return {
                        "success": True,
                        "data": {
                            "free": to_money(item.get("availableBalance", 0)),
                            "total": to_money(item.get("balance", 0)),
                        },
                    }
            return {"success": False, "message": f"Ativo {asset} não encontrado na conta Futures."}
        except Exception as exc:
            return self._error_result(exc, "consultar saldo")

    def get_account_overview(self) -> dict[str, Any]:
        """Patrimônio da conta Futures, já em USDT.

        Usa ``futures_account`` (saldo da carteira + resultado aberto) e
        ``futures_position_information`` (posições abertas). Retorna
        ``total_usdt`` (patrimônio = carteira + P&L aberto),
        ``available_usdt`` (livre para novas ordens), ``cash_usdt``
        (igual ao livre, em USDT), ``invested_usdt`` (margem em uso),
        ``unrealized_profit_usdt`` e a lista ``positions`` (lado,
        quantidade, preço de entrada e de marcação por símbolo).
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        try:
            account = self._signed_request(self.client.futures_account)
        except Exception as exc:
            return self._error_result(exc, "consultar saldo da conta Futures")
        try:
            total_wallet = to_money(account.get("totalWalletBalance", 0) or 0)
            unrealized = to_money(account.get("totalUnrealizedProfit", 0) or 0)
            total_margin = to_money(account.get("totalMarginBalance", 0) or 0)
            available = to_money(account.get("availableBalance", 0) or 0)
        except (TypeError, ValueError):
            return {"success": False, "message": "Resposta inesperada da Binance Futures."}
        if total_margin <= 0:
            # Sem totalMarginBalance na resposta, usa carteira + P&L aberto.
            total_margin = total_wallet + unrealized
        invested = max(ZERO, total_margin - available)

        positions: list[dict[str, Any]] = []
        try:
            raw_positions = self._signed_request(
                self.client.futures_position_information
            )
        except Exception:
            raw_positions = []
        if isinstance(raw_positions, list):
            for item in raw_positions:
                try:
                    amount = float(item.get("positionAmt", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if amount == 0:
                    continue
                try:
                    entry = to_money(item.get("entryPrice", 0) or 0)
                    mark = to_money(item.get("markPrice", 0) or 0)
                    position_unrealized = to_money(
                        item.get("unRealizedProfit", 0) or 0
                    )
                    margin = to_money(item.get("initialMargin", 0) or 0)
                except (TypeError, ValueError):
                    continue
                positions.append(
                    {
                        "symbol": str(item.get("symbol", "")).upper(),
                        "side": "long" if amount > 0 else "short",
                        "quantity": abs(amount),
                        "entry_price": entry,
                        "mark_price": mark,
                        "unrealized_profit": position_unrealized,
                        "margin": margin,
                    }
                )

        return {
            "success": True,
            "data": {
                "balances": {
                    "USDT": {
                        "free": available,
                        "locked": invested,
                        "total": total_margin,
                        "price_usdt": 1.0,
                        "value_usdt": total_margin,
                    }
                },
                "total_usdt": quantize_money(total_margin, EIGHT_DP),
                "available_usdt": quantize_money(available, EIGHT_DP),
                "cash_usdt": quantize_money(available, EIGHT_DP),
                "invested_usdt": quantize_money(invested, EIGHT_DP),
                "unrealized_profit_usdt": quantize_money(unrealized, EIGHT_DP),
                "positions": positions,
                "open_positions": len(positions),
            },
        }

    def get_account_commission(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        """Consulta a taxa de comissão Futures da conta para um símbolo.

        O Futures não tem desconto BNB neste endpoint: os campos de
        desconto voltam zerados. Ordens a mercado são taker, então
        ``buyer_commission``/``seller_commission`` usam a taxa taker.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        try:
            result = self._signed_request(
                self.client.futures_commission_rate, symbol=symbol
            )
            maker = float(result.get("makerCommissionRate", "0") or 0)
            taker = float(result.get("takerCommissionRate", "0") or 0)
            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "maker_commission": maker,
                    "taker_commission": taker,
                    "buyer_commission": taker,
                    "seller_commission": taker,
                    "discount_enabled_account": False,
                    "discount_enabled_symbol": False,
                    "discount_asset": "",
                    "discount_rate": 0.0,
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar comissão Futures")

    def get_book_ticker(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        """Consulta melhor bid/ask do livro de ofertas Futures (spread)."""
        try:
            result = self.client.futures_orderbook_ticker(symbol=symbol)
            bid_price = float(result["bidPrice"])
            ask_price = float(result["askPrice"])
            spread = ask_price - bid_price
            spread_pct = (spread / bid_price) * 100 if bid_price > 0 else 0.0
            mid_price = (bid_price + ask_price) / 2
            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "bid_price": bid_price,
                    "bid_qty": float(result["bidQty"]),
                    "ask_price": ask_price,
                    "ask_qty": float(result["askQty"]),
                    "spread": spread,
                    "spread_pct": spread_pct,
                    "mid_price": mid_price,
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar book ticker Futures")

    def get_depth(self, symbol: str = "BTCUSDT", limit: int = 100) -> dict[str, Any]:
        """Consulta profundidade do livro Futures para estimar slippage."""
        try:
            result = self.client.futures_order_book(symbol=symbol, limit=limit)
            bids = [(float(price), float(qty)) for price, qty in result.get("bids", [])]
            asks = [(float(price), float(qty)) for price, qty in result.get("asks", [])]

            # Acumula quantidade até atingir volume alvo (para estimar preço médio de execução)
            def estimate_avg_price(levels: list[tuple[float, float]], target_qty: float) -> float | None:
                remaining = target_qty
                total_cost = 0.0
                total_qty = 0.0
                for price, qty in levels:
                    take = min(qty, remaining)
                    total_cost += take * price
                    total_qty += take
                    remaining -= take
                    if remaining <= 0:
                        break
                return total_cost / total_qty if total_qty > 0 else None

            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "bids": bids,
                    "asks": asks,
                    "estimate_avg_price": estimate_avg_price,
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar profundidade Futures")

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict[str, Any]:
        """Consulta os fills da conta Futures e agrupa por ordem.

        Cada item tem ``order_id``, ``symbol``, ``side`` (``"buy"``/``"sell"``),
        ``quantity``, ``price`` (médio ponderado), ``quote_qty``, ``fee_quote``
        (comissão em USDT, quando convertível), ``time``, ``is_maker`` e
        ``position_side`` (``"LONG"``/``"SHORT"``/``"BOTH"``/``""``).

        A comissão só entra em ``fee_quote`` quando está em USDT ou no ativo
        base (convertida pelo preço do fill). Comissão em outro
        ativo não é convertida — o valor bruto vai em ``commission`` /
        ``commission_asset`` para o chamador registrar sem inventar conversão.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        try:
            fills = self._signed_request(
                self.client.futures_account_trades, symbol=symbol, limit=limit
            )
        except Exception as exc:
            return self._error_result(exc, "consultar histórico de ordens")
        if not isinstance(fills, list):
            return {"success": False, "message": "Resposta inesperada da Binance."}

        base_asset = symbol[:-4] if symbol.upper().endswith("USDT") else symbol
        quote_asset = "USDT"
        orders: dict[str, dict[str, Any]] = {}
        try:
            for fill in fills:
                order_id = str(fill.get("orderId") or "")
                if not order_id:
                    continue
                price = to_money(fill.get("price", 0) or 0)
                quantity = float(fill.get("qty", 0) or 0)
                quote_qty = to_money(fill.get("quoteQty", 0) or 0)
                commission = float(fill.get("commission", 0) or 0)
                commission_asset = str(fill.get("commissionAsset", "") or "")
                timestamp = int(fill.get("time", 0) or 0)

                fee_quote = ZERO
                if commission_asset == quote_asset:
                    fee_quote = to_money(commission)
                elif commission_asset == base_asset:
                    fee_quote = to_money(commission) * price

                order = orders.get(order_id)
                if order is None:
                    order = {
                        "order_id": order_id,
                        "symbol": symbol.upper(),
                        "side": str(fill.get("side", "")).lower(),
                        "quantity": 0.0,
                        "quote_qty": ZERO,
                        "fee_quote": ZERO,
                        "time": 0,
                        "is_maker": bool(fill.get("maker", False)),
                        "position_side": str(fill.get("positionSide", "") or "").upper(),
                        "commission": 0.0,
                        "commission_asset": commission_asset,
                    }
                    orders[order_id] = order

                order["quantity"] += quantity
                order["quote_qty"] += quote_qty
                order["fee_quote"] += fee_quote
                if commission_asset == order["commission_asset"]:
                    order["commission"] += commission
                order["time"] = max(order["time"], timestamp)
        except (TypeError, ValueError) as exc:
            return self._error_result(exc, "interpretar histórico de ordens")

        result = []
        for order in orders.values():
            if order["quantity"] <= 0:
                continue
            order["price"] = to_money(order["quote_qty"]) / to_money(order["quantity"])
            result.append(order)
        result.sort(key=lambda item: item["time"])
        return {"success": True, "data": result}

    def ensure_account_configuration(
        self, symbol: str, leverage: int = 1
    ) -> dict[str, Any]:
        """Garante One-way + Isolated + alavancagem definida para o símbolo."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        try:
            mode = self._signed_request(self.client.futures_get_position_mode)
            if mode.get("dualSidePosition"):
                self._signed_request(
                    self.client.futures_change_position_mode, dualSidePosition="false"
                )
        except BinanceAPIException as exc:
            if exc.code not in (-4059,):  # -4059: no need to change position side
                return {
                    "success": False,
                    "message": (
                        "A conta Futures está em Hedge Mode e não foi possível mudar para "
                        "One-way. Feche posições/ordens e tente novamente."
                    ),
                    "error_code": exc.code,
                }
        except Exception as exc:
            return self._error_result(exc, "configurar modo de posição")

        try:
            self._signed_request(
                self.client.futures_change_margin_type,
                symbol=symbol,
                marginType="ISOLATED",
            )
        except BinanceAPIException as exc:
            # -4046: a margem já está no tipo solicitado.
            if exc.code != -4046:
                return self._error_result(exc, "configurar margem isolada")
        except Exception as exc:
            return self._error_result(exc, "configurar margem isolada")

        try:
            self._signed_request(
                self.client.futures_change_leverage, symbol=symbol, leverage=leverage
            )
        except Exception as exc:
            return self._error_result(exc, "configurar alavancagem")
        return {"success": True, "message": "Conta Futures configurada (One-way, Isolated)."}

    # ---------- regras do símbolo ----------
    def get_symbol_filters(self, symbol: str) -> dict[str, Any]:
        """Regras do par, do cache compartilhado por símbolo (I10).

        O cache vive no módulo (não na instância): o motor cria um
        cliente novo a cada execução, e o segundo reaproveita as regras
        buscadas pelo primeiro por até 1h. Cache vencido é buscado de
        novo; falha de rede não apaga o que estava guardado.
        """
        cached = _cached_filters(symbol)
        if cached is not None:
            return {"success": True, "data": cached}
        try:
            info = self.client.futures_exchange_info()
        except Exception as exc:
            return self._error_result(exc, "consultar regras do par")
        for item in info.get("symbols", []):
            if item.get("symbol") != symbol:
                continue
            filters = {entry.get("filterType"): entry for entry in item.get("filters", [])}
            price_filter = filters.get("PRICE_FILTER", {})
            lot_size = filters.get("LOT_SIZE", {})
            market_lot = filters.get("MARKET_LOT_SIZE", {})
            min_notional = filters.get("MIN_NOTIONAL", {})
            data = {
                "symbol": symbol,
                "base_asset": item.get("baseAsset", ""),
                "quote_asset": item.get("quoteAsset", "USDT"),
                "status": item.get("status", ""),
                "step_size": float(lot_size.get("stepSize", "0.001")),
                "min_qty": float(lot_size.get("minQty", "0")),
                "market_step_size": float(
                    market_lot.get("stepSize", lot_size.get("stepSize", "0.001"))
                ),
                "market_min_qty": float(
                    market_lot.get("minQty", lot_size.get("minQty", "0"))
                ),
                "tick_size": float(price_filter.get("tickSize", "0.01")),
                "min_notional": float(min_notional.get("notional", "0")),
            }
            _store_filters(symbol, data)
            return {"success": True, "data": data}
        return {"success": False, "message": f"Par {symbol} não encontrado no Futures."}

    # ---------- ordens ----------
    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        reduce_only: bool = False,
        new_client_order_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "MARKET",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "newOrderRespType": "RESULT",
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        if new_client_order_id:
            params["newClientOrderId"] = new_client_order_id
        try:
            order = self._signed_request(self.client.futures_create_order, **params)
            return {"success": True, "order": order}
        except Exception as exc:
            return self._error_result(exc, "enviar ordem a mercado")

    def get_order(
        self,
        symbol: str,
        order_id: int | str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Consulta uma ordem Futures por id ou por clientOrderId.

        Ordem inexistente (-2013) retorna ``{"success": False,
        "not_found": True}`` em vez de levantar exceção.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        if order_id is None and not client_order_id:
            return {"success": False, "message": "Informe order_id ou client_order_id."}
        try:
            params: dict[str, Any] = {"symbol": symbol}
            if order_id is not None:
                params["orderId"] = order_id
            if client_order_id:
                params["origClientOrderId"] = client_order_id
            order = self._signed_request(self.client.futures_get_order, **params)
            return {"success": True, "order": order}
        except BinanceAPIException as exc:
            if exc.code == -2013 or "Order does not exist" in str(exc.message):
                return {
                    "success": False,
                    "not_found": True,
                    "message": "Ordem não encontrada na Binance Futures.",
                }
            return self._error_result(exc, "consultar ordem")
        except Exception as exc:
            return self._error_result(exc, "consultar ordem")

    def place_stop_market(
        self,
        symbol: str,
        side: str,
        stop_price: float,
        close_position: bool = True,
        client_algo_id: str | None = None,
    ) -> dict[str, Any]:
        """Cria STOP_MARKET de proteção. closePosition fecha a posição inteira.

        ``client_algo_id`` é o id único do stop na Binance (clientAlgoId):
        a mesma tentativa de stop reusa o mesmo id, para a retentativa
        não criar um segundo stop quando a resposta da primeira se
        perdeu. A API de algo orders NÃO aceita newClientOrderId — o
        campo dela é clientAlgoId (python-binance 1.0.37); sem ele, o
        SDK gera um id aleatório por chamada.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API Futures não configuradas."}
        params: dict[str, Any] = {
            "algoType": "CONDITIONAL",
            "symbol": symbol,
            "side": side.upper(),
            "type": "STOP_MARKET",
            "triggerPrice": f"{stop_price:.8f}".rstrip("0").rstrip("."),
            "workingType": "MARK_PRICE",
            "priceProtect": "TRUE",
        }
        if close_position:
            params["closePosition"] = "true"
        if client_algo_id:
            params["clientAlgoId"] = client_algo_id
        try:
            order = self._signed_request(
                self.client.futures_create_algo_order, **params
            )
            return {"success": True, "order": order}
        except Exception as exc:
            return self._error_result(exc, "enviar stop de proteção")

    def cancel_algo_order(self, symbol: str, algo_id: str | int) -> dict[str, Any]:
        try:
            self._signed_request(
                self.client.futures_cancel_algo_order,
                symbol=symbol,
                algoId=int(algo_id),
            )
            return {"success": True}
        except Exception as exc:
            return self._error_result(exc, "cancelar stop")

    def get_open_algo_orders(self, symbol: str) -> dict[str, Any]:
        try:
            orders = self._signed_request(
                self.client.futures_get_open_algo_orders, symbol=symbol
            )
            return {"success": True, "orders": orders}
        except Exception as exc:
            return self._error_result(exc, "consultar stops abertos")

    def get_position(self, symbol: str) -> dict[str, Any]:
        try:
            positions = self._signed_request(
                self.client.futures_position_information, symbol=symbol
            )
            for item in positions:
                if item.get("symbol") == symbol:
                    return {"success": True, "data": item}
            return {"success": False, "message": f"Posição de {symbol} não encontrada."}
        except Exception as exc:
            return self._error_result(exc, "consultar posição")

    @staticmethod
    def parse_order_fill(
        order: dict[str, Any], base_asset: str = "", quote_asset: str = "USDT"
    ) -> dict[str, Any]:
        """Extrai quantidade, preço médio e comissão em USDT da resposta.

        Dinheiro em Decimal (Lote 9 — Decisão 4): o texto que a Binance
        devolve (ex.: ``"50000.00"``) vira Decimal direto, sem passar
        por float. A quantidade executada continua float.
        """
        executed_qty = float(order.get("executedQty", 0) or 0)
        avg_price = to_money(order.get("avgPrice", 0) or 0)
        if avg_price <= 0 and executed_qty > 0:
            cum_quote = to_money(order.get("cumQuote", 0) or 0)
            if cum_quote > 0:
                avg_price = cum_quote / to_money(executed_qty)
        fee_quote = ZERO
        base_commission = ZERO
        for fill in order.get("fills", []) or []:
            commission = to_money(fill.get("commission", 0) or 0)
            asset = str(fill.get("commissionAsset", ""))
            if asset == quote_asset:
                fee_quote += commission
            elif base_asset and asset == base_asset:
                base_commission += commission
        if base_commission and avg_price > 0:
            fee_quote += base_commission * avg_price
        return {
            "order_id": str(order.get("orderId", "")),
            "client_order_id": str(order.get("clientOrderId", "")),
            "executed_qty": executed_qty,
            "avg_price": avg_price,
            "quote_qty": to_money(order.get("cumQuote", 0) or 0),
            "fee_quote": fee_quote,
            "base_commission": base_commission,
            "transact_time": order.get("updateTime") or order.get("time"),
            "status": order.get("status", ""),
        }
