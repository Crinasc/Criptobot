"""Página Transações - Histórico real de operações do motor."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

import streamlit as st

from cryptobot_lab.exchange.auto_sync import (
    FUTURES_ACCOUNTS_STAMP_KEY,
    HISTORY_STAMP_KEY,
    cache_age_seconds,
    load_sync_cache,
    request_sync,
    validated_accounts,
)
from cryptobot_lab.data.database import Database
from cryptobot_lab.ui.theme import (
    empty_state,
    page_title,
    transaction_table,
    transactions_section_header,
)
from cryptobot_lab.data.transaction_view import load_transaction_rows


def _account_labels(environments: list[str]) -> list[str]:
    return ["Demo" if env == "demo" else "Testnet" for env in environments]


def _last_sync_label(database: Database, key: str) -> str:
    last_sync = float(load_sync_cache(database).get(key, 0.0) or 0.0)
    if not last_sync:
        return "ainda não sincronizado"
    return datetime.fromtimestamp(last_sync).strftime("%d/%m/%Y %H:%M:%S")


def transactions(database: Database) -> None:
    """Página de histórico completo de transações."""
    page_title("Transações")
    st.caption(
        "Operações do motor (Demo ou simulado) e execuções importadas da Binance. "
        "A importação cobre até 10 pares candidatos e os 1.000 fills mais recentes por par."
    )

    @st.fragment(run_every=15)
    def _transactions_body() -> None:
        settings_obj = database.load_settings()
        environments = validated_accounts(settings_obj)
        accounts = _account_labels(environments)

        if accounts:
            age = cache_age_seconds(database)
            age_label = f" · saldo há {int(age)}s" if age is not None else ""
            st.caption(
                f"Contas conectadas: {', '.join(accounts)} · "
                f"Ordens: {_last_sync_label(database, HISTORY_STAMP_KEY)} · "
                f"Saldo: {_last_sync_label(database, FUTURES_ACCOUNTS_STAMP_KEY)}"
                f"{age_label} · atualização automática"
            )
        else:
            st.caption(
                "Conecte sua conta Binance em Configurações para importar as ordens antigas."
            )

        all_transactions = load_transaction_rows(database)
        all_transactions.sort(key=lambda tx: tx["_timestamp"], reverse=True)
        pair_options = ["Todos"] + sorted({tx["pair"] for tx in all_transactions})

        col1, col2, col3, col4, sync_col = st.columns([1.5, 1.5, 1.5, 1, 1.2])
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
        with sync_col:
            if st.button(
                "Sincronizar",
                use_container_width=True,
                disabled=not accounts,
                help=(
                    "Pede uma atualização em segundo plano, sem travar a página."
                    if accounts
                    else "Configure e conecte uma conta Binance primeiro."
                ),
            ):
                request_sync(database)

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
                "Ajuste os filtros, sincronize a Binance ou aguarde o robô realizar operações.",
            )
            return

        grouped: dict[str, list[dict]] = defaultdict(list)
        for tx in filtered:
            grouped[tx["date"]].append(tx)

        for date_str in sorted(grouped.keys(), reverse=True):
            transactions_section_header("Últimas transações", date_str)
            transaction_table(grouped[date_str])

    _transactions_body()
