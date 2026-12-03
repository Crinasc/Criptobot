"""Tema visual inspirado na interface escura da Binance.

Este módulo cuida apenas da camada visual: folha de estilo global e pequenos
blocos HTML reutilizáveis. Nenhuma regra de negócio fica aqui.
"""

from html import escape

import streamlit as st


BINANCE_CSS = """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

    :root {
        --bn-bg: #0B0E11;
        --bn-panel: #181A20;
        --bn-panel-2: #1E2329;
        --bn-border: #2B3139;
        --bn-border-soft: #23272E;
        --bn-text: #EAECEF;
        --bn-muted: #848E9C;
        --bn-yellow: #F0B90B;
        --bn-yellow-soft: #FCD535;
        --bn-green: #0ECB81;
        --bn-red: #F6465D;
    }

    /* Tipografia (sem afetar fontes de ícones do Streamlit) */
    .stApp,
    .stApp p,
    .stApp li,
    .stApp label,
    .stApp input,
    .stApp textarea,
    .stApp button,
    .stApp h1,
    .stApp h2,
    .stApp h3,
    .stApp h4,
    .stApp h5,
    .stApp h6 {
        font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
    }

    .stApp {
        background:
            radial-gradient(1100px 520px at 88% -12%, rgba(240, 185, 11, 0.06), transparent 55%),
            var(--bn-bg);
        color: var(--bn-text);
    }

    /* Remove o chrome padrão do Streamlit (mantendo o botão de reabrir a sidebar) */
    #MainMenu,
    footer,
    [data-testid="stDecoration"],
    [data-testid="stStatusWidget"] {
        display: none !important;
    }
    header[data-testid="stHeader"] {
        background: transparent;
        height: 2rem;
    }
    /* A toolbar só é renderizada com a sidebar recolhida e contém o botão de reabrir */
    [data-testid="stToolbar"] {
        background: transparent !important;
        padding: 0 !important;
    }
    [data-testid="stToolbar"] [data-testid="stExpandSidebarButton"] {
        margin: 0.18rem 0 0 0.45rem;
        background: rgba(24, 26, 32, 0.92) !important;
        border: 1px solid var(--bn-border) !important;
        border-radius: 6px !important;
        color: var(--bn-yellow) !important;
    }
    [data-testid="stToolbar"] [data-testid="stExpandSidebarButton"]:hover {
        border-color: var(--bn-yellow) !important;
        background: var(--bn-panel-2) !important;
    }
    [data-testid="stToolbar"] [data-testid="stExpandSidebarButton"] span {
        color: var(--bn-yellow) !important;
    }

    [data-testid="stMainBlockContainer"],
    .block-container {
        max-width: 1280px;
        padding-top: 1.4rem;
        padding-bottom: 3rem;
    }
    [data-testid="stVerticalBlock"] {
        gap: 0.85rem;
    }

    /* Tipografia de página */
    .stApp h1 {
        font-size: 1.78rem !important;
        font-weight: 700 !important;
        letter-spacing: -0.02em;
        color: var(--bn-text) !important;
        padding-left: 0.75rem;
        border-left: 3px solid var(--bn-yellow);
        line-height: 1.2;
        margin: 0 0 0.15rem !important;
    }
    .stApp h2 {
        font-size: 1.18rem !important;
        font-weight: 600 !important;
        color: var(--bn-text) !important;
        letter-spacing: -0.01em;
    }
    .stApp h3 {
        font-size: 1rem !important;
        font-weight: 600 !important;
        color: var(--bn-text) !important;
    }
    .stApp p,
    .stApp li {
        color: var(--bn-text);
    }
    [data-testid="stCaptionContainer"] p,
    .stApp .stCaption {
        color: var(--bn-muted) !important;
        font-size: 0.8rem !important;
        line-height: 1.5;
    }
    .stApp a {
        color: var(--bn-yellow) !important;
        text-decoration: none;
    }
    .stApp a:hover {
        text-decoration: underline;
    }
    hr,
    [data-testid="stDivider"] {
        border-color: var(--bn-border) !important;
    }

    /* Barra lateral */
    section[data-testid="stSidebar"] {
        background: #0E1116;
        border-right: 1px solid var(--bn-border);
    }
    section[data-testid="stSidebar"] > div {
        background: #0E1116;
    }
    section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
        padding-top: 0.35rem;
    }
    section[data-testid="stSidebar"] [data-testid="stSidebarHeader"] {
        padding: 0.35rem 0.5rem 0;
        min-height: 0;
    }
    section[data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button {
        color: var(--bn-muted);
        border-radius: 6px;
    }
    section[data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {
        color: var(--bn-muted) !important;
        font-size: 0.66rem !important;
        font-weight: 700 !important;
        letter-spacing: 0.1em;
        text-transform: uppercase;
        margin-bottom: 0.25rem;
    }
    section[data-testid="stSidebar"] [data-testid="stRadioGroup"] {
        gap: 0.15rem;
    }
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"] {
        width: 100%;
        padding: 0.55rem 0.7rem;
        border-radius: 6px;
        border-left: 2px solid transparent;
        transition: background 120ms ease, border-color 120ms ease;
        cursor: pointer;
    }
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover {
        background: var(--bn-panel);
    }
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked) {
        background: rgba(240, 185, 11, 0.1);
        border-left-color: var(--bn-yellow);
    }
    /* Esconde o círculo padrão do rádio e usa a linha inteira como item de menu */
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child {
        display: none;
    }
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"] p {
        color: #C7CDD6 !important;
        font-size: 0.9rem !important;
        font-weight: 500;
    }
    section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked) p {
        color: var(--bn-yellow) !important;
        font-weight: 600;
    }

    /* Botões */
    .stApp [data-testid="stBaseButton-primary"],
    .stApp [data-testid="stBaseButton-primaryFormSubmit"],
    .stApp [data-testid="stFormSubmitButton"] > button {
        background: var(--bn-yellow) !important;
        border: 1px solid var(--bn-yellow) !important;
        color: #0B0E11 !important;
        border-radius: 6px !important;
        font-weight: 600 !important;
        font-size: 0.86rem !important;
    }
    .stApp [data-testid="stBaseButton-primary"]:hover,
    .stApp [data-testid="stBaseButton-primaryFormSubmit"]:hover,
    .stApp [data-testid="stFormSubmitButton"] > button:hover {
        background: var(--bn-yellow-soft) !important;
        border-color: var(--bn-yellow-soft) !important;
        color: #0B0E11 !important;
    }
    .stApp [data-testid="stBaseButton-secondary"] {
        background: transparent !important;
        border: 1px solid var(--bn-border) !important;
        color: var(--bn-text) !important;
        border-radius: 6px !important;
        font-weight: 600 !important;
        font-size: 0.86rem !important;
    }
    .stApp [data-testid="stBaseButton-secondary"]:hover {
        border-color: var(--bn-yellow) !important;
        color: var(--bn-yellow) !important;
    }

    /* Cards de métricas */
    .stApp [data-testid="stMetric"] {
        position: relative;
        background: linear-gradient(180deg, var(--bn-panel-2) 0%, var(--bn-panel) 100%);
        border: 1px solid var(--bn-border);
        border-radius: 10px;
        padding: 0.9rem 1rem 0.95rem;
        overflow: hidden;
    }
    .stApp [data-testid="stMetric"]::before {
        content: "";
        position: absolute;
        inset: 0 0 auto 0;
        height: 2px;
        background: linear-gradient(90deg, var(--bn-yellow), transparent 72%);
        opacity: 0.8;
    }
    .stApp [data-testid="stMetricLabel"] p {
        color: var(--bn-muted) !important;
        font-size: 0.7rem !important;
        font-weight: 600 !important;
        letter-spacing: 0.05em;
        text-transform: uppercase;
    }
    .stApp [data-testid="stMetricValue"] {
        color: var(--bn-text) !important;
        font-size: 1.35rem !important;
        font-weight: 700 !important;
        letter-spacing: -0.01em;
    }
    .stApp [data-testid="stMetricDelta"] {
        font-size: 0.8rem !important;
        font-weight: 600 !important;
    }

    /* Containers (st.container) viram cards discretos */
    .stApp [data-testid="stLayoutWrapper"]:has(> [data-testid="stVerticalBlock"]) {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border) !important;
        border-radius: 12px !important;
        padding: 1.05rem 1.15rem;
    }
    .stApp [data-testid="stLayoutWrapper"] > [data-testid="stVerticalBlock"] {
        border: 0 !important;
        background: transparent !important;
        padding: 0 !important;
        gap: 0.7rem;
    }

    /* Formulários */
    .stApp [data-testid="stForm"] {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border);
        border-radius: 12px;
        padding: 1.25rem 1.3rem 1.2rem;
    }
    .stApp [data-testid="stWidgetLabel"] p {
        color: #C7CDD6 !important;
        font-size: 0.8rem !important;
        font-weight: 600 !important;
    }
    .stApp [data-baseweb="input"],
    .stApp [data-baseweb="base-input"],
    .stApp [data-baseweb="select"] > div,
    .stApp [data-baseweb="textarea"] {
        background-color: var(--bn-bg) !important;
        border: 1px solid var(--bn-border) !important;
        border-radius: 6px !important;
    }
    .stApp [data-baseweb="input"]:focus-within,
    .stApp [data-baseweb="base-input"]:focus-within,
    .stApp [data-baseweb="select"] > div:focus-within,
    .stApp [data-baseweb="textarea"]:focus-within {
        border-color: var(--bn-yellow) !important;
        box-shadow: 0 0 0 1px rgba(240, 185, 11, 0.3) !important;
    }
    .stApp input[type="text"],
    .stApp input[type="password"],
    .stApp input[type="number"],
    .stApp textarea {
        color: var(--bn-text) !important;
        background: transparent !important;
    }
    .stApp input::placeholder,
    .stApp textarea::placeholder {
        color: #5E6673 !important;
    }

    /* Alertas */
    .stApp [data-testid="stAlert"] {
        border-radius: 8px;
    }
    .stApp [data-testid="stAlertContainer"] {
        background: #14171C !important;
        border: 1px solid var(--bn-border) !important;
        border-left-width: 3px !important;
        border-radius: 8px !important;
        color: var(--bn-text) !important;
    }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) [data-testid="stAlertContainer"] {
        border-left-color: var(--bn-green) !important;
    }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) [data-testid="stAlertContainer"] {
        border-left-color: var(--bn-yellow) !important;
    }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) [data-testid="stAlertContainer"] {
        border-left-color: var(--bn-red) !important;
    }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) [data-testid="stAlertContainer"] {
        border-left-color: var(--bn-muted) !important;
    }

    /* Expander */
    .stApp [data-testid="stExpander"] {
        background: #0F1216;
        border: 1px solid var(--bn-border) !important;
        border-radius: 8px !important;
        overflow: hidden;
    }
    .stApp [data-testid="stExpander"] details {
        background: transparent !important;
        border: none !important;
    }
    .stApp [data-testid="stExpander"] summary {
        padding: 0.55rem 0.85rem;
        font-weight: 600;
        color: var(--bn-text);
    }
    .stApp [data-testid="stExpander"] summary:hover {
        color: var(--bn-yellow) !important;
    }
    .stApp [data-testid="stExpanderDetails"] {
        padding: 0.25rem 0.9rem 0.85rem;
    }

    /* Código */
    .stApp code {
        color: var(--bn-yellow) !important;
        background: rgba(240, 185, 11, 0.1) !important;
        border-radius: 4px;
        padding: 0.1rem 0.3rem;
    }
    .stApp pre,
    .stApp [data-testid="stCode"] {
        background: var(--bn-panel) !important;
        border: 1px solid var(--bn-border) !important;
        border-radius: 8px !important;
    }
    .stApp [data-testid="stJson"] {
        background: var(--bn-panel-2) !important;
        border: 1px solid var(--bn-border) !important;
        border-radius: 8px !important;
    }

    /* Scrollbar */
    .stApp ::-webkit-scrollbar {
        width: 10px;
        height: 10px;
    }
    .stApp ::-webkit-scrollbar-track {
        background: transparent;
    }
    .stApp ::-webkit-scrollbar-thumb {
        background: var(--bn-border);
        border-radius: 6px;
    }

    /* ------------------------------------------------------------------ */
    /* Componentes próprios                                                */
    /* ------------------------------------------------------------------ */

    .bn-topbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
        flex-wrap: wrap;
        padding: 0.55rem 0.85rem;
        margin-bottom: 1.15rem;
        background: rgba(24, 26, 32, 0.72);
        border: 1px solid var(--bn-border);
        border-radius: 8px;
        backdrop-filter: blur(8px);
    }
    .bn-topbar-left,
    .bn-topbar-right {
        display: flex;
        align-items: center;
        gap: 0.6rem;
        flex-wrap: wrap;
    }
    .bn-pair-chip {
        font-size: 0.9rem;
        font-weight: 700;
        color: var(--bn-text);
        letter-spacing: -0.01em;
    }
    .bn-topbar-note {
        color: var(--bn-muted);
        font-size: 0.72rem;
    }
    .bn-env-chip,
    .bn-badge {
        display: inline-block;
        font-size: 0.66rem;
        font-weight: 700;
        letter-spacing: 0.05em;
        text-transform: uppercase;
        color: var(--bn-yellow);
        background: rgba(240, 185, 11, 0.12);
        border: 1px solid rgba(240, 185, 11, 0.32);
        padding: 0.12rem 0.42rem;
        border-radius: 4px;
        vertical-align: middle;
    }
    .bn-env-chip {
        color: #C7CDD6;
        background: var(--bn-panel-2);
        border-color: var(--bn-border);
    }
    .bn-conn {
        display: inline-flex;
        align-items: center;
        gap: 0.4rem;
        font-size: 0.75rem;
        font-weight: 600;
        color: var(--bn-green);
    }
    .bn-conn.is-off {
        color: var(--bn-muted);
    }
    .bn-conn-dot {
        width: 7px;
        height: 7px;
        border-radius: 50%;
        background: currentColor;
        box-shadow: 0 0 0 3px rgba(14, 203, 129, 0.14);
    }
    .bn-conn.is-off .bn-conn-dot {
        box-shadow: 0 0 0 3px rgba(132, 142, 156, 0.14);
    }

    /* Marca da sidebar */
    .bn-brand-row {
        display: flex;
        align-items: center;
        gap: 0.65rem;
        padding-bottom: 0.85rem;
        margin-bottom: 0.85rem;
        border-bottom: 1px solid var(--bn-border);
    }
    .bn-logo {
        width: 34px;
        height: 34px;
        display: flex;
        align-items: center;
        justify-content: center;
        border-radius: 8px;
        background: var(--bn-yellow);
        color: #0B0E11;
        font-size: 1rem;
        font-weight: 700;
    }
    .bn-brand {
        font-size: 0.97rem;
        font-weight: 700;
        color: var(--bn-text) !important;
        letter-spacing: 0.03em;
        line-height: 1.1;
    }
    .bn-sub {
        font-size: 0.68rem;
        color: var(--bn-muted) !important;
        margin-top: 0.2rem;
    }

    /* Status na sidebar */
    .bn-side-card {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border);
        border-radius: 8px;
        padding: 0.8rem 0.85rem;
    }
    .bn-side-label {
        font-size: 0.62rem;
        font-weight: 700;
        letter-spacing: 0.09em;
        text-transform: uppercase;
        color: var(--bn-muted);
        margin-bottom: 0.25rem;
    }
    .bn-side-value {
        font-size: 0.82rem;
        font-weight: 600;
        color: var(--bn-text);
        margin-bottom: 0.55rem;
    }
    .bn-status-pill {
        display: inline-flex;
        align-items: center;
        gap: 0.35rem;
        padding: 0.26rem 0.55rem;
        border-radius: 5px;
        font-size: 0.72rem;
        font-weight: 600;
        border: 1px solid var(--bn-border);
        background: var(--bn-bg);
        color: var(--bn-muted);
    }
    .bn-status-pill.is-on {
        color: var(--bn-green);
        border-color: rgba(14, 203, 129, 0.28);
        background: rgba(14, 203, 129, 0.08);
    }
    .bn-side-foot {
        margin-top: 0.85rem;
        font-size: 0.66rem;
        color: #5E6673;
        line-height: 1.5;
    }

    /* Cabeçalho de seção */
    .bn-section {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: 1rem;
        margin: 1.2rem 0 0.55rem;
        padding-bottom: 0.5rem;
        border-bottom: 1px solid var(--bn-border-soft);
    }
    .bn-section-title {
        font-size: 1rem;
        font-weight: 600;
        color: var(--bn-text);
    }
    .bn-section-sub {
        font-size: 0.76rem;
        color: var(--bn-muted);
    }

    /* Faixa de mercado */
    .bn-ticker {
        display: flex;
        align-items: stretch;
        justify-content: space-between;
        gap: 1.4rem;
        flex-wrap: wrap;
        background: linear-gradient(180deg, var(--bn-panel-2) 0%, var(--bn-panel) 100%);
        border: 1px solid var(--bn-border);
        border-radius: 12px;
        padding: 1.05rem 1.2rem;
        margin: 0.2rem 0 0.4rem;
    }
    .bn-ticker-main {
        display: flex;
        align-items: center;
        gap: 1.6rem;
        flex-wrap: wrap;
    }
    .bn-pair {
        font-size: 1.22rem;
        font-weight: 700;
        color: var(--bn-text);
        letter-spacing: -0.01em;
    }
    .bn-ticker-sub {
        color: var(--bn-muted);
        font-size: 0.72rem;
        margin-top: 0.18rem;
    }
    .bn-ticker-stats {
        display: flex;
        align-items: center;
        gap: 1.9rem;
        flex-wrap: wrap;
    }
    .bn-stat-label {
        font-size: 0.68rem;
        color: var(--bn-muted);
        text-transform: uppercase;
        letter-spacing: 0.06em;
        margin-bottom: 0.15rem;
    }
    .bn-stat-value {
        font-size: 0.9rem;
        font-weight: 600;
        color: var(--bn-text);
    }
    .bn-price {
        font-size: 1.4rem;
        font-weight: 700;
        letter-spacing: -0.02em;
        line-height: 1.15;
    }
    .bn-green { color: var(--bn-green) !important; }
    .bn-red { color: var(--bn-red) !important; }
    .bn-change {
        display: inline-block;
        padding: 0.16rem 0.45rem;
        border-radius: 4px;
        font-size: 0.8rem;
        font-weight: 600;
    }
    .bn-change.is-up {
        color: var(--bn-green);
        background: rgba(14, 203, 129, 0.12);
    }
    .bn-change.is-down {
        color: var(--bn-red);
        background: rgba(246, 70, 93, 0.12);
    }

    /* Cards HTML */
    .bn-card {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border);
        border-radius: 12px;
        padding: 1.05rem 1.15rem;
        margin: 0.35rem 0 0.55rem;
    }
    .bn-card-head {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: 1rem;
        margin-bottom: 0.8rem;
    }
    .bn-card-title {
        font-size: 0.96rem;
        font-weight: 600;
        color: var(--bn-text);
    }
    .bn-card-sub {
        font-size: 0.74rem;
        color: var(--bn-muted);
        margin-top: 0.15rem;
    }
    .bn-tag {
        font-size: 0.66rem;
        font-weight: 600;
        color: var(--bn-muted);
        background: var(--bn-panel-2);
        border: 1px solid var(--bn-border);
        padding: 0.12rem 0.44rem;
        border-radius: 4px;
        white-space: nowrap;
    }
    .bn-kv-list {
        display: flex;
        flex-direction: column;
    }
    .bn-kv {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
        padding: 0.5rem 0;
        border-bottom: 1px solid var(--bn-border-soft);
    }
    .bn-kv:last-child {
        border-bottom: none;
    }
    .bn-kv-label {
        color: var(--bn-muted);
        font-size: 0.79rem;
    }
    .bn-kv-value {
        color: var(--bn-text);
        font-size: 0.83rem;
        font-weight: 600;
    }
    .bn-note {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border);
        border-radius: 10px;
        padding: 0.9rem 1rem;
        color: var(--bn-muted);
        font-size: 0.8rem;
        line-height: 1.5;
    }

    /* Estado vazio */
    .bn-empty {
        text-align: center;
        background:
            radial-gradient(420px 180px at 50% 0%, rgba(240, 185, 11, 0.07), transparent 70%),
            var(--bn-panel);
        border: 1px dashed var(--bn-border);
        border-radius: 12px;
        padding: 2.1rem 1.5rem;
        margin: 0.5rem 0 0.9rem;
    }
    .bn-empty-icon {
        font-size: 1.6rem;
        width: 50px;
        height: 50px;
        line-height: 50px;
        margin: 0 auto 0.75rem;
        border-radius: 50%;
        background: var(--bn-panel-2);
        border: 1px solid var(--bn-border);
    }
    .bn-empty-title {
        font-size: 1.02rem;
        font-weight: 600;
        color: var(--bn-text);
        margin-bottom: 0.3rem;
    }
    .bn-empty-text {
        font-size: 0.84rem;
        color: var(--bn-muted);
        max-width: 540px;
        margin: 0 auto;
        line-height: 1.55;
    }
    .bn-empty-hint {
        display: inline-block;
        margin-top: 0.85rem;
        font-size: 0.7rem;
        color: var(--bn-yellow);
        background: rgba(240, 185, 11, 0.1);
        border: 1px solid rgba(240, 185, 11, 0.28);
        border-radius: 4px;
        padding: 0.2rem 0.55rem;
    }

    /* Grade de recursos */
    .bn-feature-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
        gap: 0.75rem;
        margin-top: 0.4rem;
    }
    .bn-feature {
        background: var(--bn-panel);
        border: 1px solid var(--bn-border);
        border-radius: 10px;
        padding: 0.95rem 1rem;
    }
    .bn-feature-top {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 0.75rem;
        margin-bottom: 0.5rem;
    }
    .bn-feature-icon { font-size: 1.05rem; }
    .bn-feature-title {
        font-size: 0.86rem;
        font-weight: 600;
        color: var(--bn-text);
        margin-bottom: 0.2rem;
    }
    .bn-feature-text {
        font-size: 0.75rem;
        color: var(--bn-muted);
        line-height: 1.5;
    }
    .bn-soon {
        font-size: 0.6rem;
        font-weight: 700;
        letter-spacing: 0.05em;
        text-transform: uppercase;
        color: var(--bn-yellow);
        background: rgba(240, 185, 11, 0.1);
        border: 1px solid rgba(240, 185, 11, 0.25);
        border-radius: 4px;
        padding: 0.1rem 0.4rem;
        white-space: nowrap;
    }

    /* Alocação / barras */
    .bn-alloc-row {
        margin-bottom: 0.8rem;
    }
    .bn-alloc-row:last-child {
        margin-bottom: 0;
    }
    .bn-alloc-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
        font-size: 0.79rem;
        margin-bottom: 0.32rem;
    }
    .bn-alloc-label { color: #C7CDD6; font-weight: 500; }
    .bn-alloc-value { color: var(--bn-text); font-weight: 600; }
    .bn-alloc-track {
        height: 6px;
        border-radius: 999px;
        background: var(--bn-panel-2);
        overflow: hidden;
    }
    .bn-alloc-fill {
        height: 100%;
        border-radius: 999px;
    }

    /* Estratégias e operações */
    .bn-strategy-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
    }
    .bn-strategy-name {
        font-size: 1.02rem;
        font-weight: 700;
        color: var(--bn-text);
        letter-spacing: -0.01em;
    }
    .bn-side-chip {
        display: inline-block;
        padding: 0.18rem 0.45rem;
        border-radius: 4px;
        font-size: 0.65rem;
        font-weight: 700;
        letter-spacing: 0.04em;
        white-space: nowrap;
    }
    .bn-side-buy {
        color: var(--bn-green);
        background: rgba(14, 203, 129, 0.12);
        border: 1px solid rgba(14, 203, 129, 0.24);
    }
    .bn-side-sell {
        color: var(--bn-red);
        background: rgba(246, 70, 93, 0.12);
        border: 1px solid rgba(246, 70, 93, 0.24);
    }
    .bn-position-right {
        display: flex;
        align-items: center;
        gap: 1.2rem;
    }
    .bn-position-pnl {
        text-align: right;
        min-width: 92px;
    }
    .bn-pnl-value {
        font-size: 1.05rem;
        font-weight: 700;
        letter-spacing: -0.01em;
    }

    /* Rodapé */
    .bn-footer {
        margin-top: 2.2rem;
        padding-top: 0.9rem;
        border-top: 1px solid var(--bn-border);
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
        flex-wrap: wrap;
        font-size: 0.68rem;
        color: var(--bn-muted);
    }

    @media (max-width: 900px) {
        .bn-ticker {
            flex-direction: column;
            gap: 1rem;
        }
        .bn-ticker-stats {
            gap: 1.2rem;
        }
        .bn-topbar-note {
            display: none;
        }
    }
</style>
"""


