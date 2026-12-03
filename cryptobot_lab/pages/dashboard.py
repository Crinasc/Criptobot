"""Página Dashboard (Visão geral) - Nexbot."""

from datetime import datetime, timedelta, timezone

import streamlit as st

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.theme import (
    chart_container,
    empty_state,
    metrics_row,
    page_title,
    transactions_card,
)
from cryptobot_lab.transaction_view import (
    load_transaction_rows,
    realized_pnl_series,
    realized_pnl_today,
)

MONTHS_PT = {
    1: "jan",
    2: "fev",
    3: "mar",
    4: "abr",
    5: "mai",
    6: "jun",
    7: "jul",
    8: "ago",
    9: "set",
    10: "out",
    11: "nov",
    12: "dez",
}


def _brl(value: float, decimals: int = 2) -> str:
    """Formata um número no padrão brasileiro."""
    return f"{value:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _signed_brl(value: float) -> str:
    signal = "+" if value >= 0 else "−"
    return f"{signal}{_brl(abs(value))}"


def _period_from_query() -> str:
    period = st.query_params.get("period", "30D")
    if isinstance(period, list):
        period = period[0] if period else "30D"
    period = str(period)
    return period if period in ("7D", "30D", "90D", "Tudo") else "30D"


def _series_labels(points: list[dict], count: int = 5) -> list[str]:
    """Cinco datas reais distribuídas ao longo da série."""
    if not points:
        return []
    if len(points) <= count:
        selected = points
    else:
        selected = [
            points[round((len(points) - 1) * index / (count - 1))]
            for index in range(count)
        ]
    return [
        f"{point['time'].astimezone().day:02d} "
        f"{MONTHS_PT[point['time'].astimezone().month]}"
        for point in selected
    ]


def dashboard(
    settings: Settings,
    database: Database,
    theme: str = "light",
    page: str = "visao",
) -> None:
    """Dashboard principal (Visão geral)."""
    page_title("Visão geral")

    if settings.binance_environment == "demo":
        connected = bool(settings.binance_connected and settings.binance_api_key)
    else:
        connected = bool(settings.binance_testnet_connected and settings.binance_testnet_api_key)

    wallet = database.load_wallet()
    strategies_list = database.load_strategies()
    active_strategies = [item for item in strategies_list if item.enabled]
    trades = database.get_all_trades(limit=500)

    if not connected and not active_strategies and not trades:
        empty_state(
            "🔌",
            "Conta ainda não conectada",
            "Conecte suas chaves da Binance Demo ou ative uma estratégia para acompanhar "
            "o mercado e o desempenho do robô.",
            "Abra Configurações e salve suas chaves API",
        )
        return

    total_balance = wallet.total_equity or wallet.available_balance or 0.0
    available_usdt = wallet.available_balance
    capital_in_operation = max(0.0, wallet.invested_capital)
    pct_operation = (capital_in_operation / total_balance * 100) if total_balance > 0 else 0.0

    total_profit = wallet.realized_pnl + wallet.unrealized_pnl
    total_profit_pct = (
        (total_profit / wallet.initial_capital * 100) if wallet.initial_capital > 0 else 0.0
    )

    today_profit = realized_pnl_today(database)
    today_profit_pct = (today_profit / total_balance * 100) if total_balance > 0 else 0.0

    metrics_row(
        [
            {
                "label": "Saldo total",
                "value": _brl(total_balance),
                "currency": "USDT",
                "sub_value": f"Disponível: {_brl(available_usdt)} USDT",
            },
            {
                "label": "Capital em operação",
                "value": _brl(capital_in_operation),
                "currency": "USDT",
                "sub_value": f"{_brl(pct_operation)}% do saldo total",
            },
            {
                "label": "Lucro total",
                "value": _signed_brl(total_profit),
                "currency": "USDT",
                "sub_value": f"{_signed_brl(total_profit_pct)}% desde o início",
            },
            {
                "label": "Lucro hoje",
                "value": _signed_brl(today_profit),
                "currency": "USDT",
                "sub_value": f"{_signed_brl(today_profit_pct)}% no dia",
            },
        ]
    )

    period = _period_from_query()
    period_days = {"7D": 7, "30D": 30, "90D": 90}.get(period)

    series = realized_pnl_series(database)
    if period_days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=period_days)
        series = [point for point in series if point["time"] >= cutoff]

    if len(series) >= 2:
        chart_container(
            title="Resultado acumulado",
            unit="USDT",
            values=[point["value"] for point in series],
            dates=_series_labels(series),
            active_period=period,
            theme=theme,
            page=page,
        )
    else:
        st.info(
            "Ainda não há vendas registradas no período para montar o gráfico "
            "de resultado real."
        )

    now = datetime.now()
    today_label = f"{now.day:02d} {MONTHS_PT[now.month]}"
    transactions_card(
        load_transaction_rows(database, limit=6),
        date_label=f"Hoje, {today_label}",
        theme=theme,
        page=page,
    )
