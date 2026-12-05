"""Importação do histórico de ordens da Binance para o banco local.

O motor grava apenas as ordens que ele próprio executa. Ordens feitas
manualmente (ou por versões antigas do app) existem só na conta Binance.
Este módulo busca essas ordens na API e as adiciona ao histórico local,
sem duplicar nada que já esteja registrado.

Cobre Spot e USD-M Futures. Os fills de Futures usam
``exchange_order_id`` prefixado com ``futures:`` para não colidir com o
Spot (``demo:111`` e ``futures:demo:111`` são ordens diferentes).

Trades importados são fatos da Binance, não decisões do robô: por isso
``strategy_id`` é sempre ``"binance"`` e ``position_id`` é 0 — não há
estratégia nem motivo local a atribuir a eles.
"""

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Trade
from cryptobot_lab.futures_client import BinanceFuturesClient

# Pares consultados mesmo quando o ativo não está mais na carteira,
# para recuperar ordens antigas que já foram vendidas.
COMMON_SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "LTCUSDT",
)
MAX_SYMBOLS_PER_ACCOUNT = 10


def _configured_accounts(settings) -> list[str]:
    """Ambientes (demo/testnet) com chaves e conexão validada."""
    accounts = []
    if settings.binance_connected and settings.binance_api_key and settings.binance_api_secret:
        accounts.append("demo")
    if (
        settings.binance_testnet_connected
        and settings.binance_testnet_api_key
        and settings.binance_testnet_api_secret
    ):
        accounts.append("testnet")
    return accounts


def _candidate_symbols(
    database: Database,
    client: Any = None,
    balances: dict[str, Any] | None = None,
) -> list[str]:
    # Prioriza os pares das estratégias e os ativos que ainda estão na conta;
    # depois completa com os pares mais negociados.
    symbols = [strategy.symbol.upper() for strategy in database.load_strategies()]

    if balances is None and client is not None:
        balances = client.get_asset_balances()
    if balances and balances.get("success"):
        for asset in balances.get("data", {}):
            asset = str(asset).upper()
            if asset and asset != "USDT":
                symbols.append(f"{asset}USDT")

    symbols.extend(COMMON_SYMBOLS)

    unique: list[str] = []
    for symbol in symbols:
        if symbol and symbol not in unique:
            unique.append(symbol)
    return unique[:MAX_SYMBOLS_PER_ACCOUNT]


def _to_trade(order: dict[str, Any], environment: str) -> Trade:
    timestamp = int(order.get("time", 0) or 0)
    executed_at = ""
    if timestamp:
        executed_at = datetime.fromtimestamp(
            timestamp / 1000, tz=timezone.utc
        ).isoformat(timespec="seconds")
    side = str(order.get("side", "buy"))
    fee = float(order.get("fee_quote", 0.0) or 0.0)
    order_id = str(order.get("order_id", ""))
    return Trade(
        position_id=0,
        symbol=str(order.get("symbol", "")).upper(),
        side=side,
        quantity=float(order.get("quantity", 0.0) or 0.0),
        price=float(order.get("price", 0.0) or 0.0),
        fee=fee,
        spread_cost=0.0,
        slippage_cost=0.0,
        total_cost=fee,
        is_entry=side == "buy",
        executed_at=executed_at,
        # Fato da Binance, sem estratégia/motivo local (ver docstring do módulo).
        strategy_id="binance",
        cost_breakdown={
            "mode": environment,
            "source": "binance",
            "order_id": order_id,
            "quote_qty": float(order.get("quote_qty", 0.0) or 0.0),
            "is_maker": bool(order.get("is_maker", False)),
        },
        # Prefixa com o ambiente: IDs de ordens Demo e Testnet podem coincidir.
        exchange_order_id=f"{environment}:{order_id}" if order_id else "",
    )


