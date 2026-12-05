"""Cliente para conexão e consulta na Binance (Testnet e Demo)."""

import time
from typing import Any, Callable

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException

from cryptobot_lab.database import Settings


# A Binance aceita no máximo 60000 ms para tolerar oscilações do relógio local.
RECV_WINDOW_MS = 60000
TIME_SYNC_INTERVAL_S = 60


class BinanceClient:
    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[..., Any] = Client,
        timeout: int = 20,
    ):
        self.settings = settings
        self.client = None
        self._last_time_sync = 0.0
        if self.is_configured():
            if self.settings.binance_environment == "testnet":
                self.client = client_factory(
                    settings.binance_testnet_api_key.strip(),
                    settings.binance_testnet_api_secret.strip(),
                    {"timeout": timeout},
                    testnet=True,
                    ping=False,
                )
            else:
                self.client = client_factory(
                    settings.binance_api_key.strip(),
                    settings.binance_api_secret.strip(),
                    {"timeout": timeout},
                    demo=True,
                    ping=False,
                )
    def is_configured(self) -> bool:
        """Verifica se API Key e API Secret estão preenchidas para o ambiente ativo."""
        if self.settings.binance_environment == "testnet":
            return bool(self.settings.binance_testnet_api_key.strip() and self.settings.binance_testnet_api_secret.strip())
        return bool(self.settings.binance_api_key.strip() and self.settings.binance_api_secret.strip())

    def sync_time(self, force: bool = False) -> int:
        """Sincroniza o offset do relógio local com o servidor Binance ativo."""
        if self.client is None:
            return 0

        now = time.monotonic()
        if not force and self._last_time_sync and (now - self._last_time_sync) < TIME_SYNC_INTERVAL_S:
            return self.client.timestamp_offset

        try:
            started = time.time() * 1000
            server_time = self.client.get_server_time()["serverTime"]
            finished = time.time() * 1000
            local_time = (started + finished) / 2
            self.client.timestamp_offset = int(round(server_time - local_time))
            self._last_time_sync = now
        except Exception:
            pass

        return self.client.timestamp_offset

    def _signed_request(self, func: Callable[..., Any], **kwargs: Any) -> Any:
        """Executa chamada assinada com sincronização de relógio e 1 tentativa extra em caso de erro -1021."""
        self.sync_time()
        try:
            return func(recvWindow=RECV_WINDOW_MS, **kwargs)
        except BinanceAPIException as exc:
            if exc.code != -1021:
                raise
            self.sync_time(force=True)
            return func(recvWindow=RECV_WINDOW_MS, **kwargs)

    @staticmethod
    def _error_result(exc: Exception, action: str) -> dict[str, Any]:
        """Padroniza erros de API, rede e exceções inesperadas em mensagens legíveis."""
        if isinstance(exc, BinanceAPIException):
            return {
                "success": False,
                "message": f"Erro da Binance: {exc.message}",
                "error_code": exc.code,
            }
        if isinstance(exc, BinanceRequestException):
            return {
                "success": False,
                "message": f"Falha de rede ao acessar a Binance: {exc}",
            }
        return {
            "success": False,
            "message": f"Erro inesperado ao {action}: {exc}",
        }

    def test_connection(self) -> dict[str, Any]:
        """Testa comunicação com o Binance Demo e valida as chaves via consulta à conta."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            self.client.ping()
            account = self._signed_request(self.client.get_account)
            can_trade = bool(account.get("canTrade", False))
            return {
                "success": True,
                "can_trade": can_trade,
                "message": (
                    "Conectado e com permissão de negociação."
                    if can_trade
                    else "Conectado para leitura; a chave não tem permissão de negociação."
                ),
            }
        except Exception as exc:
            return self._error_result(exc, "conectar")

    def get_dashboard_snapshot(self, assets: tuple[str, ...] = ("USDT", "BTC")) -> dict[str, Any]:
        """Consulta saldos das moedas principais, permissão de trade e estatísticas 24h de BTC/USDT."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            account = self._signed_request(self.client.get_account)
            raw_balances = {item["asset"]: item for item in account.get("balances", [])}
            balances: dict[str, dict[str, float]] = {}
            for asset in assets:
                entry = raw_balances.get(asset, {})
                free = float(entry.get("free", 0.0))
                locked = float(entry.get("locked", 0.0))
                balances[asset] = {
                    "free": free,
                    "locked": locked,
                    "total": free + locked,
                }

            ticker_24h: dict[str, float] | None = None
            btc_price: float | None = None
            try:
                ticker = self.client.get_ticker(symbol="BTCUSDT")
                btc_price = float(ticker["lastPrice"])
                ticker_24h = {
                    "last_price": btc_price,
                    "change_percent": float(ticker["priceChangePercent"]),
                    "high_24h": float(ticker["highPrice"]),
                    "low_24h": float(ticker["lowPrice"]),
                    "volume_24h": float(ticker["volume"]),
                }
            except Exception:
                ticker_24h = None
                btc_price = None

            return {
                "success": True,
                "data": {
                    "can_trade": bool(account.get("canTrade", False)),
                    "balances": balances,
                    "btc_usdt_price": btc_price,
                    "ticker_24h": ticker_24h,
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar saldo")

    def get_account_commission(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        """Consulta comissão da conta para um símbolo (maker/taker, desconto BNB)."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            result = self._signed_request(self.client.get_account_commission, symbol=symbol)
            # Binance retorna: {"symbol": "BTCUSDT", "standardCommission": {"maker": "0.00100000", "taker": "0.00100000", "buyer": "0.00100000", "seller": "0.00100000"}, "taxCommission": {...}, "discount": {"enabledForAccount": true, "enabledForSymbol": true, "discountAsset": "BNB", "discount": "0.25000000"}}
            standard = result.get("standardCommission", {})
            discount = result.get("discount", {})
            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "maker_commission": float(standard.get("maker", "0")),
                    "taker_commission": float(standard.get("taker", "0")),
                    "buyer_commission": float(standard.get("buyer", "0")),
                    "seller_commission": float(standard.get("seller", "0")),
                    "discount_enabled_account": discount.get("enabledForAccount", False),
                    "discount_enabled_symbol": discount.get("enabledForSymbol", False),
                    "discount_asset": discount.get("discountAsset", ""),
                    "discount_rate": float(discount.get("discount", "0")),
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar comissão")

    def get_book_ticker(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        """Consulta melhor bid/ask do livro de ofertas (spread)."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            result = self.client.get_orderbook_ticker(symbol=symbol)
            # Retorna: {"symbol": "BTCUSDT", "bidPrice": "50000.00", "bidQty": "1.5", "askPrice": "50001.00", "askQty": "2.0"}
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
            return self._error_result(exc, "consultar book ticker")

    def get_depth(self, symbol: str = "BTCUSDT", limit: int = 100) -> dict[str, Any]:
        """Consulta profundidade do livro de ofertas para estimar slippage."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            result = self.client.get_order_book(symbol=symbol, limit=limit)
            # Retorna: {"lastUpdateId": 123, "bids": [["50000.00", "1.5"], ...], "asks": [["50001.00", "2.0"], ...]}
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
            return self._error_result(exc, "consultar profundidade")

    # ==================== CONTA E ORDENS (EXECUÇÃO REAL NA DEMO) ====================
    def get_balances(self, assets: tuple[str, ...] = ("USDT", "BTC")) -> dict[str, Any]:
        """Consulta saldos livres/bloqueados das moedas informadas."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            account = self._signed_request(self.client.get_account)
            raw = {item["asset"]: item for item in account.get("balances", [])}
            balances: dict[str, dict[str, float]] = {}
            for asset in assets:
                entry = raw.get(asset, {})
                free = float(entry.get("free", 0.0))
                locked = float(entry.get("locked", 0.0))
                balances[asset] = {
                    "free": free,
                    "locked": locked,
                    "total": free + locked,
                }
            return {"success": True, "data": balances}
        except Exception as exc:
            return self._error_result(exc, "consultar saldos")

    def get_asset_balances(self) -> dict[str, Any]:
        """Retorna apenas os ativos com saldo (livre + bloqueado) maior que zero."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            account = self._signed_request(self.client.get_account)
            balances: dict[str, float] = {}
            for item in account.get("balances", []):
                total = float(item.get("free", 0.0)) + float(item.get("locked", 0.0))
                if total > 0:
                    balances[item["asset"]] = total
            return {"success": True, "data": balances}
        except Exception as exc:
            return self._error_result(exc, "consultar ativos")

    _STABLECOINS = {
        "USDT",
        "USDC",
        "BUSD",
        "FDUSD",
        "TUSD",
        "DAI",
        "USDP",
        "USD",
    }

    # Moedas usadas como intermediárias quando o ativo não tem par direto em
    # USDT (ex.: fiat cotada como USDTBRL ou cripto cotada como BTCJPY).
    _CONVERSION_QUOTES = ("USDC", "FDUSD", "TUSD", "BUSD", "BTC", "ETH", "BNB")

    def _price_in_usdt(
        self,
        asset: str,
        price_map: dict[str, float],
        depth: int = 0,
    ) -> float:
        """Preço de um ativo em USDT, tentando pares diretos e inversos.

        Muitos saldos (principalmente fiat e ativos exóticos) não têm par
        ``ATIVOUSDT``; nesses casos a Binance negocia ``USDTATIVO`` ou o ativo
        contra BTC/outra stablecoin. Sem essa conversão o ativo seria somado
        como zero e o total ficaria menor que o da conta.
        """
        if asset in self._STABLECOINS:
            return 1.0
        if depth > 3:
            return 0.0

        direct = price_map.get(f"{asset}USDT")
        if direct:
            return direct

        # Fiat cotada ao contrário: USDTBRL = quantos BRL valem 1 USDT.
        inverse = price_map.get(f"USDT{asset}")
        if inverse:
            return 1.0 / inverse

        for quote in self._CONVERSION_QUOTES:
            if quote == asset:
                continue
            quote_price = self._price_in_usdt(quote, price_map, depth + 1)
            if quote_price <= 0:
                continue
            direct_quote = price_map.get(f"{asset}{quote}")
            if direct_quote:
                return direct_quote * quote_price
            inverse_quote = price_map.get(f"{quote}{asset}")
            if inverse_quote:
                return quote_price / inverse_quote
        return 0.0

    def get_account_overview(self) -> dict[str, Any]:
        """Saldo real da conta, já valorizado em USDT.

        Consulta os saldos livres/bloqueados e a tabela de preços da Binance em
        uma única chamada. Retorna ``total_usdt``, ``available_usdt`` (parcela
        livre), ``cash_usdt`` (stablecoins livres) e ``invested_usdt`` (ativos
        que não são stablecoin). Ativos sem nenhuma cotação são devolvidos em
        ``unpriced_assets`` para não sumirem silenciosamente.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            account = self._signed_request(self.client.get_account)
        except Exception as exc:
            return self._error_result(exc, "consultar saldo da conta")

        price_map: dict[str, float] = {}
        try:
            for item in self.client.get_all_tickers():
                symbol = str(item.get("symbol", ""))
                if symbol:
                    price_map[symbol] = float(item.get("price", 0.0) or 0.0)
        except Exception:
            # Sem a tabela de preços, ainda mostramos ao menos as stablecoins.
            price_map = {}

        balances: dict[str, dict[str, float]] = {}
        unpriced_assets: list[dict[str, Any]] = []
        total_usdt = 0.0
        available_usdt = 0.0
        invested_usdt = 0.0
        cash_usdt = 0.0

        for item in account.get("balances", []):
            asset = str(item.get("asset", "")).upper()
            free = float(item.get("free", 0.0) or 0.0)
            locked = float(item.get("locked", 0.0) or 0.0)
            quantity = free + locked
            if not asset or quantity <= 0:
                continue

            price_usdt = self._price_in_usdt(asset, price_map)
            value_usdt = quantity * price_usdt
            total_usdt += value_usdt
            available_usdt += free * price_usdt
            if asset in self._STABLECOINS:
                cash_usdt += free * price_usdt
            else:
                invested_usdt += value_usdt

            if price_usdt <= 0:
                unpriced_assets.append({"asset": asset, "quantity": quantity})

            balances[asset] = {
                "free": free,
                "locked": locked,
                "total": quantity,
                "price_usdt": price_usdt,
                "value_usdt": value_usdt,
            }

        return {
            "success": True,
            "data": {
                "balances": balances,
                "unpriced_assets": unpriced_assets,
                "total_usdt": round(total_usdt, 8),
                "available_usdt": round(available_usdt, 8),
                "cash_usdt": round(cash_usdt, 8),
                "invested_usdt": round(invested_usdt, 8),
            },
        }

    def get_trade_history(self, symbol: str, limit: int = 1000) -> dict[str, Any]:
        """Consulta execuções (fills) da conta e agrupa por ordem.

        Cada item retornado representa uma ordem preenchida, com quantidade,
        preço médio e taxa total convertida para o ativo de cotação.
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            fills = self._signed_request(
                self.client.get_my_trades, symbol=symbol, limit=limit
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
                order_id = str(fill.get("orderId") or fill.get("id") or "")
                if not order_id:
                    continue
                price = float(fill.get("price", 0) or 0)
                quantity = float(fill.get("qty", 0) or 0)
                quote_qty = float(fill.get("quoteQty", 0) or 0)
                commission = float(fill.get("commission", 0) or 0)
                commission_asset = str(fill.get("commissionAsset", ""))
                timestamp = int(fill.get("time", 0) or 0)

                fee_quote = 0.0
                if commission_asset == quote_asset:
                    fee_quote = commission
                elif commission_asset == base_asset:
                    fee_quote = commission * price

                order = orders.get(order_id)
                if order is None:
                    order = {
                        "order_id": order_id,
                        "symbol": symbol.upper(),
                        "side": "buy" if fill.get("isBuyer") else "sell",
                        "quantity": 0.0,
                        "quote_qty": 0.0,
                        "fee_quote": 0.0,
                        "time": timestamp,
                        "is_maker": bool(fill.get("isMaker", False)),
                    }
                    orders[order_id] = order

                order["quantity"] += quantity
                order["quote_qty"] += quote_qty
                order["fee_quote"] += fee_quote
                order["time"] = max(order["time"], timestamp)
        except (TypeError, ValueError) as exc:
            return self._error_result(exc, "interpretar histórico de ordens")

        result = []
        for order in orders.values():
            if order["quantity"] <= 0:
                continue
            order["price"] = order["quote_qty"] / order["quantity"]
            result.append(order)
        result.sort(key=lambda item: item["time"])
        return {"success": True, "data": result}

    def get_symbol_filters(self, symbol: str = "BTCUSDT") -> dict[str, Any]:
        """Retorna step size, quantidade mínima e notional mínimo do par."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}

        try:
            info = self.client.get_symbol_info(symbol)
            if not info:
                return {"success": False, "message": f"Par {symbol} não encontrado."}

            filters = {item["filterType"]: item for item in info.get("filters", [])}
            lot = filters.get("LOT_SIZE", {})
            market_lot = filters.get("MARKET_LOT_SIZE") or lot
            notional = filters.get("NOTIONAL", filters.get("MIN_NOTIONAL", {}))
            step_size = float(lot.get("stepSize", "0.00000001") or 0)
            market_step_size = float(
                market_lot.get("stepSize", "0.00000001") or 0
            )
            if market_step_size <= 0:
                market_step_size = step_size
            return {
                "success": True,
                "data": {
                    "symbol": symbol,
                    "status": info.get("status", ""),
                    "base_asset": info.get("baseAsset", ""),
                    "quote_asset": info.get("quoteAsset", ""),
                    "step_size": step_size,
                    "min_qty": float(lot.get("minQty", "0") or 0),
                    "market_step_size": market_step_size,
                    "market_min_qty": float(market_lot.get("minQty", "0") or 0),
                    "market_max_qty": float(market_lot.get("maxQty", "0") or 0),
                    "min_notional": float(notional.get("minNotional", "0") or 0),
                },
            }
        except Exception as exc:
            return self._error_result(exc, "consultar regras do par")

    def place_market_buy(
        self, symbol: str, quote_amount: float, new_client_order_id: str | None = None
    ) -> dict[str, Any]:
        """Envia uma ordem MARKET de compra gastando `quote_amount` (ex.: USDT)."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}
        if quote_amount <= 0:
            return {"success": False, "message": "Valor da ordem deve ser positivo."}

        try:
            params: dict[str, Any] = {
                "symbol": symbol,
                "side": "BUY",
                "type": "MARKET",
                "quoteOrderQty": f"{quote_amount:.8f}",
            }
            if new_client_order_id:
                params["newClientOrderId"] = new_client_order_id
            order = self._signed_request(self.client.create_order, **params)
            return {"success": True, "order": order}
        except Exception as exc:
            return self._error_result(exc, "enviar ordem de compra")

    def place_market_sell(
        self, symbol: str, quantity: float, new_client_order_id: str | None = None
    ) -> dict[str, Any]:
        """Envia uma ordem MARKET de venda da quantidade informada do ativo base."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}
        if quantity <= 0:
            return {"success": False, "message": "Quantidade da ordem deve ser positiva."}

        try:
            params: dict[str, Any] = {
                "symbol": symbol,
                "side": "SELL",
                "type": "MARKET",
                "quantity": f"{quantity:.8f}",
            }
            if new_client_order_id:
                params["newClientOrderId"] = new_client_order_id
            order = self._signed_request(self.client.create_order, **params)
            return {"success": True, "order": order}
        except Exception as exc:
            return self._error_result(exc, "enviar ordem de venda")

    def get_order(
        self,
        symbol: str,
        order_id: int | str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Consulta uma ordem por id (Binance) ou por clientOrderId.

        Ordem inexistente (-2013) retorna ``{"success": False,
        "not_found": True}`` em vez de levantar exceção, para que o motor
        possa distinguir "não executou" de "não encontrada".
        """
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}
        if order_id is None and not client_order_id:
            return {"success": False, "message": "Informe order_id ou client_order_id."}
        try:
            params: dict[str, Any] = {"symbol": symbol}
            if order_id is not None:
                params["orderId"] = order_id
            if client_order_id:
                params["origClientOrderId"] = client_order_id
            order = self._signed_request(self.client.get_order, **params)
            return {"success": True, "order": order}
        except BinanceAPIException as exc:
            if exc.code == -2013 or "Order does not exist" in str(exc.message):
                return {
                    "success": False,
                    "not_found": True,
                    "message": "Ordem não encontrada na Binance.",
                }
            return self._error_result(exc, "consultar ordem")
        except Exception as exc:
            return self._error_result(exc, "consultar ordem")

    def get_open_orders(self, symbol: str) -> dict[str, Any]:
        """Lista as ordens abertas do símbolo (para reconciliação leve)."""
        if not self.is_configured():
            return {"success": False, "message": "Chaves da API não configuradas."}
        try:
            orders = self._signed_request(self.client.get_open_orders, symbol=symbol)
            return {"success": True, "orders": orders}
        except Exception as exc:
            return self._error_result(exc, "consultar ordens abertas")

    @staticmethod
    def parse_order_fill(order: dict[str, Any], base_asset: str, quote_asset: str) -> dict[str, Any]:
        """Normaliza a resposta de uma ordem executada (quantidade, preço e taxas)."""
        executed_qty = float(order.get("executedQty", 0) or 0)
        quote_qty = float(order.get("cummulativeQuoteQty", 0) or 0)
        avg_price = quote_qty / executed_qty if executed_qty > 0 else 0.0

        base_commission = 0.0
        quote_commission = 0.0
        other_commission = 0.0
        for fill in order.get("fills", []) or []:
            commission = float(fill.get("commission", 0) or 0)
            asset = fill.get("commissionAsset", "")
            if asset == base_asset:
                base_commission += commission
            elif asset == quote_asset:
                quote_commission += commission
            else:
                other_commission += commission

        # Taxa total convertida para o ativo de cotação (USDT).
        fee_quote = quote_commission + base_commission * avg_price

        return {
            "order_id": order.get("orderId"),
            "client_order_id": order.get("clientOrderId", ""),
            "status": order.get("status", ""),
            "transact_time": order.get("transactTime"),
            "executed_qty": executed_qty,
            "quote_qty": quote_qty,
            "avg_price": avg_price,
            "base_commission": base_commission,
            "quote_commission": quote_commission,
            "other_commission": other_commission,
            "fee_quote": fee_quote,
            "net_base_qty": max(0.0, executed_qty - base_commission),
        }
