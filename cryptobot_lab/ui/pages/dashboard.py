"""Página Dashboard (Visão geral) - Nexbot.

Dinheiro em Decimal (Lote 9 — Decisão 4): os valores exibidos vêm da
carteira e do P&L em Decimal; a formatação (``_brl``) aceita Decimal e
mostra 2 casas, como antes. Preços de mercado ao vivo chegam como
float do motor e viram Decimal na fronteira, com ``to_money``.
"""

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import streamlit as st

from cryptobot_lab.core.daily_loss import daily_loss_status
from cryptobot_lab.money import ZERO, to_money
from cryptobot_lab.data.database import Database, Settings
from cryptobot_lab.core.engine import remaining_entry_cost
from cryptobot_lab.exchange.auto_sync import cache_age_seconds, preferred_snapshot, validated_accounts
from cryptobot_lab.ui.engine_manager import running_engine
from cryptobot_lab.ui.theme import (
    chart_container,
    empty_state,
    metrics_row,
    page_title,
    section_header,
    transactions_card,
)
from cryptobot_lab.data.transaction_view import (
    DashboardCache,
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


def _brl(value, decimals: int = 2) -> str:
    """Formata um número no padrão brasileiro (aceita Decimal)."""
    return f"{to_money(value):,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _signed_brl(value) -> str:
    amount = to_money(value)
    signal = "+" if amount >= 0 else "−"
    return f"{signal}{_brl(abs(amount))}"


def _qty(value: float) -> str:
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return text or "0"


def _prices_for_positions(database: Database) -> dict[str, float]:
    """Preço de mercado por símbolo, do motor local."""
    prices: dict[str, float] = {}
    engine = running_engine(database)
    if engine is not None:
        prices.update(getattr(engine, "current_prices", {}) or {})
    return prices


def _render_symbols_status(
    database: Database, settings_now: Settings, open_positions: list, prices: dict[str, float]
) -> None:
    """Status por moeda (Lote 10 — Multi-moedas).

    Uma linha por moeda da lista configurada: preço atual, posição
    aberta (lado e entrada), pausa pós-stop ativa, ou sem posição. A
    pausa é por moeda: um stop em BTC não trava as outras.
    """
    section_header(
        "Moedas operadas",
        "Uma posição aberta por moeda; cada moeda tem seu próprio stop, trailing e pausa pós-stop",
    )
    now_ms = int(time.time() * 1000)
    current_candle_open = (now_ms // 300_000) * 300_000
    for symbol in settings_now.symbols:
        position = next(
            (item for item in open_positions if item.symbol == symbol), None
        )
        mark = prices.get(symbol)
        price_text = f"{_brl(mark)} USDT" if mark else "—"
        last_stop = database.get_last_stop_exit_ms(symbol)
        # A pausa trava o candle do stop e o seguinte, e libera no
        # terceiro (ver strategy._stop_pause_blocked).
        paused_until_ms = (last_stop + 2 * 300_000) if last_stop else 0
        paused = bool(last_stop) and current_candle_open < paused_until_ms
        if position is not None:
            side = "Comprado" if position.side == "long" else "Vendido"
            status = f"Posição aberta: {side} @ {_brl(position.avg_entry_price)}"
        elif paused:
            resume = datetime.fromtimestamp(
                paused_until_ms / 1000, tz=timezone.utc
            ).astimezone()
            status = (
                "Em pausa pós-stop: sem novas entradas até "
                f"{resume.strftime('%H:%M')}"
            )
        else:
            status = "Sem posição — operando"
        with st.container(border=True):
            symbol_col, price_col, status_col = st.columns([1, 1, 2])
            symbol_col.markdown(f"**{symbol}**")
            price_col.metric("Preço atual", price_text)
            status_col.markdown(status)


def _render_open_positions(
    positions: list, prices: dict[str, float], database: Database
) -> None:
    """Cartão de cada operação aberta, com resultado líquido das taxas pagas."""
    section_header(
        "Posições abertas",
        "Operações que o robô está gerenciando agora (preço e stop em tempo real)",
    )
    for position in positions:
        mark = to_money(prices.get(position.symbol) or position.current_price or 0)
        if mark <= 0:
            mark = to_money(position.avg_entry_price)
        quantity = to_money(position.quantity)
        if position.side == "long":
            gross = (mark - position.avg_entry_price) * quantity
        else:
            gross = (position.avg_entry_price - mark) * quantity
        open_entry_cost = remaining_entry_cost(
            position, database.get_trades_for_position(position.id)
        )
        net = to_money(position.realized_pnl) + gross - open_entry_cost
        stop = to_money(position.stop_price)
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
        # Cache deste refresh (15 s): as leituras do banco feitas aqui são
        # reutilizadas pelas funções abaixo; no próximo refresh tudo é
        # lido de novo, então a tela nunca mostra dado velho.
        cache = DashboardCache(database)
        settings_now = database.load_settings()
        if settings_now.binance_environment == "demo":
            connected = bool(
                settings_now.binance_connected and settings_now.binance_api_key
            )
        else:
            connected = bool(
                settings_now.futures_connected and settings_now.futures_api_key
            )

        wallet = database.load_wallet()
        strategies_list = database.load_strategies()
        active_strategies = [item for item in strategies_list if item.enabled]
        has_trades = database.count_trades() > 0
        snapshot = preferred_snapshot(settings_now, database=database)
        has_account = bool(validated_accounts(settings_now))
        open_positions = database.get_open_positions()
        position_prices = _prices_for_positions(database)
        position_value = sum(
            (
                to_money(position.quantity)
                * to_money(
                    position_prices.get(position.symbol)
                    or position.current_price
                    or position.avg_entry_price
                )
                for position in open_positions
            ),
            ZERO,
        )

        if not snapshot and not connected and not active_strategies and not has_trades:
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
                f"Conta {account_label} (Futures): saldo e posições sincronizados "
                "automaticamente com a Binance Futures."
            )
            total_balance = to_money(snapshot.get("total_usdt", 0) or 0)
            available_usdt = to_money(snapshot.get("available_usdt", 0) or 0)
            invested_usdt = to_money(snapshot.get("invested_usdt", 0) or 0)
            # Margem em uso (a 1x, igual ao valor das posições abertas).
            capital_in_operation = max(invested_usdt, position_value) if open_positions else invested_usdt
            pct_operation = (
                (capital_in_operation / total_balance * 100) if total_balance > 0 else 0.0
            )
            # O resultado vem da contabilidade local do motor (realizado +
            # aberto das posições que ele gerencia); o saldo total acima é
            # o patrimônio real da conta Futures na Binance.
            total_profit = wallet.realized_pnl + wallet.unrealized_pnl
            total_profit_pct = (
                (total_profit / wallet.initial_capital * 100)
                if wallet.initial_capital > 0
                else ZERO
            )
            today_profit = realized_pnl_today(database, cache=cache)
            today_profit_pct = (
                (today_profit / total_balance * 100) if total_balance > 0 else ZERO
            )
            series = realized_pnl_series(database, cache=cache)
        else:
            if has_account:
                st.warning(
                    "Não foi possível consultar o saldo da conta Binance agora. "
                    "Os números abaixo são da carteira simulada local, não da conta."
                )
            total_balance = wallet.total_equity or wallet.available_balance or ZERO
            available_usdt = wallet.available_balance
            capital_in_operation = (
                position_value if position_value > 0 else max(ZERO, wallet.invested_capital)
            )
            pct_operation = (
                (capital_in_operation / total_balance * 100) if total_balance > 0 else ZERO
            )

            total_profit = wallet.realized_pnl + wallet.unrealized_pnl
            total_profit_pct = (
                (total_profit / wallet.initial_capital * 100)
                if wallet.initial_capital > 0
                else ZERO
            )

            today_profit = realized_pnl_today(database, cache=cache)
            today_profit_pct = (
                (today_profit / total_balance * 100) if total_balance > 0 else ZERO
            )
            series = realized_pnl_series(database, cache=cache)

        metrics_row(
            [
                {
                    "label": "Saldo total (Futures)",
                    "value": _brl(total_balance),
                    "currency": "USDT",
                    "sub_value": f"Disponível: {_brl(available_usdt)} USDT",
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

        # Regra de perda do dia (só exibição — a regra em si não muda):
        # limite do dia, quanto já foi perdido e quanto falta, no dia UTC.
        # Usa os dados já lidos neste refresh; não relê o banco.
        daily = daily_loss_status(
            database,
            settings_now,
            wallet=wallet,
            trades=cache.trades(10000),
            positions=cache.positions(),
            entry_fee_totals=cache.entry_fee_totals(),
        )
        utc_today = datetime.now(timezone.utc)
        remaining = max(ZERO, daily.limit - daily.loss_today)
        with st.container(border=True):
            st.markdown("**Limite de perda do dia**")
            col_limit, col_loss, col_left, col_day = st.columns(4)
            col_limit.metric("Limite do dia", f"{_brl(daily.limit)} USDT")
            col_loss.metric("Perda hoje", f"{_brl(daily.loss_today)} USDT")
            col_left.metric("Ainda pode perder", f"{_brl(remaining)} USDT")
            col_day.metric(
                "Dia (UTC)", utc_today.strftime("%d/%m/%Y"),
            )
            if daily.hit:
                st.warning(
                    "Limite do dia atingido: sem novas entradas até o fim do dia "
                    "(UTC). Posições abertas continuam protegidas pelo stop."
                )
            else:
                st.caption(
                    "Se a perda do dia chegar ao limite, o robô para de abrir "
                    "novas operações até o fim do dia (UTC)."
                )

        if open_positions:
            _render_open_positions(open_positions, position_prices, database)

        _render_symbols_status(
            database, settings_now, open_positions, position_prices
        )

        period = _period_from_query()
        period_days = {"7D": 7, "30D": 30, "90D": 90}.get(period)
        if period_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=period_days)
            series = [point for point in series if point["time"] >= cutoff]

        if len(series) >= 2:
            chart_container(
                title="Resultado acumulado",
                unit="USDT",
                # O gráfico recebe float (exibição); a série guarda Decimal.
                values=[float(point["value"]) for point in series],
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
            load_transaction_rows(database, limit=6, cache=cache),
            date_label=f"Hoje, {today_label}",
            theme=theme,
            page=page,
        )

        age = cache_age_seconds(database)
        if age is not None and age >= 5:
            st.caption(f"Saldo atualizado há {int(age)}s (em segundo plano).")

    _dashboard_body()