def render_html(markup: str) -> None:
    """Renderiza HTML compactado, evitando que a indentação vire bloco de código."""
    compact = " ".join(line.strip() for line in markup.strip().splitlines())
    st.markdown(compact, unsafe_allow_html=True)


def apply_theme() -> None:
    """Injeta a folha de estilo com a paleta da Binance."""
    st.markdown(BINANCE_CSS, unsafe_allow_html=True)


def _environment_label(environment: str) -> str:
    return "Binance Spot Demo" if environment == "demo" else "Binance Testnet"


def top_bar(environment: str = "demo", connected: bool = False) -> None:
    """Barra superior global, no estilo do cabeçalho Spot da Binance."""
    environment_label = "Demo" if environment == "demo" else "Testnet"
    status_class = "bn-conn" if connected else "bn-conn is-off"
    status_text = "Conectado" if connected else "Desconectado"
    render_html(
        f"""
        <div class="bn-topbar">
            <div class="bn-topbar-left">
                <span class="bn-pair-chip">BTC/USDT</span>
                <span class="bn-badge">Spot</span>
                <span class="bn-env-chip">{escape(environment_label)}</span>
            </div>
            <div class="bn-topbar-right">
                <span class="{status_class}"><span class="bn-conn-dot"></span>{status_text}</span>
                <span class="bn-topbar-note">Localhost • Sem dinheiro real</span>
            </div>
        </div>
        """
    )


