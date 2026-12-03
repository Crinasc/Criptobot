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
    def __init__(self, settings: Settings, client_factory: Callable[..., Any] = Client):
        self.settings = settings
        self.client = None
        self._last_time_sync = 0.0
        if self.is_configured():
            if self.settings.binance_environment == "testnet":
                self.client = client_factory(
                    settings.binance_testnet_api_key.strip(),
                    settings.binance_testnet_api_secret.strip(),
                    {"timeout": 20},
                    testnet=True,
                    ping=False,
                )
            else:
                self.client = client_factory(
                    settings.binance_api_key.strip(),
                    settings.binance_api_secret.strip(),
                    {"timeout": 20},
                    demo=True,
                    ping=False,
                )
    def is_configured(self) -> bool:
        """Verifica se API Key e API Secret estão preenchidas para o ambiente ativo."""
        if self.settings.binance_environment == "testnet":
            return bool(self.settings.binance_testnet_api_key.strip() and self.settings.binance_testnet_api_secret.strip())
        return bool(self.settings.binance_api_key.strip() and self.settings.binance_api_secret.strip())

    def sync_time(self, force: bool = False) -> int:
        """Sincroniza o offset do relógio local com o servidor do Binance Demo."""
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
                "message": f"Falha de rede ao acessar o Binance Demo: {exc}",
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
            self._signed_request(self.client.get_account)
            return {"success": True, "message": "Conectado ao Binance Demo com sucesso."}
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
