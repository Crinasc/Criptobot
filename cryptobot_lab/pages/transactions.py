"""Página Transações - Histórico real de operações do motor."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

import streamlit as st

from cryptobot_lab.database import Database
from cryptobot_lab.theme import (
    empty_state,
    page_title,
    transaction_table,
    transactions_section_header,
)
from cryptobot_lab.transaction_view import load_transaction_rows


def transactions(database: Database) -> None:
    """Página de histórico completo de transações."""
    page_title("Transações")
    st.caption("Operações reais registradas pelo motor (modo Demo ou simulado).")

    all_transactions = load_transaction_rows(database)
    pair_options = ["Todos"] + sorted({tx["pair"] for tx in all_transactions})

    col1, col2, col3, col4 = st.columns([1.5, 1.5, 1.5, 1])
    with col1:
        pair_filter = st.selectbox(
            "Par",
            pair_options,
            label_visibility="collapsed",
            placeholder="Todos os pares",
        )
    with col2:
        side_filter = st.selectbox(
            "Lado",
            ["Todos", "Compra", "Venda"],
            label_visibility="collapsed",
            placeholder="Todos os lados",
        )
    with col3:
        status_filter = st.selectbox(
            "Status",
            ["Todos", "Em andamento", "Encerrada"],
            label_visibility="collapsed",
            placeholder="Todos os status",
        )
    with col4:
        period_filter = st.selectbox(
            "Período",
            ["7 dias", "30 dias", "90 dias", "Tudo"],
            label_visibility="collapsed",
            placeholder="Período",
        )

    filtered = all_transactions
    if pair_filter != "Todos":
        filtered = [tx for tx in filtered if tx["pair"] == pair_filter]
    if side_filter != "Todos":
        side_map = {"Compra": "buy", "Venda": "sell"}
        filtered = [tx for tx in filtered if tx["side"] == side_map[side_filter]]
    if status_filter != "Todos":
        status_map = {"Em andamento": "active", "Encerrada": "closed"}
        filtered = [tx for tx in filtered if tx["status"] == status_map[status_filter]]

    period_days = {"7 dias": 7, "30 dias": 30, "90 dias": 90}.get(period_filter)
    if period_days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=period_days)
        filtered = [tx for tx in filtered if tx["_timestamp"] >= cutoff]

    if not filtered:
        empty_state(
            "📋",
            "Nenhuma transação encontrada",
            "Ajuste os filtros ou aguarde o robô realizar operações.",
        )
        return

    grouped: dict[str, list[dict]] = defaultdict(list)
    for tx in filtered:
        grouped[tx["date"]].append(tx)

    for date_str in sorted(grouped.keys(), reverse=True):
        transactions_section_header("Últimas transações", date_str)
        transaction_table(grouped[date_str])