def sidebar_header(title: str, subtitle: str) -> None:
    """Cabeçalho de marca da barra lateral."""
    render_html(
        f"""
        <div class="bn-brand-row">
            <div class="bn-logo">◆</div>
            <div>
                <div class="bn-brand">{escape(title)}</div>
                <div class="bn-sub">{escape(subtitle)}</div>
            </div>
        </div>
        """
    )


def connection_status(connected: bool, environment: str) -> None:
    """Mostra o ambiente ativo e o status de conexão na barra lateral."""
    environment_label = _environment_label(environment)
    pill_class = "bn-status-pill is-on" if connected else "bn-status-pill"
    status_text = "Conectado" if connected else "Desconectado"
    render_html(
        f"""
        <div class="bn-side-card">
            <div class="bn-side-label">Ambiente</div>
            <div class="bn-side-value">{escape(environment_label)}</div>
            <span class="{pill_class}">● {status_text}</span>
        </div>
        <div class="bn-side-foot">
            Carteira simulada e dados de mercado.<br>
            Nenhuma ordem real é enviada.
        </div>
        """
    )


def section_header(title: str, subtitle: str = "") -> None:
    """Cabeçalho de seção discreto, no estilo Binance."""
    subtitle_html = f'<span class="bn-section-sub">{escape(subtitle)}</span>' if subtitle else ""
    render_html(
        f"""
        <div class="bn-section">
            <span class="bn-section-title">{escape(title)}</span>
            {subtitle_html}
        </div>
        """
    )


