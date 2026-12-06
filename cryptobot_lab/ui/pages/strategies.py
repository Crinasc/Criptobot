"""Página Estratégia - Gerenciamento de estratégias de trading."""

import json

import streamlit as st

from cryptobot_lab.data.database import Database, StrategyConfig
from cryptobot_lab.ui.engine_manager import ensure_engine_running, restart_engine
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
            if is_supported:
                # Lote 9 — Decisão 5: o risco por operação e o teto por
                # entrada ficam guardados nos parâmetros da estratégia
                # e podem ser mudados aqui, sem mexer em código. Salvar
                # reinicia o motor, então os valores novos já valem
                # para as próximas entradas (a posição aberta não muda).
                with st.expander("Tamanho da entrada (risco por operação)"):
                    st.caption(
                        "O tamanho de cada entrada sai da conta: risco "
                        "÷ distância até o stop, já com a taxa. O teto "
                        "corta o tamanho quando a conta passa dele. "
                        "Exemplo: conta de 10.000, risco 2% (200) e "
                        "stop a 1.000 de distância — a conta daria "
                        "0,19238 BTC, mas o teto de 20% (2.000) corta "
                        "para 0,04 BTC."
                    )
                    try:
                        current_risk = float(parameters.get("risk_per_trade_pct", 2.0))
                    except (TypeError, ValueError):
                        current_risk = 2.0
                    try:
                        current_cap = float(parameters.get("max_position_pct", 20.0))
                    except (TypeError, ValueError):
                        current_cap = 20.0
                    new_risk = st.number_input(
                        "Risco por operação (% do patrimônio)",
                        min_value=0.1,
                        max_value=10.0,
                        value=current_risk,
                        step=0.1,
                        key=f"risk_per_trade_{strategy.id}",
                        help="Quanto o robô aceita perder se o stop bater: 2% de 10.000 = 200 por operação.",
                    )
                    new_cap = st.number_input(
                        "Teto por entrada (% do patrimônio)",
                        min_value=1.0,
                        max_value=100.0,
                        value=current_cap,
                        step=1.0,
                        key=f"max_position_{strategy.id}",
                        help="Maior entrada permitida, mesmo quando a conta do risco dá mais que isso.",
                    )
                    if st.button("Salvar tamanho", key=f"save_sizing_{strategy.id}"):
                        new_parameters = dict(parameters)
                        new_parameters["risk_per_trade_pct"] = float(new_risk)
                        new_parameters["max_position_pct"] = float(new_cap)
                        database.save_strategy(
                            StrategyConfig(
                                id=strategy.id,
                                name=strategy.name,
                                enabled=strategy.enabled,
                                symbol=strategy.symbol,
                                timeframe=strategy.timeframe,
                                parameters=json.dumps(new_parameters),
                                created_at=strategy.created_at,
                                updated_at=strategy.updated_at,
                            )
                        )
                        restart_engine(database)
                        st.success(
                            "Tamanho atualizado: risco de "
                            f"{float(new_risk):.1f}% por operação e teto de "
                            f"{float(new_cap):.0f}% por entrada. O motor foi "
                            "reiniciado e os valores já valem para as "
                            "próximas entradas."
                        )
                        st.rerun()
                # Lote 11 — filtro de volume: o rompimento só vale com
                # volume alto. Os dois valores ficam guardados nos
                # parâmetros da estratégia e podem ser mudados aqui, sem
                # mexer em código. Salvar reinicia o motor, então os
                # valores novos já valem para as próximas entradas (a
                # posição aberta não muda). Zero no multiplicador desliga
                # o filtro.
                with st.expander("Filtro de volume no rompimento"):
                    st.caption(
                        "O robô só entra no rompimento quando o volume do "
                        "candle passa de um múltiplo da média dos últimos "
                        "candles: rompimento com volume alto é mais gente "
                        "entrando junto na mesma direção, e o movimento "
                        "tem mais chance de continuar. Com volume baixo, "
                        "o robô fica de fora e espera o próximo sinal. O "
                        "filtro só vale para a entrada por rompimento — "
                        "não vale para a reversão depois do stop, nem "
                        "para fechar (CLOSE), nem para o trailing, o stop "
                        "e a pausa."
                    )
                    try:
                        current_multiplier = float(
                            parameters.get("volume_multiplier", 1.5)
                        )
                    except (TypeError, ValueError):
                        current_multiplier = 1.5
                    try:
                        current_window = int(parameters.get("volume_window", 20))
                    except (TypeError, ValueError):
                        current_window = 20
                    new_multiplier = st.number_input(
                        "Volume mínimo (múltiplo da média)",
                        min_value=0.0,
                        max_value=5.0,
                        value=current_multiplier,
                        step=0.1,
                        key=f"volume_multiplier_{strategy.id}",
                        help="1,5 significa: o volume do candle do rompimento tem que ser maior que 1,5x a média dos últimos candles. Zero desliga o filtro.",
                    )
                    new_window = st.number_input(
                        "Média dos últimos quantos candles",
                        min_value=0,
                        max_value=100,
                        value=current_window,
                        step=1,
                        key=f"volume_window_{strategy.id}",
                        help="Quantos candles anteriores entram na média do volume. Zero desliga o filtro.",
                    )
                    if st.button("Salvar filtro de volume", key=f"save_volume_{strategy.id}"):
                        new_parameters = dict(parameters)
                        new_parameters["volume_multiplier"] = float(new_multiplier)
                        new_parameters["volume_window"] = int(new_window)
                        database.save_strategy(
                            StrategyConfig(
                                id=strategy.id,
                                name=strategy.name,
                                enabled=strategy.enabled,
                                symbol=strategy.symbol,
                                timeframe=strategy.timeframe,
                                parameters=json.dumps(new_parameters),
                                created_at=strategy.created_at,
                                updated_at=strategy.updated_at,
                            )
                        )
                        restart_engine(database)
                        if float(new_multiplier) <= 0 or int(new_window) <= 0:
                            st.success(
                                "Filtro de volume desligado. O motor foi "
                                "reiniciado e as próximas entradas por "
                                "rompimento voltam a valer sem exigir volume."
                            )
                        else:
                            st.success(
                                "Filtro de volume atualizado: rompimento só "
                                "vale com volume maior que "
                                f"{float(new_multiplier):.1f}x a média dos "
                                f"últimos {int(new_window)} candles. O motor "
                                "foi reiniciado e os valores já valem para "
                                "as próximas entradas."
                            )
                        st.rerun()
