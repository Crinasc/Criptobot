"""Ponto de entrada da aplicação Nexbot."""

import logging
import sqlite3
from datetime import datetime

import streamlit as st

from cryptobot_lab.data.database import Database
from cryptobot_lab.exchange.auto_sync import start_auto_sync
from cryptobot_lab.ui.engine_manager import ensure_engine_running
from cryptobot_lab.logging_setup import configure_logging
from cryptobot_lab.ui.pages import dashboard, history, settings, strategies, transactions
from cryptobot_lab.paths import data_directory
from cryptobot_lab.ui.theme import apply_theme, footer, header_bar, sidebar


PAGE_LABELS = {
    "visao": "Visão geral",
    "transacoes": "Transações",
    "estrategia": "Estratégia",
    "historico": "Histórico",
    "configuracoes": "Configurações",
}


PAGE_ICONS = {
    "visao": "grid",
    "transacoes": "arrows",
    "estrategia": "chart",
    "historico": "clock",
    "configuracoes": "gear",
}


def _query_value(name: str, default: str) -> str:
    value = st.query_params.get(name, default)
    if isinstance(value, list):
        value = value[0] if value else default
    return str(value)


def main() -> None:
    st.set_page_config(
        page_title="Nexbot",
        page_icon="N",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    theme = _query_value("theme", "light")
    if theme not in ("light", "dark"):
        theme = "light"
    page = _query_value("page", "visao")
    if page not in PAGE_LABELS:
        page = "visao"

    apply_theme(theme)

    logger = logging.getLogger("cryptobot_lab")

    try:
        directory = data_directory()
        logger = configure_logging(directory / "logs")
        db = Database(directory / "cryptobot.sqlite3")
        db.initialize()
        # Mantém o motor de trading vivo entre as reexecuções do Streamlit.
        ensure_engine_running(db)
        settings_obj = db.load_settings()

        # Determine connection status
        if settings_obj.binance_environment == "demo":
            binance_connected = bool(settings_obj.binance_connected and settings_obj.binance_api_key)
        else:
            binance_connected = bool(
                settings_obj.futures_connected and settings_obj.effective_futures_api_key
            )

        bot_param = _query_value("bot", "")
        if bot_param in ("0", "1"):
            db.set_bot_enabled(bot_param == "1")
            st.query_params.pop("bot", None)
            settings_obj = db.load_settings()

        # Bot mestre: usa settings.bot_enabled persistido no banco
        bot_active = settings_obj.bot_enabled

        # A Binance é atualizada em segundo plano. A página nunca espera isso.
        start_auto_sync(db)

        # Handle bot toggle from header_bar
        if st.session_state.get("bot_toggled") is not None:
            new_state = st.session_state.pop("bot_toggled")
            if new_state != bot_active:
                db.set_bot_enabled(new_state)
                st.rerun()

        strategy_list = db.load_strategies()
        st.session_state.current_page = page

        with st.sidebar:
            sidebar(page, theme, active=True)

        header_bar(
            title="Painel local",
            binance_connected=binance_connected,
            bot_active=bot_active,
            theme=theme,
            page=page,
        )

        if page == "visao":
            dashboard(settings_obj, db, theme=theme, page=page)
        elif page == "transacoes":
            transactions(db)
        elif page == "estrategia":
            strategies(db)
        elif page == "historico":
            history(db)
        elif page == "configuracoes":
            settings(db, settings_obj, logger, theme=theme)

        footer(update_time=datetime.now().strftime("%H:%M:%S"))

    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        logger.exception("Erro ao acessar dados locais")
        st.error("Erro ao acessar banco de dados. Verifique permissões e logs.")
        st.stop()


if __name__ == "__main__":
    main()