def _to_futures_trade(order: dict[str, Any], environment: str) -> Trade:
    """Converte um fill Futures normalizado em Trade.

    ``is_entry`` usa o lado da posição, não só o lado da ordem (NF23): no
    Futures, comprar pode fechar um short e vender pode fechar um long.
    Entrada é BUY com positionSide LONG ou SELL com positionSide SHORT.
    Em One-way a Binance devolve positionSide ``"BOTH"`` (ou vazio): sem o
    lado da posição não há como distinguir abertura de fechamento, e aí
    cai-se para a regra do Spot (buy = entrada).
    """
    timestamp = int(order.get("time", 0) or 0)
    executed_at = ""
    if timestamp:
        executed_at = datetime.fromtimestamp(
            timestamp / 1000, tz=timezone.utc
        ).isoformat(timespec="seconds")
    side = str(order.get("side", "buy") or "buy").lower()
    fee = float(order.get("fee_quote", 0.0) or 0.0)
    order_id = str(order.get("order_id", ""))
    position_side = str(order.get("position_side", "") or "").upper()
    if position_side == "LONG":
        is_entry = side == "buy"
    elif position_side == "SHORT":
        is_entry = side == "sell"
    else:
        # "BOTH" (One-way) ou ausente: sem lado da posição, regra do Spot.
        is_entry = side == "buy"
    cost_breakdown: dict[str, Any] = {
        "mode": environment,
        "source": "binance",
        "product": "usdm_futures",
        "order_id": order_id,
        "quote_qty": float(order.get("quote_qty", 0.0) or 0.0),
        "is_maker": bool(order.get("is_maker", False)),
        "position_side": position_side,
    }
    # Comissão fora de USDT não é convertida (não se inventa conversão):
    # registra-se o valor bruto para conferência.
    commission_asset = str(order.get("commission_asset", "") or "")
    commission = float(order.get("commission", 0.0) or 0.0)
    if commission_asset and commission_asset != "USDT" and commission:
        cost_breakdown["commission"] = commission
        cost_breakdown["commission_asset"] = commission_asset
    return Trade(
        position_id=0,
        symbol=str(order.get("symbol", "")).upper(),
        side=side,
        quantity=float(order.get("quantity", 0.0) or 0.0),
        price=float(order.get("price", 0.0) or 0.0),
        fee=fee,
        spread_cost=0.0,
        slippage_cost=0.0,
        total_cost=fee,
        is_entry=is_entry,
        executed_at=executed_at,
        # Fato da Binance, sem estratégia/motivo local (ver docstring do módulo).
        strategy_id="binance",
        cost_breakdown=cost_breakdown,
        # Prefixo próprio: não colide com o Spot de mesmo order_id/ambiente.
        exchange_order_id=f"futures:{environment}:{order_id}" if order_id else "",
    )


def _sync_futures_account(
    database: Database,
    settings: Any,
    environment: str,
    symbols: list[str],
    futures_client_factory: Callable[[Any], Any] | None,
) -> tuple[int, int, str | None]:
    """Importa os fills Futures de um ambiente.

    Retorna ``(imported, scanned, error)``. Sem factory explícito, só tenta
    quando o Futures foi validado (``settings.futures_connected``): sem isso
    a chave pode nem ter permissão de Futures. Com factory explícito, tenta
    sempre — é o que os testes usam para injetar um cliente falso.
    Falha aqui nunca levanta exceção: devolve o erro para o chamador.
    """
    if futures_client_factory is None and not settings.futures_connected:
        return 0, 0, None
    factory = futures_client_factory or (
        lambda account_settings: BinanceFuturesClient(account_settings, timeout=8)
    )
    try:
        client = factory(replace(settings, binance_environment=environment))
    except Exception as exc:  # pragma: no cover - depende de rede/SDK
        return 0, 0, f"futures:{environment}: {exc}"
    if not client.is_configured():
        return 0, 0, None

    imported = 0
    scanned = 0
    for symbol in symbols:
        try:
            result = client.get_trade_history(symbol)
        except Exception:  # pragma: no cover - depende de rede/SDK
            continue
        if not result.get("success"):
            # Par inexistente na conta/ambiente: apenas ignora.
            continue
        orders = result.get("data", [])
        scanned += len(orders)
        if not orders:
            continue
        trades = [_to_futures_trade(order, environment) for order in orders]
        imported += database.import_exchange_trades(trades)
    return imported, scanned, None


