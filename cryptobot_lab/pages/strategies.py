"""Página Estratégias - Gerenciamento de estratégias de trading."""

import json
from html import escape

import streamlit as st

from cryptobot_lab.database import Database
from cryptobot_lab.theme import (
    empty_state,
    feature_grid,
    render_html,
    section_header,
)


def _pretty_parameter(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def strategies(database: Database) -> None:
    """Gerenciamento de estratégias."""
    st.title("Estratégias")
    st.caption("Configure e ligue o motor de trading simulado, sem enviar ordens reais.")

    strategies_list = database.load_strategies()

    if not strategies_list:
        empty_state(
            "🧩",
            "Nenhuma estratégia configurada",
            "Quando uma estratégia existir, ela aparecerá aqui com status, par, timeframe e parâmetros.",
            "Em construção",
        )
        section_header("O que vem por aí", "Recursos do motor de estratégias")
        feature_grid(
            [
                {
                    "icon": "📈",
                    "title": "Sinais e indicadores",
                    "description": "Médias móveis, RSI e outros indicadores para gerar sinais.",
                },
                {
                    "icon": "🧪",
                    "title": "Backtest",
                    "description": "Teste a estratégia com dados históricos antes de simular operações.",
                },
                {
                    "icon": "🛡️",
                    "title": "Gestão de risco",
                    "description": "Stop loss, take profit e tamanho de posição por operação.",
                },
                {
                    "icon": "🤖",
                    "title": "Execução simulada",
                    "description": "Acompanhe entradas e saídas no ambiente Demo, sem dinheiro real.",
                },
            ]
        )
        return

    section_header("Estratégias configuradas", "Ligue ou desligue o motor por estratégia")

    for strategy in strategies_list:
        with st.container(border=True):
            head_col, symbol_col, timeframe_col = st.columns([2.6, 1, 1], vertical_alignment="center")
            with head_col:
                status_class = "is-on" if strategy.enabled else ""
                status_label = "Ativa" if strategy.enabled else "Inativa"
                render_html(
                    f"""
                    <div class="bn-strategy-head">
                        <div>
                            <div class="bn-strategy-name">{escape(strategy.name)}</div>
                            <div class="bn-card-sub">ID: {escape(strategy.id)}</div>
                        </div>
                        <span class="bn-status-pill {status_class}">● {status_label}</span>
                    </div>
                    """
                )
            symbol_col.caption("Par")
            symbol_col.markdown(f"**{escape(strategy.symbol)}**")
            timeframe_col.caption("Timeframe")
            timeframe_col.markdown(f"**{escape(strategy.timeframe)}**")

            control_col, meta_col = st.columns([1, 2], vertical_alignment="center")
            enabled = control_col.toggle(
                "Ativada",
                value=strategy.enabled,
                key=f"toggle_{strategy.id}",
                help="Liga/desliga a estratégia no motor de trading.",
            )
            meta_col.caption(f"Criada em {strategy.created_at}")

            if enabled != strategy.enabled:
                database.toggle_strategy(strategy.id, enabled)
                st.success(f"Estratégia {'ativada' if enabled else 'desativada'}!")
                st.rerun()

            with st.expander("Parâmetros da estratégia"):
                try:
                    parameters = json.loads(strategy.parameters)
                except (TypeError, ValueError):
                    st.write("Não foi possível carregar os parâmetros.")
                else:
                    rows = "".join(
                        f"""
                        <div class="bn-kv">
                            <span class="bn-kv-label">{escape(_pretty_parameter(key))}</span>
                            <span class="bn-kv-value">{escape(str(value))}</span>
                        </div>
                        """
                        for key, value in parameters.items()
                    )
                    render_html(f'<div class="bn-kv-list">{rows}</div>')
