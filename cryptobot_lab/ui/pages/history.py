"""Página Histórico - Histórico de operações."""

from html import escape

import streamlit as st

from cryptobot_lab.data.database import Database
from cryptobot_lab.ui.theme import (
    empty_state,
    feature_grid,
    page_title,
    section_header,
)


def history(database: Database) -> None:
    """Histórico de operações."""
    page_title("Histórico")
    st.caption(
        "Acompanhe operações do motor em modo simulado ou Binance Demo, "
        "incluindo os custos registrados."
    )

    with st.container(border=True):
        filter_col, limit_col, refresh_col = st.columns([1.8, 1, 0.8], vertical_alignment="bottom")
        with filter_col:
            strategy_options = ["Todas", "binance"] + [
                strategy.id for strategy in database.load_strategies()
            ]
            strategy_filter = st.selectbox(
                "Estratégia",
                options=strategy_options,
                format_func=lambda value: (
                    "Binance (importadas)" if value == "binance" else value
                ),
            )
        with limit_col:
            limit = st.number_input("Limite", min_value=10, max_value=500, value=50, step=10)
        with refresh_col:
            if st.button("Atualizar", use_container_width=True):
                st.rerun()

    strategy_id = None if strategy_filter == "Todas" else strategy_filter
    trades = database.get_all_trades(strategy_id=strategy_id, limit=limit)

    if not trades:
        empty_state(
            "🕘",
            "Sem operações registradas",
            "Quando as estratégias estiverem ativas e executarem operações, elas aparecerão aqui.",
            "Aguardando operações...",
        )
        section_header("O que será exibido", "Detalhes do histórico")
        feature_grid(
            [
                {
                    "icon": "🧾",
                    "title": "Ordens executadas",
                    "description": "Data, par, tipo, lado, preço e quantidade de cada operação.",
                },
                {
                    "icon": "📊",
                    "title": "Custos registrados",
                    "description": "Taxas e custos gravados em cada execução.",
                },
                {
                    "icon": "🎯",
                    "title": "Filtro por estratégia",
                    "description": "Consulte as operações registradas por estratégia.",
                },
            ]
        )
        return

    total_buys = sum(1 for trade in trades if trade.side == "buy")
    total_sells = len(trades) - total_buys
    total_fees = sum(float(trade.fee or 0) for trade in trades)

    section_header("Resumo do período", "Indicadores das operações filtradas")
    summary_1, summary_2, summary_3 = st.columns(3, gap="medium")
    summary_1.metric("Operações", str(len(trades)))
    summary_2.metric("Compras / Vendas", f"{total_buys} / {total_sells}")
    summary_3.metric("Taxas acumuladas", f"$ {total_fees:,.4f}")

    section_header(f"Últimas {len(trades)} operações", "Detalhamento por execução")

    for trade in trades:
        with st.container(border=True):
            time_col, side_col, quantity_col, price_col, cost_col = st.columns(
                [1.7, 1.2, 1.2, 1.1, 1.1],
                vertical_alignment="center",
            )

            side_label = "COMPRA" if trade.side == "buy" else "VENDA"
            side_class = "bn-side-buy" if trade.side == "buy" else "bn-side-sell"
            entry_label = "ENTRADA" if trade.is_entry else "SAÍDA"

            time_col.caption("Executada em")
            time_col.markdown(f"**{escape(str(trade.executed_at))}**")

            side_col.caption("Lado")
            side_col.markdown(
                f'<span class="bn-side-chip {side_class}">{side_label} · {entry_label}</span>',
                unsafe_allow_html=True,
            )

            quantity_col.caption("Quantidade")
            quantity_col.markdown(f"**{trade.quantity:.6f} {escape(trade.symbol.replace('USDT', ''))}**")

            price_col.caption("Preço")
            price_col.markdown(f"**$ {trade.price:,.2f}**")

            cost_col.caption("Custo total")
            cost_col.markdown(f"**$ {trade.total_cost:,.4f}**")
