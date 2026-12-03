"""Página Configurações - Gerenciamento de API Keys."""

import logging
from datetime import datetime

import streamlit as st

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Settings
from cryptobot_lab.theme import kv_card, page_title, section_header, theme_options_block


def _environment_url(environment: str) -> tuple[str, str]:
    if environment == "demo":
        return (
            "Binance Spot Demo",
            "https://demo.binance.com/pt-BR/my/settings/api-management",
        )
    return (
        "Binance Testnet",
        "https://testnet.binance.vision/pt-BR/my/settings/api-management",
    )


def _help_card(environment: str) -> None:
    environment_label, url = _environment_url(environment)
    st.markdown(
        f"""
        <div class="bn-card">
            <div class="bn-card-head">
                <div>
                    <div class="bn-card-title">Como obter suas chaves</div>
                    <div class="bn-card-sub">{environment_label}</div>
                </div>
                <span class="bn-tag">Passo a passo</span>
            </div>
            <div class="bn-kv">
                <span class="bn-kv-label">1. Acesse</span>
                <span class="bn-kv-value"><a href="{url}" target="_blank" rel="noopener">Gerenciar API</a></span>
            </div>
            <div class="bn-kv">
                <span class="bn-kv-label">2. Crie a chave</span>
                <span class="bn-kv-value">Tipo HMAC</span>
            </div>
            <div class="bn-kv">
                <span class="bn-kv-label">3. Permissões</span>
                <span class="bn-kv-value">Leitura + Spot</span>
            </div>
            <div class="bn-kv">
                <span class="bn-kv-label">4. Restrição de IP</span>
                <span class="bn-kv-value">Opcional</span>
            </div>
            <div class="bn-side-foot">
                A Secret Key é exibida apenas uma vez. Guarde com segurança
                e nunca compartilhe suas credenciais.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def settings(database: Database, settings_obj: Settings, logger: logging.Logger, theme: str = "light") -> None:
    """Configurações de API."""
    page_title("Configurações")
    theme_options_block(theme=theme, page="configuracoes")
    st.caption(
        "Gerenciamento de API — Binance Demo (demo.binance.com) e Testnet "
        "(testnet.binance.vision), sem dinheiro real."
    )

    flash = st.session_state.pop("settings_flash", None)
    if flash:
        kind, message = flash
        getattr(st, kind)(message)

    if settings_obj.binance_environment == "demo":
        connected = bool(settings_obj.binance_connected and settings_obj.binance_api_key)
        environment_label = "Binance Demo"
        last_checked = settings_obj.binance_last_checked_at
    else:
        connected = bool(settings_obj.binance_testnet_connected and settings_obj.binance_testnet_api_key)
        environment_label = "Binance Testnet"
        last_checked = settings_obj.binance_testnet_last_checked_at

    status_col, detail_col = st.columns([1.15, 2], vertical_alignment="center")
    with status_col:
        if connected:
            st.success(f"Conectado ao {environment_label}")
        else:
            st.warning(f"Desconectado do {environment_label}")
    with detail_col:
        st.caption(
            "As credenciais ficam salvas apenas no SQLite desta máquina e não são "
            "enviadas para servidores externos."
        )
        if last_checked:
            st.caption(f"Última verificação: {last_checked}")

    environment_options = {
        "demo": "Binance Demo (demo.binance.com)",
        "testnet": "Binance Testnet (testnet.binance.vision)",
    }
    selected_environment = st.radio(
        "Ambiente",
        options=list(environment_options.keys()),
        format_func=lambda environment: environment_options[environment],
        horizontal=True,
        index=0 if settings_obj.binance_environment == "demo" else 1,
    )

    if selected_environment != settings_obj.binance_environment:
        database.save_settings(
            Settings(
                binance_api_key=settings_obj.binance_api_key,
                binance_api_secret=settings_obj.binance_api_secret,
                binance_connected=settings_obj.binance_connected,
                binance_last_checked_at=settings_obj.binance_last_checked_at,
                binance_environment=selected_environment,
                binance_testnet_api_key=settings_obj.binance_testnet_api_key,
                binance_testnet_api_secret=settings_obj.binance_testnet_api_secret,
                binance_testnet_connected=settings_obj.binance_testnet_connected,
                binance_testnet_last_checked_at=settings_obj.binance_testnet_last_checked_at,
                execution_mode=settings_obj.execution_mode,
            )
        )
        st.rerun()

    st.divider()
    section_header(
        "Modo de execução",
        "Defina se o motor apenas simula localmente ou envia ordens reais na Demo",
    )
    mode_options = {
        "simulated": "Simulado (carteira local)",
        "demo": "Binance Demo (ordens reais)",
    }
    selected_mode = st.radio(
        "Modo",
        options=list(mode_options.keys()),
        format_func=lambda mode: mode_options[mode],
        horizontal=True,
        index=0 if settings_obj.execution_mode == "simulated" else 1,
        key="execution_mode_radio",
    )
    if selected_mode != settings_obj.execution_mode:
        database.set_execution_mode(selected_mode)
        st.session_state.pop("dashboard_data", None)
        label = mode_options[selected_mode]
        st.session_state["settings_flash"] = (
            "warning",
            f"Modo de execução alterado para: {label}.",
        )
        st.rerun()

    if selected_mode == "demo":
        if not connected:
            st.error(
                "Conecte as chaves da Binance Demo antes de ativar as ordens reais."
            )
        st.warning(
            "No modo Demo o robô envia ordens MARKET reais para a sua conta Demo "
            "(saldo de teste, sem dinheiro real). As operações passam a aparecer no site da Binance Demo."
        )
    else:
        st.info(
            "No modo simulado as operações ficam apenas na carteira local do app e "
            "não são enviadas para a Binance Demo."
        )

    if selected_environment == "demo":
        current_key = settings_obj.binance_api_key
        current_secret = settings_obj.binance_api_secret
    else:
        current_key = settings_obj.binance_testnet_api_key
        current_secret = settings_obj.binance_testnet_api_secret

    form_col, help_col = st.columns([1.55, 1], gap="medium")

    with form_col:
        with st.form("api_keys"):
            st.subheader(f"Chaves API — {environment_label}")
            st.caption("Informe as chaves de leitura criadas no ambiente selecionado.")

            api_key = st.text_input(
                "API Key",
                value=current_key,
                type="password",
                placeholder="Cole sua API Key aqui",
            )
            api_secret = st.text_input(
                "API Secret",
                value=current_secret,
                type="password",
                placeholder="Cole sua API Secret aqui",
            )

            submitted = st.form_submit_button("Salvar e testar", type="primary", use_container_width=True)

    with help_col:
        _help_card(selected_environment)

    if submitted:
        clean_key = api_key.strip()
        clean_secret = api_secret.strip()

        if clean_key and len(clean_key) < 20:
            st.error("API Key deve ter pelo menos 20 caracteres")
            return

        if clean_secret and len(clean_secret) < 20:
            st.error("API Secret deve ter pelo menos 20 caracteres")
            return

        if bool(clean_key) != bool(clean_secret):
            st.error("Preencha ambos os campos ou deixe ambos vazios")
            return

        if clean_key and clean_secret:
            if selected_environment == "demo":
                test_settings = Settings(
                    binance_api_key=clean_key,
                    binance_api_secret=clean_secret,
                    binance_environment="demo",
                )
            else:
                test_settings = Settings(
                    binance_testnet_api_key=clean_key,
                    binance_testnet_api_secret=clean_secret,
                    binance_environment="testnet",
                )

            with st.spinner("Testando conexão..."):
                result = BinanceClient(test_settings).test_connection()

            checked_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

            if result["success"]:
                if selected_environment == "demo":
                    final_settings = Settings(
                        binance_api_key=clean_key,
                        binance_api_secret=clean_secret,
                        binance_connected=True,
                        binance_last_checked_at=checked_at,
                        binance_environment="demo",
                        binance_testnet_api_key=settings_obj.binance_testnet_api_key,
                        binance_testnet_api_secret=settings_obj.binance_testnet_api_secret,
                        binance_testnet_connected=settings_obj.binance_testnet_connected,
                        binance_testnet_last_checked_at=settings_obj.binance_testnet_last_checked_at,
                        execution_mode=settings_obj.execution_mode,
                    )
                else:
                    final_settings = Settings(
                        binance_testnet_api_key=clean_key,
                        binance_testnet_api_secret=clean_secret,
                        binance_testnet_connected=True,
                        binance_testnet_last_checked_at=checked_at,
                        binance_environment="testnet",
                        binance_api_key=settings_obj.binance_api_key,
                        binance_api_secret=settings_obj.binance_api_secret,
                        binance_connected=settings_obj.binance_connected,
                        binance_last_checked_at=settings_obj.binance_last_checked_at,
                        execution_mode=settings_obj.execution_mode,
                    )

                database.save_settings(final_settings)
                st.session_state.pop("dashboard_data", None)
                logger.info(f"Chaves do {environment_label} salvas e testadas com sucesso")
                st.session_state["settings_flash"] = ("success", "Conexão estabelecida com sucesso!")
                st.rerun()

            st.error(f"Não foi possível conectar: {result.get('message', 'Erro desconhecido')}")
            code = result.get("error_code")
            if code == -2015:
                st.warning(
                    "Chave inválida, bloqueada por IP ou criada fora do ambiente selecionado. "
                    "Confira as permissões de leitura."
                )
            elif code == -1022:
                st.warning("API Secret incorreta. Copie novamente a chave HMAC.")
            elif code == -1021:
                st.warning("Relógio do sistema dessincronizado com a Binance. Sincronize o horário e tente de novo.")
        else:
            if selected_environment == "demo":
                final_settings = Settings(
                    binance_api_key="",
                    binance_api_secret="",
                    binance_connected=False,
                    binance_last_checked_at="",
                    binance_environment="demo",
                    binance_testnet_api_key=settings_obj.binance_testnet_api_key,
                    binance_testnet_api_secret=settings_obj.binance_testnet_api_secret,
                    binance_testnet_connected=settings_obj.binance_testnet_connected,
                    binance_testnet_last_checked_at=settings_obj.binance_testnet_last_checked_at,
                    execution_mode=settings_obj.execution_mode,
                )
            else:
                final_settings = Settings(
                    binance_testnet_api_key="",
                    binance_testnet_api_secret="",
                    binance_testnet_connected=False,
                    binance_testnet_last_checked_at="",
                    binance_environment="testnet",
                    binance_api_key=settings_obj.binance_api_key,
                    binance_api_secret=settings_obj.binance_api_secret,
                    binance_connected=settings_obj.binance_connected,
                    binance_last_checked_at=settings_obj.binance_last_checked_at,
                    execution_mode=settings_obj.execution_mode,
                )

            database.save_settings(final_settings)
            st.session_state.pop("dashboard_data", None)
            st.session_state["settings_flash"] = ("info", "Chaves removidas")
            st.rerun()

    st.divider()
    section_header("Armazenamento local", "Onde os dados desta aplicação ficam salvos")
    kv_card(
        "Banco de dados",
        "Modo exclusivamente local",
        [("Arquivo", str(database.path))],
        tag="SQLite",
    )