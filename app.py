"""Ponto de entrada da aplicação."""

import logging
import sqlite3

import streamlit as st

from cryptobot_lab.database import Database
from cryptobot_lab.logging_setup import configure_logging
from cryptobot_lab.pages import dashboard, history, settings, strategies
from cryptobot_lab.paths import data_directory
from cryptobot_lab.theme import (
    apply_theme,
    connection_status,
    footer,
    sidebar_header,
    top_bar,
)


def main() -> None:
    st.set_page_config(
        page_title="CryptoBot Lab",
        page_icon="◆",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    apply_theme()

    logger = logging.getLogger("cryptobot_lab")

    try:
        directory = data_directory()
        logger = configure_logging(directory / "logs")
        db = Database(directory / "cryptobot.sqlite3")
        db.initialize()
        settings_obj = db.load_settings()

        with st.sidebar:
            sidebar_header("CRYPTOBOT LAB", "Trading Automatizado")

            page = st.radio(
                "Navegação",
                ["Dashboard", "Estratégias", "Histórico", "Configurações"],
                label_visibility="collapsed",
            )

            if settings_obj.binance_environment == "demo":
                connected = bool(settings_obj.binance_connected and settings_obj.binance_api_key)
            else:
                connected = bool(
                    settings_obj.binance_testnet_connected and settings_obj.binance_testnet_api_key
                )

            connection_status(connected, settings_obj.binance_environment)

        top_bar(settings_obj.binance_environment, connected)

        if page == "Dashboard":
            dashboard(settings_obj, db)
        elif page == "Estratégias":
            strategies(db)
        elif page == "Histórico":
            history(db)
        else:
            settings(db, settings_obj, logger)

        footer()

    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        logger.exception("Erro ao acessar dados locais")
        st.error("Erro ao acessar banco de dados. Verifique permissões e logs.")
        st.stop()


if __name__ == "__main__":
    main()