def ticker_bar(ticker: dict | None) -> None:
    """Faixa de mercado do BTC/USDT no estilo Spot da Binance."""
    if not ticker:
        return

    price = ticker.get("last_price")
    if price is None:
        return

    change_pct = ticker.get("change_percent")
    high_24h = ticker.get("high_24h")
    low_24h = ticker.get("low_24h")
    volume_24h = ticker.get("volume_24h")

    is_up = (change_pct or 0.0) >= 0
    color_class = "bn-green" if is_up else "bn-red"
    change_class = "is-up" if is_up else "is-down"
    arrow = "▲" if is_up else "▼"
    sign = "+" if is_up else ""

    change_text = f"{sign}{change_pct:.2f}%" if change_pct is not None else "—"
    high_text = f"$ {high_24h:,.2f}" if high_24h is not None else "—"
    low_text = f"$ {low_24h:,.2f}" if low_24h is not None else "—"
    volume_text = f"{volume_24h:,.2f} BTC" if volume_24h is not None else "—"

    render_html(
        f"""
        <div class="bn-ticker">
            <div class="bn-ticker-main">
                <div>
                    <span class="bn-pair">BTC/USDT</span>
                    <span class="bn-badge">Spot</span>
                    <div class="bn-ticker-sub">Bitcoin / TetherUS</div>
                </div>
                <div>
                    <div class="bn-stat-label">Último preço</div>
                    <div class="bn-price {color_class}">$ {escape(f"{price:,.2f}")}</div>
                </div>
                <div>
                    <div class="bn-stat-label">Variação 24h</div>
                    <span class="bn-change {change_class}">{arrow} {escape(change_text)}</span>
                </div>
            </div>
            <div class="bn-ticker-stats">
                <div>
                    <div class="bn-stat-label">Máxima 24h</div>
                    <div class="bn-stat-value">{escape(high_text)}</div>
                </div>
                <div>
                    <div class="bn-stat-label">Mínima 24h</div>
                    <div class="bn-stat-value">{escape(low_text)}</div>
                </div>
                <div>
                    <div class="bn-stat-label">Volume 24h</div>
                    <div class="bn-stat-value">{escape(volume_text)}</div>
                </div>
            </div>
        </div>
        """
    )