def sync_binance_history(
    database: Database,
    client_factory: Callable[[Any], Any] | None = None,
    environments: list[str] | None = None,
    futures_client_factory: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Importa as ordens preenchidas das contas Binance configuradas.

    ``environments`` permite restringir quais contas sincronizar (ex.: só as
    validadas). Quando omitido, usa todas as contas conectadas.

    ``futures_client_factory`` injeta o cliente Futures (mesmo padrão do
    ``client_factory`` do Spot). Sem ele, usa o cliente real, mas só quando
    o Futures foi validado (``settings.futures_connected``).

    Retorna um resumo com ``imported``, ``scanned``, ``accounts`` e ``message``.
    Nunca levanta exceção: falhas de rede/API são devolvidas em ``message``.
    """
    settings = database.load_settings()
    accounts = (
        environments if environments is not None else _configured_accounts(settings)
    )
    if not accounts:
        return {
            "success": False,
            "imported": 0,
            "scanned": 0,
            "futures_imported": 0,
            "futures_scanned": 0,
            "accounts": [],
            "message": "Nenhuma conta Binance conectada. Configure as chaves em Configurações.",
        }

    factory = client_factory or (
        lambda account_settings: BinanceClient(account_settings, timeout=8)
    )
    imported = 0
    scanned = 0
    futures_imported = 0
    futures_scanned = 0
    errors: list[str] = []
    synced_accounts: list[str] = []

    for environment in accounts:
        account_settings = replace(settings, binance_environment=environment)
        try:
            client = factory(account_settings)
        except Exception as exc:  # pragma: no cover - depende de rede/SDK
            errors.append(f"{environment}: {exc}")
            continue
        if not client.is_configured():
            continue

        # Consulta os saldos primeiro: se a conta estiver inacessível (rede ou
        # permissão), não adianta tentar todos os pares e esperar timeouts.
        balances = client.get_asset_balances()
        if not balances.get("success"):
            errors.append(f"{environment}: {balances.get('message', 'sem acesso à conta')}")
            continue

        account_imported = 0
        symbols = _candidate_symbols(database, balances=balances)
        for symbol in symbols:
            result = client.get_trade_history(symbol)
            if not result.get("success"):
                # Par inexistente na conta/ambiente: apenas ignora.
                continue
            orders = result.get("data", [])
            scanned += len(orders)
            if not orders:
                continue
            trades = [_to_trade(order, environment) for order in orders]
            account_imported += database.import_exchange_trades(trades)

        # Futures: usa os mesmos símbolos candidatos. Falha aqui não impede
        # o Spot já importado acima; o erro só vai para o resumo.
        try:
            fut_imported, fut_scanned, fut_error = _sync_futures_account(
                database, settings, environment, symbols, futures_client_factory
            )
        except Exception as exc:  # pragma: no cover - defesa
            fut_imported, fut_scanned, fut_error = (
                0,
                0,
                f"futures:{environment}: {exc}",
            )
        futures_imported += fut_imported
        futures_scanned += fut_scanned
        scanned += fut_scanned
        if fut_error:
            errors.append(fut_error)
        account_imported += fut_imported

        imported += account_imported
        synced_accounts.append(
            f"{'Demo' if environment == 'demo' else 'Testnet'} ({account_imported} nova(s))"
        )

    if not synced_accounts and errors:
        return {
            "success": False,
            "imported": 0,
            "scanned": 0,
            "futures_imported": 0,
            "futures_scanned": 0,
            "accounts": [],
            "message": "Falha ao sincronizar: " + "; ".join(errors),
        }

    message = (
        f"{imported} ordem(ns) nova(s) importada(s) de {scanned} verificada(s)."
        if imported
        else f"Nenhuma ordem nova. {scanned} ordem(ns) já estavam no histórico."
    )
    return {
        "success": True,
        "imported": imported,
        "scanned": scanned,
        "futures_imported": futures_imported,
        "futures_scanned": futures_scanned,
        "accounts": synced_accounts,
        "message": message,
    }
