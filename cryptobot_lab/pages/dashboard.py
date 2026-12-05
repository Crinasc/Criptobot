"""Página Dashboard (Visão geral) - Nexbot."""

from datetime import datetime, timedelta, timezone

import streamlit as st

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import remaining_entry_cost
from cryptobot_lab.account_analytics import (
    holdings_from_snapshot,
    prices_from_snapshot,
    realized_series,
    summarize,
)
from cryptobot_lab.auto_sync import cache_age_seconds, preferred_snapshot, validated_accounts
from cryptobot_lab.engine_manager import running_engine
from cryptobot_lab.theme import (
    chart_container,
    empty_state,
    metrics_row,
    page_title,
    section_header,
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


def _qty(value: float) -> str:
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return text or "0"


def _prices_for_positions(database: Database, snapshot: dict | None) -> dict[str, float]:
    """Preço de mercado por símbolo: snapshot da Binance e motor local."""
    prices = prices_from_snapshot(snapshot) if snapshot else {}
    engine = running_engine(database)
    if engine is not None:
        prices.update(getattr(engine, "current_prices", {}) or {})
    return prices


def _render_open_positions(
    positions: list, prices: dict[str, float], database: Database
) -> None:
    """Cartão de cada operação aberta, com resultado líquido das taxas pagas."""
    section_header(
        "Posições abertas",
        "Operações que o robô está gerenciando agora (preço e stop em tempo real)",
    )
    for position in positions:
        mark = prices.get(position.symbol) or float(position.current_price or 0.0)
        if mark <= 0:
            mark = float(position.avg_entry_price)
        quantity = float(position.quantity)
        if position.side == "long":
            gross = (mark - position.avg_entry_price) * quantity
        else:
            gross = (position.avg_entry_price - mark) * quantity
        open_entry_cost = remaining_entry_cost(
            position, database.get_trades_for_position(position.id)
        )
        net = float(position.realized_pnl) + gross - open_entry_cost
        stop = float(position.stop_price)
        if stop > 0:
            distance = (
                (mark - stop) / mark * 100
                if position.side == "long"
                else (stop - mark) / mark * 100
            )
            stop_text = f"{_brl(stop)}  ({distance:.2f}% de folga)"
        else:
            stop_text = "SEM STOP"

        with st.container(border=True):
            head, price_col, stop_col, result_col = st.columns([2.2, 1, 1.3, 1.3])
            with head:
                side = "Comprado" if position.side == "long" else "Vendido"
                st.markdown(f"**{position.strategy_id}** · {position.symbol} · {side}")
                st.caption(
                    f"{_qty(quantity)} {position.symbol.replace('USDT', '')} · "
                    f"entrada {_brl(position.avg_entry_price)} USDT"
                )
            price_col.metric("Preço atual", f"{_brl(mark)} USDT")
            stop_col.metric("Stop", stop_text)
            result_col.metric("Resultado líquido", f"{_signed_brl(net)} USDT")
            if stop <= 0:
                st.error(
                    "Esta posição está sem stop loss. O motor não abre novas "
                    "operações nesse estado; feche-a manualmente."
                )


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

    @st.fragment(run_every=15)
    def _dashboard_body() -> None:
        settings_now = database.load_settings()
        if settings_now.binance_environment == "demo":
            connected = bool(
                settings_now.binance_connected and settings_now.binance_api_key
            )
        else:
            connected = bool(
                settings_now.binance_testnet_connected
                and settings_now.binance_testnet_api_key
            )

        wallet = database.load_wallet()
        strategies_list = database.load_strategies()
        active_strategies = [item for item in strategies_list if item.enabled]
        trades = database.get_all_trades(limit=2000)
        snapshot = preferred_snapshot(settings_now, database=database)
        has_account = bool(validated_accounts(settings_now))
        open_positions = [
            position
            for position in database.get_all_positions()
            if position.status == "open"
        ]
        position_prices = _prices_for_positions(database, snapshot)
        position_value = sum(
            float(position.quantity)
            * (
                position_prices.get(position.symbol)
                or float(position.current_price or 0.0)
                or float(position.avg_entry_price)
            )
            for position in open_positions
        )

        if not snapshot and not connected and not active_strategies and not trades:
            empty_state(
                "🔌",
                "Conta ainda não conectada",
                "Conecte suas chaves da Binance Demo ou ative uma estratégia para acompanhar "
                "o mercado e o desempenho do robô.",
                "Abra Configurações e salve suas chaves API",
            )
            return

        if snapshot:
            environment = str(snapshot.get("environment", settings_now.binance_environment))
            account_label = "Demo" if environment == "demo" else "Testnet"
            st.caption(
                f"Conta {account_label} (Spot): saldo, ordens e resultado sincronizados "
                "automaticamente com a Binance. A carteira principal da Binance pode "
                "somar Funding/Earn; aqui é só a conta Spot."
            )
            total_balance = float(snapshot.get("total_usdt", 0.0) or 0.0)
            locked_usdt = sum(
                float(item.get("locked", 0.0) or 0.0)
                * float(item.get("price_usdt", 0.0) or 0.0)
                for item in snapshot.get("balances", {}).values()
            )
            # Disponível é o que não está travado em ordem. Cripto livre não é
            # operação em andamento: a Binance só mostra ordem aberta quando há saldo bloqueado.
            available_usdt = float(snapshot.get("cash_usdt", 0.0) or 0.0)
            capital_in_operation = locked_usdt + position_value
            pct_operation = (
                (capital_in_operation / total_balance * 100) if total_balance > 0 else 0.0
            )
            free_crypto = max(
                0.0,
                total_balance - float(snapshot.get("cash_usdt", 0.0) or 0.0) - locked_usdt,
            )
            if capital_in_operation < 0.01 and free_crypto >= 0.01:
                st.caption(
                    f"Nenhuma ordem aberta. {_brl(free_crypto)} USDT em cripto livre "
                    "já estão no saldo total, não em operação."
                )

            holdings = holdings_from_snapshot(snapshot)
            result = summarize(
                trades,
                prices=prices_from_snapshot(snapshot),
                environment=environment,
                holdings=holdings,
            )
            series = realized_series(trades, environment=environment, holdings=holdings)
            total_profit = result["total"]
            today_profit = result["realized_today"]
            base_capital = total_balance - total_profit
            total_profit_pct = (
                (total_profit / base_capital * 100) if base_capital > 0 else 0.0
            )
            today_profit_pct = (
                (today_profit / total_balance * 100) if total_balance > 0 else 0.0
            )

            unpriced = snapshot.get("unpriced_assets") or []
            if unpriced:
                names = ", ".join(str(item["asset"]) for item in unpriced[:6])
                st.caption(
                    f"Ativos sem cotação em USDT (não somados): {names}."
                )
        else:
            if has_account:
                st.warning(
                    "Não foi possível consultar o saldo da conta Binance agora. "
                    "Os números abaixo são da carteira simulada local, não da conta."
                )
            total_balance = wallet.total_equity or wallet.available_balance or 0.0
            available_usdt = wallet.available_balance
            capital_in_operation = (
                position_value if position_value > 0 else max(0.0, wallet.invested_capital)
            )
            pct_operation = (
                (capital_in_operation / total_balance * 100) if total_balance > 0 else 0.0
            )

            total_profit = wallet.realized_pnl + wallet.unrealized_pnl
            total_profit_pct = (
                (total_profit / wallet.initial_capital * 100)
                if wallet.initial_capital > 0
                else 0.0
            )

            today_profit = realized_pnl_today(database)
            today_profit_pct = (
                (today_profit / total_balance * 100) if total_balance > 0 else 0.0
            )
            series = realized_pnl_series(database)

        metrics_row(
            [
                {
                    "label": "Saldo total (Spot)",
                    "value": _brl(total_balance),
                    "currency": "USDT",
                    "sub_value": f"Disponível (stablecoins): {_brl(available_usdt)} USDT",
                },
                {
                    "label": "Capital em operação",
                    "value": _brl(capital_in_operation),
                    "currency": "USDT",
                    "sub_value": (
                        "Nenhuma posição aberta"
                        if capital_in_operation < 0.01
                        else f"{len(open_positions)} posição(ões) · {_brl(pct_operation)}% do saldo"
                    ),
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

        if open_positions:
            _render_open_positions(open_positions, position_prices, database)

        period = _period_from_query()
        period_days = {"7D": 7, "30D": 30, "90D": 90}.get(period)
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

        age = cache_age_seconds(database)
        if age is not None and age >= 5:
            st.caption(f"Saldo atualizado há {int(age)}s (em segundo plano).")

    _dashboard_body()
