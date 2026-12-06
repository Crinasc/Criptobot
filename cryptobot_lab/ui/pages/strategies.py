"""Página Estratégia - Gerenciamento de estratégias de trading."""

import json

import streamlit as st

from cryptobot_lab.data.database import Database
from cryptobot_lab.ui.engine_manager import ensure_engine_running
from cryptobot_lab.core.strategy import supported_strategy_ids
from cryptobot_lab.ui.theme import (
    empty_state,
    feature_grid,
    page_title,
    section_header,
    strategy_card,
)


def _toggle_and_sync(database: Database, strategy_id: str, enabled: bool) -> None:
    """Ativa/desativa a estratégia e aplica a mudança no motor na hora."""
    database.toggle_strategy(strategy_id, enabled)
    ensure_engine_running(database)


def _delete_and_sync(database: Database, strategy_id: str) -> None:
    """Exclui a estratégia do banco e sincroniza com o motor."""
    database.delete_strategy(strategy_id)
    ensure_engine_running(database)


def strategies(database: Database) -> None:
    """Gerenciamento de estratégias."""
    page_title("Estratégia")
    settings = database.load_settings()
    if settings.execution_mode == "demo":
        environment = (
            "Binance Demo"
            if settings.binance_environment == "demo"
            else "Binance Testnet"
        )
        st.caption(
            f"Modo {environment} ativo: o motor envia ordens MARKET para a conta "
            "de teste (sem dinheiro real)."
        )
    else:
        st.caption("Modo simulado: as operações ficam apenas na carteira local do app.")

    strategies_list = database.load_strategies()

    if not strategies_list:
        empty_state(
            "🧩",
            "Nenhuma estratégia cadastrada",
            "As estratégias são criadas pela IA e gravadas neste banco. "
            "Peça uma nova estratégia quando quiser operar outro conjunto de regras.",
            "Aguardando estratégia",
        )
        section_header("Como funciona", "O que o motor faz com a estratégia cadastrada")
        feature_grid(
            [
                {
                    "icon": "📈",
                    "title": "Sinais e indicadores",
                    "description": "A estratégia define quando entrar; o motor executa e protege a posição.",
                },
                {
                    "icon": "🛡️",
                    "title": "Stop obrigatório",
                    "description": "Nenhuma entrada é aceita sem stop loss. O stop é checado a cada atualização de preço.",
                },
                {
                    "icon": "📡",
                    "title": "Dados em tempo real",
                    "description": "Preço, posição e resultado abertos são atualizados automaticamente na tela.",
                },
                {
                    "icon": "🗑️",
                    "title": "Exclusão definitiva",
                    "description": "Excluir uma estratégia não a recria no próximo start. Posições abertas continuam com stop.",
                },
            ]
        )
        return

    # Render each strategy as a card
    supported = set(supported_strategy_ids())
    for strategy in strategies_list:
        try:
            parameters = json.loads(strategy.parameters)
        except (TypeError, ValueError):
            parameters = {}

        is_supported = strategy.id in supported

        with st.container(border=True):
            head_col, toggle_col, delete_col = st.columns([4, 1, 1], vertical_alignment="center")
            with head_col:
                st.markdown(f"**{strategy.name}**  ·  `{strategy.symbol}`  ·  {strategy.timeframe}")
            with toggle_col:
                if is_supported:
                    enabled = st.toggle(
                        "Ativa" if strategy.enabled else "Inativa",
                        value=strategy.enabled,
                        key=f"strategy_toggle_{strategy.id}",
                    )
                else:
                    # Estratégia antiga sem classe no código: não opera, então o
                    # controle aparece desligado e identificado, em vez de "Ativa".
                    enabled = False
                    st.toggle(
                        "Sem código",
                        value=False,
                        key=f"strategy_toggle_{strategy.id}",
                        disabled=True,
                    )
            if is_supported and enabled != strategy.enabled:
                _toggle_and_sync(database, strategy.id, enabled)
                st.rerun()
            with delete_col:
                if st.button("🗑️", key=f"strategy_delete_{strategy.id}", help="Excluir estratégia"):
                    open_position = database.get_open_position(strategy.id)
                    if st.session_state.get(f"confirm_delete_{strategy.id}"):
                        _delete_and_sync(database, strategy.id)
                        st.session_state.pop(f"confirm_delete_{strategy.id}", None)
                        st.success(f"Estratégia '{strategy.name}' excluída.")
                        st.rerun()
                    else:
                        st.session_state[f"confirm_delete_{strategy.id}"] = True
                        if open_position:
                            st.warning(
                                "Existe posição aberta desta estratégia. O stop continua "
                                "sendo executado pelo motor, mas não haverá trailing. "
                                "Clique novamente para confirmar."
                            )
                        else:
                            st.warning("Clique novamente para confirmar exclusão.")
            if not is_supported:
                st.warning(
                    "Esta estratégia existe no banco, mas não tem classe correspondente no "
                    "código atual. Ela não abre novas operações; uma posição já aberta "
                    "continua protegida pelo stop. Você pode excluí-la."
                )
            strategy_card(
                name=strategy.name,
                strategy_id=strategy.id,
                symbol=strategy.symbol,
                timeframe=strategy.timeframe,
                enabled=is_supported and enabled,
                parameters=parameters,
            )
