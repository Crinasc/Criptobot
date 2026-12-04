"""Importação do histórico de ordens da Binance para o banco local.

O motor grava apenas as ordens que ele próprio executa. Ordens feitas
manualmente (ou por versões antigas do app) existem só na conta Binance.
Este módulo busca essas ordens na API e as adiciona ao histórico local,
sem duplicar nada que já esteja registrado.
"""

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Trade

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


def sync_binance_history(
    database: Database,
    client_factory: Callable[[Any], Any] | None = None,
    environments: list[str] | None = None,
) -> dict[str, Any]:
    """Importa as ordens preenchidas das contas Binance configuradas.

    ``environments`` permite restringir quais contas sincronizar (ex.: só as
    validadas). Quando omitido, usa todas as contas conectadas.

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
            "accounts": [],
            "message": "Nenhuma conta Binance conectada. Configure as chaves em Configurações.",
        }

    factory = client_factory or (
        lambda account_settings: BinanceClient(account_settings, timeout=8)
    )
    imported = 0
    scanned = 0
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
        for symbol in _candidate_symbols(database, balances=balances):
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

        imported += account_imported
        synced_accounts.append(
            f"{'Demo' if environment == 'demo' else 'Testnet'} ({account_imported} nova(s))"
        )

    if not synced_accounts and errors:
        return {
            "success": False,
            "imported": 0,
            "scanned": 0,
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
        "accounts": synced_accounts,
        "message": message,
    }