def empty_state(icon: str, title: str, description: str, hint: str = "") -> None:
    """Bloco de estado vazio com cara de produto."""
    hint_html = f'<div class="bn-empty-hint">{escape(hint)}</div>' if hint else ""
    render_html(
        f"""
        <div class="bn-empty">
            <div class="bn-empty-icon">{escape(icon)}</div>
            <div class="bn-empty-title">{escape(title)}</div>
            <div class="bn-empty-text">{escape(description)}</div>
            {hint_html}
        </div>
        """
    )


def feature_grid(items: list[dict]) -> None:
    """Grade responsiva de recursos/etapas."""
    cards = []
    for item in items:
        tag_text = item.get("tag", "Em breve")
        tag = f'<span class="bn-soon">{escape(tag_text)}</span>' if tag_text else ""
        cards.append(
            f"""
            <div class="bn-feature">
                <div class="bn-feature-top">
                    <span class="bn-feature-icon">{escape(item.get("icon", "◆"))}</span>
                    {tag}
                </div>
                <div class="bn-feature-title">{escape(item.get("title", ""))}</div>
                <div class="bn-feature-text">{escape(item.get("description", ""))}</div>
            </div>
            """
        )
    render_html(f'<div class="bn-feature-grid">{"".join(cards)}</div>')


