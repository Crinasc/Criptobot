"""Importação do histórico de ordens da Binance Futures para o banco local.

O motor grava apenas as ordens que ele próprio executa. Ordens feitas
manualmente (ou por versões antigas do app) existem só na conta Binance.
Este módulo busca essas ordens na API e as adiciona ao histórico local,
sem duplicar nada que já esteja registrado.

Cobre só USD-M Futures. Os fills usam ``exchange_order_id`` prefixado
com ``futures:`` (ex.: ``futures:demo:111``). Ordens antigas do Spot
(``demo:111``) continuam no histórico local como fatos passados, mas
não são mais importadas.

Trades importados são fatos da Binance, não decisões do robô: por isso
``strategy_id`` é sempre ``"binance"`` e ``position_id`` é 0 — não há
estratégia nem motivo local a atribuir a eles.
"""

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from cryptobot_lab.data.database import Database, Trade
from cryptobot_lab.exchange.futures_client import BinanceFuturesClient
from cryptobot_lab.money import ZERO, to_money

# Pares consultados mesmo quando o ativo não está mais na carteira,
# para recuperar ordens antigas que já foram fechadas.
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


def validated_accounts(settings) -> list[str]:
    """Ambientes (demo/testnet) com Futures validado por um teste de conexão.

    Versão única (antes havia uma cópia em ``auto_sync``): no Demo vale a
    chave do Demo (``binance_api_key``) ou uma chave Futures explícita; no
    Testnet só valem as chaves Futures próprias. A validação é uma só
    (``futures_connected`` + ``futures_last_checked_at``).
    """
    accounts = []
    if (
        settings.futures_connected
        and settings.futures_last_checked_at
        and (
            (settings.futures_api_key and settings.futures_api_secret)
            or (settings.binance_api_key and settings.binance_api_secret)
        )
    ):
        accounts.append("demo")
    if (
        settings.futures_connected
        and settings.futures_last_checked_at
        and settings.futures_api_key
        and settings.futures_api_secret
    ):
        accounts.append("testnet")
    return accounts


def _candidate_symbols(database: Database) -> list[str]:
    # Prioriza os pares configurados no robô (Lote 10 — Multi-moedas);
    # depois os pares das estratégias; depois completa com os pares
    # mais negociados.
    symbols: list[str] = []
    try:
        symbols.extend(database.load_settings().symbols)
    except Exception:
        pass
    symbols.extend(strategy.symbol.upper() for strategy in database.load_strategies())
    symbols.extend(COMMON_SYMBOLS)

    unique: list[str] = []
    for symbol in symbols:
        if symbol and symbol not in unique:
            unique.append(symbol)
    return unique[:MAX_SYMBOLS_PER_ACCOUNT]


def _to_futures_trade(order: dict[str, Any], environment: str) -> Trade:
    """Converte um fill Futures normalizado em Trade.

    ``is_entry`` usa o lado da posição, não só o lado da ordem (NF23): no
    Futures, comprar pode fechar um short e vender pode fechar um long.
    Entrada é BUY com positionSide LONG ou SELL com positionSide SHORT.
    Em One-way a Binance devolve positionSide ``"BOTH"`` (ou vazio): sem o
    lado da posição não há como distinguir abertura de fechamento, e aí
    cai-se para a regra simples (buy = entrada).
    """
    timestamp = int(order.get("time", 0) or 0)
    executed_at = ""
    if timestamp:
        executed_at = datetime.fromtimestamp(
            timestamp / 1000, tz=timezone.utc
        ).isoformat(timespec="seconds")
    side = str(order.get("side", "buy") or "buy").lower()
    fee = to_money(order.get("fee_quote", 0) or 0)
    order_id = str(order.get("order_id", ""))
    position_side = str(order.get("position_side", "") or "").upper()
    if position_side == "LONG":
        is_entry = side == "buy"
    elif position_side == "SHORT":
        is_entry = side == "sell"
    else:
        # "BOTH" (One-way) ou ausente: sem lado da posição, regra simples.
        is_entry = side == "buy"
    cost_breakdown: dict[str, Any] = {
        "mode": environment,
        "source": "binance",
        "product": "usdm_futures",
        "order_id": order_id,
        "quote_qty": to_money(order.get("quote_qty", 0) or 0),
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
        price=to_money(order.get("price", 0) or 0),
        fee=fee,
        spread_cost=ZERO,
        slippage_cost=ZERO,
        total_cost=fee,
        is_entry=is_entry,
        executed_at=executed_at,
        # Fato da Binance, sem estratégia/motivo local (ver docstring do módulo).
        strategy_id="binance",
        cost_breakdown=cost_breakdown,
        # Prefixo próprio: "futures:demo:111" é uma ordem diferente de "demo:111".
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
    environments: list[str] | None = None,
    futures_client_factory: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Importa as ordens preenchidas Futures das contas Binance configuradas.

    ``environments`` permite restringir quais contas sincronizar (ex.: só as
    validadas). Quando omitido, usa todas as contas com Futures validado.

    ``futures_client_factory`` injeta o cliente Futures. Sem ele, usa o
    cliente real, mas só quando o Futures foi validado
    (``settings.futures_connected``).

    Retorna um resumo com ``imported``, ``scanned``, ``accounts`` e ``message``.
    Nunca levanta exceção: falhas de rede/API são devolvidas em ``message``.
    """
    settings = database.load_settings()
    accounts = (
        environments if environments is not None else validated_accounts(settings)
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

    imported = 0
    scanned = 0
    errors: list[str] = []
    synced_accounts: list[str] = []
    symbols = _candidate_symbols(database)

    for environment in accounts:
        # Sem factory explícito e sem Futures validado, não há cliente
        # para tentar: pula a conta em vez de listá-la como sincronizada.
        if futures_client_factory is None and not settings.futures_connected:
            continue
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
        if fut_error:
            errors.append(fut_error)
        imported += fut_imported
        scanned += fut_scanned
        synced_accounts.append(
            f"{'Demo' if environment == 'demo' else 'Testnet'} ({fut_imported} nova(s))"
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
        "futures_imported": imported,
        "futures_scanned": scanned,
        "accounts": synced_accounts,
        "message": message,
    }
