"""Página Estratégia - Gerenciamento de estratégias de trading."""

import json
from html import escape

import streamlit as st

from cryptobot_lab.database import Database
from cryptobot_lab.engine_manager import ensure_engine_running
from cryptobot_lab.theme import (
    empty_state,
    feature_grid,
    page_title,
    render_html,
    section_header,
    strategy_card,
)


def _pretty_parameter(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def _toggle_and_sync(database: Database, strategy_id: str, enabled: bool) -> None:
    """Ativa/desativa a estratégia e aplica a mudança no motor na hora."""
    database.toggle_strategy(strategy_id, enabled)
    ensure_engine_running(database)


def strategies(database: Database) -> None:
    """Gerenciamento de estratégias."""
    page_title("Estratégia")
    if database.load_settings().execution_mode == "demo":
        st.caption(
            "Modo Demo ativo: o motor envia ordens MARKET reais para a sua conta "
            "Binance Demo (saldo de teste, sem dinheiro real)."
        )
    else:
        st.caption("Modo simulado: as operações ficam apenas na carteira local do app.")

    strategies_list = database.load_strategies()

    if not strategies_list:
        empty_state(
            "🧩",
            "Nenhuma estratégia configurada",
            "Crie sua primeira estratégia definindo par, timeframe e parâmetros de entrada/saída.",
            "Em construção",
        )
        section_header("Recursos do motor de estratégias", "O que você poderá configurar")
        feature_grid(
            [
                {
                    "icon": "📈",
                    "title": "Sinais e indicadores",
                    "description": "Médias móveis, RSI, MACD e outros indicadores para gerar sinais de compra/venda.",
                },
                {
                    "icon": "🧪",
                    "title": "Backtest integrado",
                    "description": "Teste a estratégia com dados históricos antes de simular operações reais.",
                },
                {
                    "icon": "🛡️",
                    "title": "Gestão de risco",
                    "description": "Stop loss, take profit, trailing stop e tamanho de posição por operação.",
                },
                {
                    "icon": "🤖",
                    "title": "Execução simulada",
                    "description": "Acompanhe entradas e saídas no ambiente Demo/Testnet, sem dinheiro real.",
                },
            ]
        )
        return

    # Render each strategy as a card
    for strategy in strategies_list:
        try:
            parameters = json.loads(strategy.parameters)
        except (TypeError, ValueError):
            parameters = {}

        with st.container(border=True):
            head_col, toggle_col = st.columns([4, 1], vertical_alignment="center")
            with head_col:
                st.markdown(f"**{strategy.name}**  ·  `{strategy.symbol}`  ·  {strategy.timeframe}")
            with toggle_col:
                enabled = st.toggle(
                    "Ativa" if strategy.enabled else "Inativa",
                    value=strategy.enabled,
                    key=f"strategy_toggle_{strategy.id}",
                )
            if enabled != strategy.enabled:
                _toggle_and_sync(database, strategy.id, enabled)
                st.rerun()
            strategy_card(
                name=strategy.name,
                strategy_id=strategy.id,
                symbol=strategy.symbol,
                timeframe=strategy.timeframe,
                enabled=enabled,
                parameters=parameters,
                on_toggle=lambda sid, val: _toggle_and_sync(database, sid, val),
            )

    # Add new strategy button
    st.divider()
    if st.button("➕ Nova estratégia", type="primary", use_container_width=True):
        st.info("Funcionalidade em desenvolvimento. Use o banco de dados diretamente por enquanto.")