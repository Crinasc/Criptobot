"""Página Dashboard - Visão geral da carteira e mercado."""

from html import escape

import streamlit as st

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Settings
from cryptobot_lab.theme import (
    allocation_card,
    empty_state,
    feature_grid,
    kv_card,
    render_html,
    section_header,
    ticker_bar,
)


def _show_connection_error(result: dict) -> None:
    st.error(f"Não foi possível consultar a conta: {result.get('message', 'erro desconhecido')}")
    code = result.get("error_code")
    if code == -2015:
        st.warning(
            "Chave inválida, bloqueada por IP ou criada fora do ambiente selecionado. "
            "Confira as permissões de leitura da chave."
        )
    elif code == -1022:
        st.warning("API Secret inválida. Copie novamente a chave do tipo HMAC.")
    elif code == -1021:
        st.warning("Relógio do sistema fora de sincronia com a Binance. Sincronize o horário e tente de novo.")


def dashboard(settings: Settings, database: Database) -> None:
    """Dashboard principal."""
    st.title("Dashboard")

    environment_label = (
        "Binance Spot Demo (demo.binance.com)"
        if settings.binance_environment == "demo"
        else "Binance Testnet (testnet.binance.vision)"
    )
    st.caption(f"Mercado, carteira simulada e estratégias no {environment_label} — sem dinheiro real.")

    if settings.binance_environment == "demo":
        connected = bool(settings.binance_connected and settings.binance_api_key)
    else:
        connected = bool(settings.binance_testnet_connected and settings.binance_testnet_api_key)

    wallet = database.load_wallet()
    strategies = database.load_strategies()
    active_strategies = [strategy for strategy in strategies if strategy.enabled]

    if not connected and not active_strategies:
        empty_state(
            "🔌",
            "Conta ainda não conectada",
            f"Conecte suas chaves do {environment_label} para acompanhar o mercado e ativar estratégias.",
            "Abra Configurações e salve suas chaves API",
        )
        section_header("Primeiros passos", "O que liberar no dashboard")
        feature_grid(
            [
                {
                    "icon": "🔑",
                    "title": "Conectar a Binance",
                    "description": "Salve as chaves de leitura do ambiente Demo ou Testnet.",
                    "tag": "",
                },
                {
                    "icon": "📈",
                    "title": "Acompanhar o mercado",
                    "description": "Cotação, variação e volume do BTC/USDT em tempo real.",
                    "tag": "",
                },
                {
                    "icon": "🧪",
                    "title": "Ativar estratégias",
                    "description": "O motor simula entradas e saídas sem dinheiro real.",
                    "tag": "",
                },
            ]
        )
        return

    action_col, info_col = st.columns([1, 3], vertical_alignment="center")
    if action_col.button("Atualizar dados", type="primary", width="stretch"):
        st.session_state.pop("dashboard_data", None)
    info_col.caption("Os dados da conta e do mercado são consultados sob demanda.")

    data = None
    if connected:
        if "dashboard_data" not in st.session_state:
            with st.spinner("Consultando Binance..."):
                st.session_state["dashboard_data"] = BinanceClient(settings).get_dashboard_snapshot()

        result = st.session_state.get("dashboard_data", {})
        if result.get("success"):
            data = result["data"]
        else:
            _show_connection_error(result)

    if data:
        ticker = data.get("ticker_24h")
        if ticker:
            section_header("Mercado", "BTC/USDT no ambiente selecionado")
            ticker_bar(ticker)

        usdt = data["balances"]["USDT"]
        btc = data["balances"]["BTC"]
        btc_price = data.get("btc_usdt_price") or 0.0
        can_trade = data.get("can_trade", False)

        section_header("Conta Binance", "Saldos e permissões do ambiente de teste")
        account_1, account_2, account_3 = st.columns(3, gap="medium")
        account_1.metric("Saldo USDT (Demo)", f"$ {usdt['total']:,.2f}")
        account_1.caption(f"Disponível: {usdt['free']:,.2f} • Em ordem: {usdt['locked']:,.2f}")
        account_2.metric("Saldo BTC (Demo)", f"{btc['total']:.8f} BTC")
        account_2.caption(f"Disponível: {btc['free']:.8f} • Em ordem: {btc['locked']:.8f}")
        account_3.metric("Negociação (Trade)", "Liberada" if can_trade else "Bloqueada")
        account_3.caption("Permissão Spot & Margin Trading")

        estimated_total = None
        if btc_price:
            estimated_total = usdt["total"] + (btc["total"] * btc_price)

        if estimated_total is not None:
            detail_col, chart_col = st.columns([1, 1.25], gap="medium")
            with detail_col:
                kv_card(
                    "Resumo da conta",
                    "Visão consolidada do ambiente",
                    [
                        ("Ambiente", "Demo" if settings.binance_environment == "demo" else "Testnet"),
                        ("Negociação Spot", "Liberada" if can_trade else "Bloqueada"),
                        ("Cotação BTC/USDT", f"$ {btc_price:,.2f}"),
                        ("Patrimônio estimado", f"$ {estimated_total:,.2f}"),
                    ],
                    tag="USDT + BTC",
                )
            with chart_col:
                btc_value = btc["total"] * btc_price
                usdt_value = usdt["total"]
                allocation_card(
                    [
                        {
                            "label": "USDT",
                            "value": f"$ {usdt_value:,.2f}",
                            "percent": (usdt_value / estimated_total) * 100,
                            "color": "#26A17B",
                        },
                        {
                            "label": "BTC",
                            "value": f"$ {btc_value:,.2f}",
                            "percent": (btc_value / estimated_total) * 100,
                            "color": "#F7931A",
                        },
                    ],
                    title="Distribuição da conta",
                    subtitle="Participação por ativo",
                )

    section_header("Carteira simulada", "Resultado consolidado do motor de estratégias")
    wallet_1, wallet_2, wallet_3, wallet_4 = st.columns(4, gap="medium")
    wallet_1.metric("Capital Inicial", f"$ {wallet.initial_capital:,.2f}")
    wallet_2.metric("Saldo Disponível", f"$ {wallet.available_balance:,.2f}")
    wallet_3.metric("Capital Investido", f"$ {wallet.invested_capital:,.2f}")
    wallet_4.metric("Patrimônio Total", f"$ {wallet.total_equity:,.2f}")

    wallet_5, wallet_6, wallet_7 = st.columns(3, gap="medium")
    wallet_5.metric("P&L Realizado", f"$ {wallet.realized_pnl:,.2f}")
    wallet_6.metric("P&L Não Realizado", f"$ {wallet.unrealized_pnl:,.2f}")
    returns = (
        ((wallet.total_equity - wallet.initial_capital) / wallet.initial_capital) * 100
        if wallet.initial_capital > 0
        else 0.0
    )
    wallet_7.metric("Retorno Total", f"{returns:+.2f}%")

    section_header("Posições em aberto", "Operações gerenciadas pelo motor de estratégias")
    has_positions = False
    for strategy in active_strategies:
        position = database.get_open_position(strategy.id)
        if not position:
            continue

        has_positions = True
        if position.side == "long":
            pnl = (position.current_price - position.avg_entry_price) * position.quantity - position.fees_paid
            side_label, chip_class = "LONG", "bn-side-buy"
        else:
            pnl = (position.avg_entry_price - position.current_price) * position.quantity - position.fees_paid
            side_label, chip_class = "SHORT", "bn-side-sell"

        with st.container(border=True):
            pnl_class = "bn-green" if pnl >= 0 else "bn-red"
            render_html(
                f"""
                <div class="bn-strategy-head">
                    <div>
                        <div class="bn-strategy-name">{escape(strategy.name)}</div>
                        <div class="bn-card-sub">
                            {escape(strategy.symbol)} • {position.quantity:.6f} BTC •
                            entrada $ {position.avg_entry_price:,.2f} • atual $ {position.current_price:,.2f}
                        </div>
                    </div>
                    <div class="bn-position-right">
                        <span class="bn-side-chip {chip_class}">{side_label}</span>
                        <div class="bn-position-pnl">
                            <div class="bn-stat-label">P&amp;L</div>
                            <div class="bn-pnl-value {pnl_class}">$ {pnl:,.2f}</div>
                        </div>
                    </div>
                </div>
                """
            )

    if not has_positions:
        render_html(
            """
            <div class="bn-note">
                Nenhuma posição aberta no momento. O motor aguarda o próximo sinal da estratégia.
            </div>
            """
        )