def allocation_card(
    rows: list[dict],
    title: str = "Distribuição da carteira",
    subtitle: str = "Participação por ativo",
    tag: str = "USDT + BTC",
) -> None:
    """Card com barras de participação dos ativos."""
    if not rows:
        return

    bars = []
    for row in rows:
        percent = max(0.0, min(100.0, float(row.get("percent", 0.0))))
        color = row.get("color", "#F0B90B")
        bars.append(
            f"""
            <div class="bn-alloc-row">
                <div class="bn-alloc-head">
                    <span class="bn-alloc-label">{escape(str(row.get("label", "")))}</span>
                    <span class="bn-alloc-value">{escape(str(row.get("value", "")))} • {percent:.1f}%</span>
                </div>
                <div class="bn-alloc-track">
                    <div class="bn-alloc-fill" style="width:{percent:.2f}%;background:{escape(color)};"></div>
                </div>
            </div>
            """
        )

    render_html(
        f"""
        <div class="bn-card">
            <div class="bn-card-head">
                <div>
                    <div class="bn-card-title">{escape(title)}</div>
                    <div class="bn-card-sub">{escape(subtitle)}</div>
                </div>
                <span class="bn-tag">{escape(tag)}</span>
            </div>
            {''.join(bars)}
        </div>
        """
    )


def kv_card(title: str, subtitle: str, rows: list[tuple[str, str]], tag: str = "") -> None:
    """Card de detalhes em formato chave/valor."""
    if not rows:
        return

    body = "".join(
        f"""
        <div class="bn-kv">
            <span class="bn-kv-label">{escape(label)}</span>
            <span class="bn-kv-value">{escape(value)}</span>
        </div>
        """
        for label, value in rows
    )
    tag_html = f'<span class="bn-tag">{escape(tag)}</span>' if tag else ""
    render_html(
        f"""
        <div class="bn-card">
            <div class="bn-card-head">
                <div>
                    <div class="bn-card-title">{escape(title)}</div>
                    <div class="bn-card-sub">{escape(subtitle)}</div>
                </div>
                {tag_html}
            </div>
            {body}
        </div>
        """
    )


def footer() -> None:
    """Rodapé global discreto."""
    render_html(
        """
        <div class="bn-footer">
            <span>CryptoBot Lab • interface local inspirada na Binance</span>
            <span>Sem ordens reais • dados de demonstração</span>
        </div>
        """
    )
