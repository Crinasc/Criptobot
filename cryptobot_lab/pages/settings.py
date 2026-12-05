"""Página Configurações - Gerenciamento de API Keys."""

import logging
from dataclasses import replace
from datetime import datetime

import streamlit as st

from cryptobot_lab.app_restart import request_restart
from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine_manager import restart_engine, running_engine
from cryptobot_lab.futures_client import BinanceFuturesClient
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


def _futures_settings(
    database: Database,
    settings_obj: Settings,
    execution_context_locked: bool,
) -> None:
    """Configuração de chaves e modo de execução do USD-M Futures."""
    is_demo = settings_obj.binance_environment == "demo"
    label = "Binance Futures Demo" if is_demo else "Binance Futures Testnet"
    connected = bool(
        settings_obj.futures_connected and settings_obj.effective_futures_api_key
    )
    can_trade = settings_obj.futures_can_trade

    st.caption(
        f"{label} (conta de teste, sem dinheiro real). "
        "A estratégia de tendência pode operar comprado e vendido."
    )
    status_col, detail_col = st.columns([1.15, 2], vertical_alignment="center")
    with status_col:
        if connected:
            st.success(f"Conectado ao {label}")
            if not can_trade:
                st.warning(
                    "A conexão Futures permite leitura, mas a chave não tem permissão "
                    "de negociação."
                )
        else:
            st.warning(f"Desconectado do {label}")
    with detail_col:
        if is_demo:
            st.caption(
                "No Demo a mesma chave atende Spot e Futures. As permissões ficam na "
                "própria chave. Ela fica no SQLite local e não é enviada ao GitHub."
            )
        else:
            st.caption(
                "No Testnet o Futures é um ambiente separado e usa chaves próprias. "
                "Elas ficam no SQLite local e não são enviadas ao GitHub."
            )
        if settings_obj.futures_last_checked_at:
            st.caption(f"Última verificação: {settings_obj.futures_last_checked_at}")

    section_header(
        "Modo de execução Futures",
        f"Simulado localmente ou ordens na conta {label}",
    )
    mode_options = {
        "simulated": "Simulado (carteira local)",
        "demo": f"{label} (ordens de teste)",
    }
    selected_mode = st.radio(
        "Modo",
        options=list(mode_options.keys()),
        format_func=lambda mode: mode_options[mode],
        horizontal=True,
        index=0 if settings_obj.execution_mode == "simulated" else 1,
        key="futures_execution_mode_radio",
        disabled=execution_context_locked,
    )
    if selected_mode != settings_obj.execution_mode:
        try:
            database.set_execution_mode(selected_mode)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("dashboard_data", None)
            st.session_state["settings_flash"] = (
                "warning",
                f"Modo de execução alterado para: {mode_options[selected_mode]}.",
            )
            st.rerun()

    if selected_mode == "demo":
        if not connected:
            st.error(
                f"Conecte as chaves da {label} antes de ativar ordens."
            )
        st.warning(
            f"No modo {label} o robô envia ordens MARKET e STOP_MARKET para a "
            "conta de teste. A configuração usada é One-way, margem Isolated e 1×."
        )
    else:
        st.info(
            "No modo simulado as operações ficam apenas na carteira local. O motor "
            "continua aceitando long e short, sem enviar ordens à Binance."
        )

    shared_demo_key = is_demo
    current_key = (
        settings_obj.binance_api_key
        if shared_demo_key
        else settings_obj.futures_api_key
    )
    current_secret = (
        settings_obj.binance_api_secret
        if shared_demo_key
        else settings_obj.futures_api_secret
    )
    form_col, help_col = st.columns([1.55, 1], gap="medium")
    with form_col:
        with st.form("futures_api_keys"):
            st.subheader(
                "Chaves API — Binance Demo (Spot + Futures)"
                if shared_demo_key
                else "Chaves API — Binance Futures Testnet"
            )
            st.caption(
                "Use a mesma chave do Spot Demo e habilite a permissão Futures "
                "nela. Não é preciso criar uma segunda chave."
                if shared_demo_key
                else "Crie a chave em testnet.binancefuture.com. Permissões: "
                "leitura + Futures."
            )
            api_key = st.text_input(
                "API Key (Demo)" if shared_demo_key else "Futures Testnet API Key",
                value=current_key,
                type="password",
                placeholder=(
                    "Cole a API Key do Demo"
                    if shared_demo_key
                    else "Cole a API Key do Futures Testnet"
                ),
                disabled=execution_context_locked,
            )
            api_secret = st.text_input(
                "API Secret (Demo)" if shared_demo_key else "Futures Testnet API Secret",
                value=current_secret,
                type="password",
                placeholder=(
                    "Cole a API Secret do Demo"
                    if shared_demo_key
                    else "Cole a API Secret do Futures Testnet"
                ),
                disabled=execution_context_locked,
            )
            submitted = st.form_submit_button(
                "Salvar e testar Spot + Futures"
                if shared_demo_key
                else "Salvar e testar Futures",
                type="primary",
                use_container_width=True,
                disabled=execution_context_locked,
            )
    with help_col:
        if shared_demo_key:
            help_title = "Como habilitar Futures no Demo"
            help_sub = "Binance Demo (demo.binance.com)"
            help_steps = (
                ("1. Acesse", '<a href="https://demo.binance.com/en/futures" target="_blank" rel="noopener">Futures Demo</a>'),
                ("2. Menu da conta", "API Management"),
                ("3. Edite a chave", "A mesma usada no Spot"),
                ("4. Permissões", "Reading + Enable Futures"),
            )
            help_footer = (
                "A mesma chave atende Spot e Futures no Demo. Se ela foi criada "
                "sem Futures, edite e habilite a permissão."
            )
        else:
            help_title = "Como obter as chaves Futures Testnet"
            help_sub = "Binance Futures Testnet"
            help_steps = (
                ("1. Acesse", '<a href="https://testnet.binancefuture.com" target="_blank" rel="noopener">Futures Testnet</a>'),
                ("2. Menu da conta", "API Management"),
                ("3. Permissões", "Reading + Futures"),
                ("4. Restrição de IP", "Opcional"),
            )
            help_footer = (
                "No Testnet, Spot e Futures são ambientes separados e usam "
                "chaves diferentes."
            )
        steps_html = "".join(
            f'<div class="bn-kv"><span class="bn-kv-label">{step_label}</span>'
            f'<span class="bn-kv-value">{step_value}</span></div>'
            for step_label, step_value in help_steps
        )
        st.markdown(
            f"""
            <div class="bn-card">
                <div class="bn-card-head">
                    <div>
                        <div class="bn-card-title">{help_title}</div>
                        <div class="bn-card-sub">{help_sub}</div>
                    </div>
                    <span class="bn-tag">Passo a passo</span>
                </div>
                {steps_html}
                <div class="bn-side-foot">{help_footer}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    if submitted:
        clean_key = api_key.strip()
        clean_secret = api_secret.strip()
        if clean_key and len(clean_key) < 20:
            st.error("A API Key deve ter pelo menos 20 caracteres.")
            return
        if clean_secret and len(clean_secret) < 20:
            st.error("A API Secret deve ter pelo menos 20 caracteres.")
            return
        if bool(clean_key) != bool(clean_secret):
            st.error("Preencha as duas chaves ou deixe ambas vazias.")
            return

        if not clean_key:
            if shared_demo_key:
                try:
                    database.save_settings(
                        replace(
                            settings_obj,
                            futures_connected=False,
                            futures_can_trade=False,
                            futures_last_checked_at="",
                        )
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["settings_flash"] = (
                        "warning",
                        "Validação Futures limpa. A chave compartilhada do Demo "
                        "continua salva para o Spot.",
                    )
                    st.rerun()
                return

            try:
                database.save_settings(
                    replace(
                        settings_obj,
                        futures_api_key="",
                        futures_api_secret="",
                        futures_connected=False,
                        futures_can_trade=False,
                        futures_last_checked_at="",
                    )
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["settings_flash"] = (
                    "warning",
                    "Chaves Futures Testnet removidas.",
                )
                st.rerun()
            return

        checked_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        if shared_demo_key:
            test_settings = replace(
                settings_obj,
                binance_api_key=clean_key,
                binance_api_secret=clean_secret,
            )
            with st.spinner("Testando Spot e Futures no Demo..."):
                spot_result = BinanceClient(test_settings).test_connection()
                futures_result = BinanceFuturesClient(
                    test_settings
                ).test_connection()

            if not futures_result["success"]:
                st.error(
                    "Não foi possível conectar ao Futures Demo: "
                    f"{futures_result.get('message', 'Erro desconhecido')}. "
                    "Confirme se a chave do Demo está com a permissão Enable Futures."
                )
                if spot_result["success"]:
                    st.info(
                        "A conexão Spot com essa chave funcionou; falta habilitar "
                        "Futures na mesma chave em demo.binance.com → API Management."
                    )
                return

            try:
                database.save_settings(
                    replace(
                        settings_obj,
                        binance_api_key=clean_key,
                        binance_api_secret=clean_secret,
                        binance_connected=spot_result["success"],
                        binance_can_trade=spot_result.get("can_trade", False),
                        binance_last_checked_at=checked_at,
                        futures_api_key="",
                        futures_api_secret="",
                        futures_connected=True,
                        futures_can_trade=futures_result.get("can_trade", False),
                        futures_last_checked_at=checked_at,
                    )
                )
            except ValueError as exc:
                st.error(str(exc))
                return

            st.session_state.pop("dashboard_data", None)
            spot_status = "Spot OK" if spot_result["success"] else "Spot sem conexão"
            futures_status = (
                "Futures OK"
                if futures_result.get("can_trade")
                else "Futures somente leitura"
            )
            st.session_state["settings_flash"] = (
                "success" if futures_result.get("can_trade") else "warning",
                f"Chave do Demo salva. {spot_status}; {futures_status}.",
            )
            st.rerun()

        test_settings = replace(
            settings_obj,
            futures_api_key=clean_key,
            futures_api_secret=clean_secret,
        )
        with st.spinner("Testando conexão Futures Testnet..."):
            result = BinanceFuturesClient(test_settings).test_connection()

        if result["success"]:
            try:
                database.save_settings(
                    replace(
                        settings_obj,
                        futures_api_key=clean_key,
                        futures_api_secret=clean_secret,
                        futures_connected=True,
                        futures_can_trade=result.get("can_trade", False),
                        futures_last_checked_at=checked_at,
                    )
                )
            except ValueError as exc:
                st.error(str(exc))
                return
            st.session_state.pop("dashboard_data", None)
            st.session_state["settings_flash"] = (
                "success" if result.get("can_trade") else "warning",
                "Futures Testnet conectado com permissão de negociação."
                if result.get("can_trade")
                else "Futures Testnet conectado para leitura, sem permissão de negociação.",
            )
            st.rerun()

        st.error(
            "Não foi possível conectar ao Futures Testnet: "
            f"{result.get('message', 'Erro desconhecido')}"
        )
        return

    if connected:
        if st.button(
            "Desconectar Futures",
            disabled=execution_context_locked,
            key="disconnect_futures",
        ):
            if shared_demo_key:
                changes = {
                    "futures_connected": False,
                    "futures_can_trade": False,
                    "futures_last_checked_at": "",
                }
                flash_message = (
                    "Validação Futures limpa. A chave compartilhada do Demo "
                    "continua salva para o Spot."
                )
            else:
                changes = {
                    "futures_api_key": "",
                    "futures_api_secret": "",
                    "futures_connected": False,
                    "futures_can_trade": False,
                    "futures_last_checked_at": "",
                }
                flash_message = "Chaves Futures Testnet removidas."
            try:
                database.save_settings(replace(settings_obj, **changes))
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["settings_flash"] = ("warning", flash_message)
                st.rerun()


def _storage_and_restart_controls(database: Database, open_positions) -> None:
    """Bloco comum de armazenamento local e reinícios, visível em qualquer produto."""
    st.divider()
    section_header("Armazenamento local", "Onde os dados desta aplicação ficam salvos")
    kv_card(
        "Banco de dados",
        "Modo exclusivamente local",
        [("Arquivo", str(database.path))],
        tag="SQLite",
    )

    st.divider()
    section_header("Controle global", "Motor de trading e aplicação")
    if st.button(
        "Reiniciar motor",
        type="secondary",
        use_container_width=True,
        help="Relê o banco e recria as estratégias. Não recarrega código Python alterado.",
    ):
        restart_engine(database)
        st.session_state["settings_flash"] = ("success", "Motor reiniciado com sucesso.")
        st.rerun()
    st.caption(
        "Use este botão depois de ativar/desativar estratégias ou alterar parâmetros no banco. "
        "Alterações feitas no código Python só valem com o reinício da aplicação abaixo."
    )

    if open_positions:
        st.info(
            f"{len(open_positions)} posição(ões) aberta(s). O stop continua gravado no banco "
            "e volta a ser executado assim que a aplicação subir novamente."
        )

    confirm_restart = st.checkbox(
        "Confirmo que quero reiniciar a aplicação (a tela vai cair por alguns segundos)",
        key="confirm_app_restart",
    )
    if st.button(
        "Reiniciar aplicação (aplica código novo)",
        type="primary",
        use_container_width=True,
        disabled=not confirm_restart,
    ):
        engine = running_engine(database)
        if engine is not None:
            engine.stop()
        st.success("Reiniciando... a página reconecta em alguns segundos.")
        request_restart()


def settings(database: Database, settings_obj: Settings, logger: logging.Logger, theme: str = "light") -> None:
    """Configurações de API."""
    page_title("Configurações")
    theme_options_block(theme=theme, page="configuracoes")
    open_positions = [
        position
        for position in database.get_all_positions()
        if position.status == "open"
    ]
    has_open_positions = bool(open_positions)
    execution_context_locked = has_open_positions or settings_obj.bot_enabled
    st.caption(
        "Gerenciamento de API — Binance Spot Demo, Testnet e USD-M Futures "
        "(Demo e Testnet), sem dinheiro real."
    )
    if execution_context_locked:
        st.warning(
            "Produto, ambiente, modo de execução e chaves ficam bloqueados enquanto "
            "o robô estiver ativo ou houver posições abertas. Desative o robô e feche "
            "as posições antes de trocar a conta de execução."
        )

    flash = st.session_state.pop("settings_flash", None)
    if flash:
        kind, message = flash
        getattr(st, kind)(message)

    product_options = {
        "spot": "Spot (long-only)",
        "usdm_futures": "USD-M Futures (long/short)",
    }
    selected_product = st.radio(
        "Produto",
        options=list(product_options.keys()),
        format_func=lambda product: product_options[product],
        horizontal=True,
        index=0 if settings_obj.execution_product == "spot" else 1,
        disabled=execution_context_locked,
    )
    if selected_product != settings_obj.execution_product:
        try:
            database.set_execution_product(selected_product)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("dashboard_data", None)
            st.rerun()

    if settings_obj.execution_product == "usdm_futures":
        _futures_settings(database, settings_obj, execution_context_locked)
        _storage_and_restart_controls(database, open_positions)
        return

    if settings_obj.binance_environment == "demo":
        connected = bool(settings_obj.binance_connected and settings_obj.binance_api_key)
        can_trade = settings_obj.binance_can_trade
        environment_label = "Binance Demo"
        last_checked = settings_obj.binance_last_checked_at
    else:
        connected = bool(settings_obj.binance_testnet_connected and settings_obj.binance_testnet_api_key)
        can_trade = settings_obj.binance_testnet_can_trade
        environment_label = "Binance Testnet"
        last_checked = settings_obj.binance_testnet_last_checked_at

    status_col, detail_col = st.columns([1.15, 2], vertical_alignment="center")
    with status_col:
        if connected:
            st.success(f"Conectado ao {environment_label}")
            if not can_trade:
                st.warning(
                    "A conexão permite leitura, mas a chave não tem permissão de "
                    "negociação. As entradas do robô serão rejeitadas pela Binance."
                )
        else:
            st.warning(f"Desconectado do {environment_label}")
    with detail_col:
        st.caption(
            "As credenciais ficam no SQLite local e são usadas para chamadas à Binance. "
            "O banco não é criptografado pelo app; proteja o acesso ao arquivo e não o envie ao GitHub."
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
        disabled=execution_context_locked,
    )

    if selected_environment != settings_obj.binance_environment:
        try:
            database.save_settings(
                replace(settings_obj, binance_environment=selected_environment)
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()

    st.divider()
    section_header(
        "Modo de execução",
        "Defina se o motor simula localmente ou envia ordens para o ambiente de teste ativo",
    )
    execution_environment = (
        "Binance Demo"
        if settings_obj.binance_environment == "demo"
        else "Binance Testnet"
    )
    mode_options = {
        "simulated": "Simulado (carteira local)",
        "demo": f"{execution_environment} (ordens de teste)",
    }
    selected_mode = st.radio(
        "Modo",
        options=list(mode_options.keys()),
        format_func=lambda mode: mode_options[mode],
        horizontal=True,
        index=0 if settings_obj.execution_mode == "simulated" else 1,
        key="execution_mode_radio",
        disabled=execution_context_locked,
    )
    if selected_mode != settings_obj.execution_mode:
        try:
            database.set_execution_mode(selected_mode)
        except ValueError as exc:
            st.error(str(exc))
        else:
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
                f"Conecte as chaves da {execution_environment} antes de ativar ordens."
            )
        st.warning(
            f"No modo {execution_environment} o robô envia ordens MARKET para a "
            "conta de teste ativa (saldo de teste, sem dinheiro real)."
        )
    else:
        st.info(
            "No modo simulado as operações ficam apenas na carteira local do app e "
            "não são enviadas para a Binance. Se houver conta conectada, taxas e spread "
            "são estimados com dados atuais; sem conexão, ou se a consulta falhar, o "
            "resultado pode não incluir esses custos."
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
                disabled=execution_context_locked,
            )
            api_secret = st.text_input(
                "API Secret",
                value=current_secret,
                type="password",
                placeholder="Cole sua API Secret aqui",
                disabled=execution_context_locked,
            )

            submitted = st.form_submit_button(
                "Salvar e testar",
                type="primary",
                use_container_width=True,
                disabled=execution_context_locked,
            )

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
                test_settings = replace(
                    settings_obj,
                    binance_api_key=clean_key,
                    binance_api_secret=clean_secret,
                    binance_environment="demo",
                )
            else:
                test_settings = replace(
                    settings_obj,
                    binance_testnet_api_key=clean_key,
                    binance_testnet_api_secret=clean_secret,
                    binance_environment="testnet",
                )

            with st.spinner("Testando conexão..."):
                result = BinanceClient(test_settings).test_connection()

            checked_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

            if result["success"]:
                if selected_environment == "demo":
                    final_settings = replace(
                        settings_obj,
                        binance_api_key=clean_key,
                        binance_api_secret=clean_secret,
                        binance_connected=True,
                        binance_can_trade=result.get("can_trade", False),
                        binance_last_checked_at=checked_at,
                        binance_environment="demo",
                    )
                else:
                    final_settings = replace(
                        settings_obj,
                        binance_testnet_api_key=clean_key,
                        binance_testnet_api_secret=clean_secret,
                        binance_testnet_connected=True,
                        binance_testnet_can_trade=result.get("can_trade", False),
                        binance_testnet_last_checked_at=checked_at,
                        binance_environment="testnet",
                    )

                database.save_settings(final_settings)
                st.session_state.pop("dashboard_data", None)
                logger.info(f"Chaves do {environment_label} salvas e testadas com sucesso")
                if result.get("can_trade"):
                    st.session_state["settings_flash"] = (
                        "success",
                        "Conexão estabelecida com sucesso e com permissão de negociação.",
                    )
                else:
                    st.session_state["settings_flash"] = (
                        "warning",
                        "Conexão de leitura estabelecida, mas a chave não pode negociar.",
                    )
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
                final_settings = replace(
                    settings_obj,
                    binance_api_key="",
                    binance_api_secret="",
                    binance_connected=False,
                    binance_can_trade=False,
                    binance_last_checked_at="",
                    binance_environment="demo",
                )
            else:
                final_settings = replace(
                    settings_obj,
                    binance_testnet_api_key="",
                    binance_testnet_api_secret="",
                    binance_testnet_connected=False,
                    binance_testnet_can_trade=False,
                    binance_testnet_last_checked_at="",
                    binance_environment="testnet",
                )

            database.save_settings(final_settings)
            st.session_state.pop("dashboard_data", None)
            st.session_state["settings_flash"] = ("info", "Chaves removidas")
            st.rerun()

    _storage_and_restart_controls(database, open_positions)
