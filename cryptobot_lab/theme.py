"""Tema visual Nexbot — variantes clara e escura.

Este módulo cuida apenas da camada visual: folha de estilo global e pequenos
blocos HTML reutilizáveis. Nenhuma regra de negócio fica aqui.
"""

from html import escape
from urllib.parse import quote, urlencode

import streamlit as st


PALETTES = {
    "light": {
        "bg": "#fafafa",
        "surface": "#ffffff",
        "surface_alt": "#f6f6f6",
        "sidebar": "#fafafa",
        "border": "#e4e4e4",
        "border_soft": "#ececec",
        "text": "#171717",
        "muted": "#626262",
        "nav_active": "#ededed",
        "green": "#08734f",
        "red": "#c02a3b",
        "blue": "#0068d6",
        "blue_text": "#0056ad",
        "blue_soft": "#eaf4ff",
        "accent": "#171717",
        "accent_text": "#ffffff",
        "accent_hover": "#2f2f2f",
        "chart_grid": "#e7e7e7",
        "switch_on": "#171717",
        "switch_knob": "#ffffff",
        "shadow": "rgba(23, 23, 23, 0.04)",
    },
    "dark": {
        "bg": "#0b0e11",
        "surface": "#14171c",
        "surface_alt": "#1e2329",
        "sidebar": "#0e1116",
        "border": "#2b3139",
        "border_soft": "#23272e",
        "text": "#eaecef",
        "muted": "#848e9c",
        "nav_active": "#1e2329",
        "green": "#0ecb81",
        "red": "#f6465d",
        "blue": "#2a8cff",
        "blue_text": "#6ab0ff",
        "blue_soft": "rgba(42, 140, 255, 0.14)",
        "accent": "#f0b90b",
        "accent_text": "#0b0e11",
        "accent_hover": "#fcd535",
        "chart_grid": "#23272e",
        "switch_on": "#f0b90b",
        "switch_knob": "#0b0e11",
        "shadow": "rgba(0, 0, 0, 0.35)",
    },
}

THEME_LABELS = {"light": "Claro", "dark": "Escuro"}

ICONS = {
    "bot": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="26" height="26" viewBox="0 0 26 26" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M8.66667 7.58333H17.3333C19.7266 7.58333 21.6667 9.52343 21.6667 11.9167V17.3333C21.6667 19.7266 19.7266 21.6667 17.3333 21.6667H8.66667C6.27343 21.6667 4.33333 19.7266 4.33333 17.3333V11.9167C4.33333 9.52343 6.27343 7.58333 8.66667 7.58333Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        '<path d="M13 3.25V7.58333M1.08333 13V17.3333M24.9167 13V17.3333M8.66667 13V15.1667M17.3333 13V15.1667M8.66667 18.4167H17.3333" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        "</svg>"
    ),
    "grid": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M3 2.25H6.75C7.16421 2.25 7.5 2.58579 7.5 3V6.75C7.5 7.16421 7.16421 7.5 6.75 7.5H3C2.58579 7.5 2.25 7.16421 2.25 6.75V3C2.25 2.58579 2.58579 2.25 3 2.25Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        '<path d="M11.25 2.25H15C15.4142 2.25 15.75 2.58579 15.75 3V6.75C15.75 7.16421 15.4142 7.5 15 7.5H11.25C10.8358 7.5 10.5 7.16421 10.5 6.75V3C10.5 2.58579 10.8358 2.25 11.25 2.25Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        '<path d="M3 10.5H6.75C7.16421 10.5 7.5 10.8358 7.5 11.25V15C7.5 15.4142 7.16421 15.75 6.75 15.75H3C2.58579 15.75 2.25 15.4142 2.25 15V11.25C2.25 10.8358 2.58579 10.5 3 10.5Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        '<path d="M11.25 10.5H15C15.4142 10.5 15.75 10.8358 15.75 11.25V15C15.75 15.4142 15.4142 15.75 15 15.75H11.25C10.8358 15.75 10.5 15.4142 10.5 15V11.25C10.5 10.8358 10.8358 10.5 11.25 10.5Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#171717"/>'
        "</svg>"
    ),
    "arrows": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M11.25 2.25L14.25 5.25H3V9M6.75 15.75L3.75 12.75H15V9" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        "</svg>"
    ),
    "chart": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M3 3V15H15M6 11.25L9 7.5L12 9L15 4.5" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        "</svg>"
    ),
    "gear": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M6.75 2.25L6 4.5L3.75 5.25L2.25 7.5L3.75 9.75V12.75L6.75 13.5L8.25 15.75L11.25 14.25H13.5L14.25 11.25L15.75 9L14.25 6.75L13.5 3.75L10.5 3L8.25 2.25H6.75Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        '<path d="M11.25 9C11.25 10.2426 10.2426 11.25 9 11.25C7.75736 11.25 6.75 10.2426 6.75 9C6.75 7.75736 7.75736 6.75 9 6.75C10.2426 6.75 11.25 7.75736 11.25 9Z" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        "</svg>"
    ),
    "clock": (
        '<svg preserveAspectRatio="none" overflow="visible" style="display: block;" '
        'width="18" height="18" viewBox="0 0 18 18" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="9" cy="9" r="6.75" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        '<path d="M9 5.25V9L11.25 10.5" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" stroke="#626262"/>'
        "</svg>"
    ),
}


def _icon(name: str, size: int = 18) -> str:
    """Renderiza um ícone do design como máscara CSS (cor via currentColor)."""
    svg = quote(ICONS[name], safe="")
    return (
        f'<span class="bn-icon" aria-hidden="true" style="width:{size}px;height:{size}px;'
        f"-webkit-mask-image:url('data:image/svg+xml,{svg}');"
        f"mask-image:url('data:image/svg+xml,{svg}');\"></span>"
    )


def _brl_number(value: float) -> str:
    """Número no padrão brasileiro: 1.234,56."""
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _href(page: str, theme: str, **extra: str) -> str:
    params = {"page": page, "theme": theme}
    params.update({key: value for key, value in extra.items() if value})
    return "?" + urlencode(params)


CSS_TEMPLATE = """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600&family=Geist+Mono:wght@400;500&display=swap');

    :root {
        --bn-bg: #fafafa;
        --bn-surface: #ffffff;
        --bn-surface-alt: #f6f6f6;
        --bn-sidebar: #fafafa;
        --bn-border: #e4e4e4;
        --bn-border-soft: #ececec;
        --bn-text: #171717;
        --bn-muted: #626262;
        --bn-nav-active: #ededed;
        --bn-green: #08734f;
        --bn-red: #c02a3b;
        --bn-blue: #0068d6;
        --bn-blue-text: #0056ad;
        --bn-blue-soft: #eaf4ff;
        --bn-accent: #171717;
        --bn-accent-text: #ffffff;
        --bn-accent-hover: #2f2f2f;
        --bn-chart-grid: #e7e7e7;
        --bn-switch-on: #171717;
        --bn-switch-knob: #ffffff;
        --bn-shadow: rgba(23, 23, 23, 0.04);
    }

    /* Base */
    html, body { background: var(--bn-bg) !important; color: var(--bn-text) !important; }
    .stApp { background: var(--bn-bg); color: var(--bn-text); font-family: 'Geist', 'Segoe UI', system-ui, -apple-system, sans-serif; font-feature-settings: "ss01" on; }
    .stApp p, .stApp li, .stApp label, .stApp input, .stApp textarea, .stApp button,
    .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp h5, .stApp h6, .stApp table, .stApp th, .stApp td {
        font-family: 'Geist', 'Segoe UI', system-ui, -apple-system, sans-serif;
    }

    /* Remove Streamlit chrome */
    #MainMenu, footer, [data-testid="stDecoration"], [data-testid="stStatusWidget"], [data-testid="stAppDeployButton"] { display: none !important; }
    header[data-testid="stHeader"] { background: transparent !important; height: 0 !important; min-height: 0 !important; }
    [data-testid="stToolbar"] { display: none !important; }

    /* Main area */
    [data-testid="stAppViewContainer"] { background: var(--bn-bg); }
    [data-testid="stMain"] { background: var(--bn-bg); }
    [data-testid="stMainBlockContainer"], .block-container { max-width: 100%; padding: 0 32px 16px 32px; }
    [data-testid="stVerticalBlock"] { gap: 18px; }
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] > .bn-header),
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] > .bn-page-title),
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] > .bn-metrics-card),
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] > .bn-card),
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] > .bn-footer) { margin-bottom: 0; }

    /* Typography */
    .stApp h1, .stApp h2, .stApp h3, .stApp h4 { color: var(--bn-text) !important; letter-spacing: -0.02em; }
    .stApp p, .stApp li { color: var(--bn-text); }
    .stApp a { color: var(--bn-text) !important; text-decoration: none; }
    .stApp a:hover { text-decoration: none; }
    [data-testid="stCaptionContainer"] p, .stApp .stCaption { color: var(--bn-muted) !important; font-size: 0.75rem !important; line-height: 1.5; }
    hr, [data-testid="stDivider"] { border-color: var(--bn-border) !important; }

    /* Sidebar */
    [data-testid="stSidebarResizeHandle"] { display: none !important; background: none !important; border: none !important; }
    section[data-testid="stSidebar"] { outline: none !important; border-right: 1px solid var(--bn-border) !important; }

    section[data-testid="stSidebar"] {
        background: var(--bn-sidebar) !important;
        border-right: 1px solid var(--bn-border);
        width: 208px !important;
        min-width: 208px !important;
        max-width: 208px !important;
    }
    section[data-testid="stSidebar"] > div,
    [data-testid="stSidebarContent"] {
        padding: 0 !important;
        background: var(--bn-sidebar) !important;
        width: 208px !important;
        min-width: 208px !important;
        max-width: 208px !important;
    }
    [data-testid="stSidebarUserContent"] {
        padding: 22px 14px 24px 14px !important;
        box-sizing: border-box !important;
        width: 208px !important;
        min-width: 208px !important;
        max-width: 208px !important;
    }
    [data-testid="stSidebarHeader"] { display: none; }
    [data-testid="stSidebarCollapseButton"] { display: none; }
    section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: 0; }

    .bn-icon {
        display: inline-block;
        flex: none;
        background: currentColor;
        -webkit-mask-repeat: no-repeat;
        mask-repeat: no-repeat;
        -webkit-mask-position: center;
        mask-position: center;
        -webkit-mask-size: contain;
        mask-size: contain;
    }
    .bn-sidebar {
        min-height: calc(100vh - 46px);
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        gap: 24px;
    }
    .bn-sidebar-top { display: flex; flex-direction: column; gap: 31px; }
    .bn-brand {
        display: flex; align-items: center; gap: 8px; padding-left: 10px;
        color: var(--bn-text) !important;
    }
    .bn-brand span:last-child { font-size: 23px; line-height: 28px; font-weight: 600; letter-spacing: -0.6px; }
    .bn-nav { display: flex; flex-direction: column; gap: 4px; width: 100%; }
    .bn-nav-item {
        display: flex; align-items: center; gap: 10px; width: 100%;
        padding: 10px 14px 10px 12px; border-radius: 6px;
        color: var(--bn-muted) !important; font-size: 14px; line-height: 20px; font-weight: 400;
        transition: background 120ms ease, color 120ms ease;
    }
    .bn-nav-item:hover { background: var(--bn-surface-alt); color: var(--bn-text) !important; }
    .bn-nav-item.active { background: var(--bn-nav-active); color: var(--bn-text) !important; font-weight: 500; }
    .bn-nav-item.active .bn-icon, .bn-nav-item:hover .bn-icon { color: var(--bn-text); }
    .bn-sidebar-bottom { display: flex; flex-direction: column; gap: 18px; width: 100%; }
    .bn-theme { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 0 4px 0 12px; }
    .bn-theme-label { font-size: 11px; color: var(--bn-muted); }
    .bn-theme-options { display: flex; gap: 2px; padding: 2px; border: 1px solid var(--bn-border); border-radius: 6px; background: var(--bn-surface-alt); }
    .bn-theme-option { padding: 3px 7px; border-radius: 4px; font-size: 11px; line-height: 14px; color: var(--bn-muted) !important; }
    .bn-theme-option.active { background: var(--bn-nav-active); color: var(--bn-text) !important; font-weight: 500; }

    .bn-local-status { display: flex; align-items: center; gap: 7px; padding-left: 12px; font-size: 12px; line-height: 16px; color: var(--bn-muted); }
    .bn-local-dot { width: 5px; height: 5px; border-radius: 50%; background: var(--bn-green); flex: none; }

    /* Header */
    .bn-header {
        display: flex; align-items: center; justify-content: space-between; gap: 24px;
        height: 60px; margin: 0 -32px; padding: 0 32px;
        background: var(--bn-bg);
    }
    .bn-header-title { font-size: 14px; line-height: 20px; font-weight: 500; color: var(--bn-muted); }
    .bn-header-status { display: flex; align-items: center; gap: 20px; }
    .bn-conn { display: flex; align-items: center; gap: 7px; font-size: 13px; line-height: 18px; color: var(--bn-muted); }
    .bn-conn-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
    .bn-conn-dot.on { background: var(--bn-green); }
    .bn-conn-dot.off { background: var(--bn-muted); }
    .bn-bot-pill { display: flex; align-items: center; gap: 10px; background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 7px; padding: 6px 8px 6px 10px; }
    .bn-bot-pill span:first-child { font-size: 13px; line-height: 18px; font-weight: 500; color: var(--bn-text); white-space: nowrap; }
    .bn-switch { position: relative; width: 34px; height: 20px; border-radius: 10px; background: var(--bn-switch-on); flex: none; }
    .bn-switch::after { content: ""; position: absolute; top: 3px; right: 3px; width: 14px; height: 14px; border-radius: 50%; background: var(--bn-switch-knob); }
    .bn-switch.off { background: var(--bn-border); }
    .bn-switch.off::after { right: auto; left: 3px; background: var(--bn-surface); }

    /* Page title */
    .bn-page-title { margin: 0; padding: 6px 0 0; font-size: 32px; line-height: 40px; font-weight: 600; letter-spacing: -1.1px; color: var(--bn-text); }

    /* Metrics card */
    .bn-metrics-card { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; overflow: hidden; width: 100%; }
    .bn-metric { display: flex; flex-direction: column; gap: 8px; padding: 16px 20px; min-width: 0; border-right: 1px solid var(--bn-border); }
    .bn-metric:last-child { border-right: 0; }
    .bn-metric-label { font-size: 14px; line-height: 20px; font-weight: 500; color: var(--bn-muted); }
    .bn-metric-value { display: flex; align-items: baseline; gap: 7px; min-width: 0; }
    .bn-metric-value .bn-value { font-size: clamp(22px, 2.1vw, 30px); line-height: 36px; font-weight: 600; letter-spacing: -0.8px; color: var(--bn-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bn-metric-value .bn-currency { font-family: 'Geist Mono', ui-monospace, monospace; font-size: 11px; line-height: 16px; font-weight: 500; color: var(--bn-muted); }
    .bn-metric-sub { font-size: 12px; line-height: 16px; color: var(--bn-muted); }
    .bn-metric-sub.bn-positive { color: var(--bn-green); }
    .bn-metric-sub.bn-negative { color: var(--bn-red); }
    @media (max-width: 820px) { .bn-metrics-card { grid-template-columns: repeat(2, minmax(0, 1fr)); } .bn-metric:nth-child(2) { border-right: 0; } .bn-metric:nth-child(1), .bn-metric:nth-child(2) { border-bottom: 1px solid var(--bn-border); } }
    @media (max-width: 640px) { .bn-metrics-card { grid-template-columns: 1fr; } .bn-metric { border-right: 0; border-bottom: 1px solid var(--bn-border); } .bn-metric:last-child { border-bottom: 0; } }

    /* Chart card */
    .bn-chart-card { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; padding: 16px 19px; width: 100%; }
    .bn-chart-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
    .bn-chart-title { display: flex; align-items: baseline; gap: 12px; min-width: 0; }
    .bn-chart-title strong { font-size: 17px; line-height: 24px; font-weight: 600; letter-spacing: -0.2px; color: var(--bn-text); white-space: nowrap; }
    .bn-chart-title .bn-currency { font-family: 'Geist Mono', ui-monospace, monospace; font-size: 11px; line-height: 16px; font-weight: 500; color: var(--bn-muted); }
    .bn-periods { display: flex; gap: 2px; padding: 2px; background: var(--bn-surface-alt); border: 1px solid var(--bn-border); border-radius: 6px; flex: none; }
    .bn-period { padding: 3px 9px; border-radius: 4px; font-size: 12px; line-height: 16px; color: var(--bn-muted) !important; }
    .bn-period.active { background: var(--bn-nav-active); color: var(--bn-text) !important; font-weight: 500; }
    .bn-chart-body { display: flex; gap: 4px; height: 166px; }
    .bn-chart-plot { position: relative; flex: 1; min-width: 0; height: 166px; overflow: hidden; }
    .bn-chart-plot svg { display: block; width: 100%; height: 166px; }
    .bn-chart-y { position: relative; width: 54px; height: 166px; flex: none; font-family: 'Geist Mono', ui-monospace, monospace; font-size: 11px; line-height: 16px; color: var(--bn-muted); }
    .bn-chart-y span { position: absolute; right: 0; white-space: nowrap; }
    .bn-chart-dates { display: flex; justify-content: space-between; padding-right: 58px; margin-top: 4px; font-family: 'Geist Mono', ui-monospace, monospace; font-size: 11px; line-height: 16px; color: var(--bn-muted); }
    .bn-chart-dates span { white-space: nowrap; }

    /* Transactions card */
    .bn-card { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; width: 100%; }
    .bn-card-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 16px 19px 12px; }
    .bn-card-title { font-size: 17px; line-height: 24px; font-weight: 600; letter-spacing: -0.2px; color: var(--bn-text); }
    .bn-card-sub { font-size: 12px; line-height: 16px; color: var(--bn-muted); }
    .bn-table-scroll { overflow-x: auto; padding: 0 19px; }
    .bn-table { width: 100%; min-width: 680px; border-collapse: collapse; table-layout: fixed; border: 0 !important; }
    .bn-table tr, .bn-table thead, .bn-table tbody { border: 0 !important; }
    .bn-table th { height: 40px; padding: 0; background: var(--bn-surface-alt); border-bottom: 1px solid var(--bn-border); border-left: 0 !important; border-right: 0 !important; border-top: 0 !important; font-family: 'Geist', 'Segoe UI', system-ui, sans-serif; font-size: 12px; line-height: 16px; font-weight: 500; color: var(--bn-muted); text-align: left; white-space: nowrap; }
    .bn-table th:first-child { border-radius: 5px 0 0 5px; }
    .bn-table th:last-child { border-radius: 0 5px 5px 0; }
    .bn-table td:first-child { padding-left: 10px; }
    .bn-table th:first-child { padding-left: 10px; }
    .bn-table td { font-family: 'Geist', 'Segoe UI', system-ui, sans-serif; }
    .bn-table td.num, .bn-table td.result { font-family: 'Geist Mono', ui-monospace, monospace; }
    .bn-table td { height: 48px; padding: 0; border-bottom: 1px solid var(--bn-border); border-left: 0 !important; border-right: 0 !important; border-top: 0 !important; font-size: 13px; line-height: 20px; color: var(--bn-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bn-table tbody tr:last-child td { border-bottom: 0; }
    .bn-table .num { font-family: 'Geist Mono', ui-monospace, monospace; font-variant-numeric: tabular-nums; }
    .bn-table .muted { color: var(--bn-muted); }
    .bn-table .pair { font-weight: 500; }
    .bn-table .result { font-family: 'Geist Mono', ui-monospace, monospace; font-weight: 500; }
    .bn-table .result.positive { color: var(--bn-green); }
    .bn-table .result.negative { color: var(--bn-red); }
    .bn-table .align-right { text-align: right; }
    .bn-table .status-cell { padding-left: 22px; }
    .bn-table th.status-cell { padding-left: 22px; }
    .bn-badge { display: inline-flex; align-items: center; gap: 6px; padding: 3px 8px; border-radius: 20px; background: var(--bn-blue-soft); color: var(--bn-blue-text); font-size: 12px; line-height: 16px; font-weight: 500; }
    .bn-badge::before { content: ""; width: 5px; height: 5px; border-radius: 50%; background: var(--bn-blue); }
    .bn-card-foot { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 12px 19px 16px; }
    .bn-card-foot .bn-count { font-size: 12px; line-height: 16px; color: var(--bn-muted); }
    .bn-outline-button { display: inline-flex; align-items: center; justify-content: center; padding: 4px 9px; border: 1px solid var(--bn-border); border-radius: 6px; font-size: 12px; line-height: 16px; font-weight: 500; color: var(--bn-text) !important; background: var(--bn-surface); white-space: nowrap; }
    .bn-outline-button:hover { border-color: var(--bn-text); }

    /* Footer */
    .bn-footer { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding-top: 2px; font-size: 12px; line-height: 16px; color: var(--bn-muted); }
    .bn-footer span { color: var(--bn-muted); }

    /* Generic cards / empty states */
    .bn-section { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin: 0; }
    .bn-section-title { font-size: 17px; line-height: 24px; font-weight: 600; letter-spacing: -0.2px; color: var(--bn-text); }
    .bn-section-sub { font-size: 12px; color: var(--bn-muted); }
    .bn-tag { display: inline-flex; align-items: center; font-size: 11px; line-height: 16px; font-weight: 500; color: var(--bn-muted); background: var(--bn-surface-alt); border: 1px solid var(--bn-border); padding: 2px 8px; border-radius: 4px; white-space: nowrap; }
    .bn-empty { text-align: center; background: var(--bn-surface); border: 1px dashed var(--bn-border); border-radius: 8px; padding: 40px 24px; width: 100%; }
    .bn-empty-icon { font-size: 28px; margin-bottom: 12px; }
    .bn-empty-title { font-size: 15px; font-weight: 600; color: var(--bn-text); margin-bottom: 6px; }
    .bn-empty-text { font-size: 13px; color: var(--bn-muted); max-width: 440px; margin: 0 auto; line-height: 1.6; }
    .bn-feature-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; width: 100%; }
    .bn-feature { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; padding: 16px 18px; }
    .bn-feature-icon { font-size: 20px; margin-bottom: 8px; }
    .bn-feature-title { font-size: 14px; font-weight: 600; color: var(--bn-text); margin-bottom: 4px; }
    .bn-feature-text { font-size: 12px; color: var(--bn-muted); line-height: 1.55; }

    /* Key/value lists */
    .bn-kv-list { display: flex; flex-direction: column; }
    .bn-kv { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 8px 0; border-bottom: 1px solid var(--bn-border-soft); }
    .bn-kv:last-child { border-bottom: none; }
    .bn-kv-label { color: var(--bn-muted); font-size: 13px; }
    .bn-kv-value { color: var(--bn-text); font-size: 13px; font-weight: 500; text-align: right; }
    .bn-kv-value a { color: var(--bn-text) !important; text-decoration: underline; }
    .bn-side-foot { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--bn-border-soft); font-size: 12px; line-height: 1.55; color: var(--bn-muted); }

    /* Allocation bars */
    .bn-alloc-row { margin-bottom: 14px; }
    .bn-alloc-row:last-child { margin-bottom: 0; }
    .bn-alloc-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; font-size: 13px; margin-bottom: 6px; }
    .bn-alloc-label { color: var(--bn-text); font-weight: 500; }
    .bn-alloc-value { color: var(--bn-text); font-weight: 600; }
    .bn-alloc-track { height: 6px; border-radius: 999px; background: var(--bn-surface-alt); overflow: hidden; }
    .bn-alloc-fill { height: 100%; border-radius: 999px; }

    /* Strategy cards */
    .bn-strategy-card { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; padding: 16px 18px; margin-bottom: 12px; width: 100%; }
    .bn-strategy-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
    .bn-strategy-name { font-size: 15px; font-weight: 600; color: var(--bn-text); letter-spacing: -0.01em; }
    .bn-strategy-meta { font-size: 12px; color: var(--bn-muted); }
    .bn-strategy-symbol { font-weight: 500; color: var(--bn-text); }
    .bn-strategy-timeframe { color: var(--bn-muted); }
    .bn-status-pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px; font-size: 11px; font-weight: 500; border: 1px solid var(--bn-border); background: var(--bn-surface-alt); color: var(--bn-muted); }
    .bn-status-pill.active { color: var(--bn-green); border-color: var(--bn-green); background: transparent; }
    .bn-side-chip { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 500; letter-spacing: 0.02em; white-space: nowrap; }
    .bn-side-buy { color: var(--bn-green); background: transparent; border: 1px solid var(--bn-green); }
    .bn-side-sell { color: var(--bn-red); background: transparent; border: 1px solid var(--bn-red); }

    /* Buttons */
    .stApp [data-testid="stBaseButton-primary"],
    .stApp [data-testid="stBaseButton-primaryFormSubmit"],
    .stApp [data-testid="stFormSubmitButton"] > button {
        background: var(--bn-accent) !important; border: 1px solid var(--bn-accent) !important; color: var(--bn-accent-text) !important;
        border-radius: 6px !important; font-weight: 500 !important; font-size: 13px !important; padding: 0.45rem 0.9rem !important;
    }
    .stApp [data-testid="stBaseButton-primary"]:hover,
    .stApp [data-testid="stBaseButton-primaryFormSubmit"]:hover,
    .stApp [data-testid="stFormSubmitButton"] > button:hover {
        background: var(--bn-accent-hover) !important; border-color: var(--bn-accent-hover) !important;
    }
    .stApp [data-testid="stBaseButton-secondary"] { background: var(--bn-surface) !important; border: 1px solid var(--bn-border) !important; color: var(--bn-text) !important; border-radius: 6px !important; font-weight: 500 !important; font-size: 13px !important; }
    .stApp [data-testid="stBaseButton-secondary"]:hover { border-color: var(--bn-text) !important; }

    /* Inputs and selects */
    .stApp [data-testid="stTextInputRootElement"],
    .stApp [data-testid="stNumberInputContainer"],
    .stApp [data-testid="stTextAreaRootElement"],
    .stApp [data-testid="stSelectbox"] > div > div:last-child,
    .stApp [data-testid="stSelectbox"] [class*="react-aria-ComboBox"] > div,
    .stApp [data-testid="stSelectbox"] [role="group"] {
        background-color: var(--bn-surface) !important;
        border-color: var(--bn-border) !important;
    }

    .stApp [data-baseweb="input"], .stApp [data-baseweb="base-input"], .stApp [data-baseweb="textarea"], .stApp [data-baseweb="select"] > div {
        background-color: var(--bn-surface) !important; border: 1px solid var(--bn-border) !important; border-radius: 6px !important; color: var(--bn-text) !important;
    }
    .stApp [data-baseweb="input"]:focus-within, .stApp [data-baseweb="base-input"]:focus-within, .stApp [data-baseweb="textarea"]:focus-within, .stApp [data-baseweb="select"] > div:focus-within {
        border-color: var(--bn-text) !important; box-shadow: 0 0 0 1px var(--bn-border) !important;
    }
    .stApp input[type="text"], .stApp input[type="password"], .stApp input[type="number"], .stApp textarea { color: var(--bn-text) !important; background: transparent !important; }
    .stApp input::placeholder, .stApp textarea::placeholder { color: var(--bn-muted) !important; opacity: 0.8; }
    .stApp [data-testid="stWidgetLabel"] p { color: var(--bn-text) !important; font-size: 12px !important; font-weight: 500 !important; }
    .stApp [data-baseweb="select"] span, .stApp [data-baseweb="select"] div { color: var(--bn-text) !important; }
    [data-baseweb="popover"] [role="listbox"], [data-baseweb="popover"] [role="menu"], [data-baseweb="menu"] { background: var(--bn-surface) !important; border: 1px solid var(--bn-border) !important; color: var(--bn-text) !important; }
    [data-baseweb="popover"] [role="option"], [data-baseweb="popover"] li { color: var(--bn-text) !important; }
    [data-baseweb="popover"] [role="option"]:hover, [data-baseweb="popover"] li:hover { background: var(--bn-surface-alt) !important; }

    /* Radio / checkbox */
    .stApp [data-testid="stRadio"] label, .stApp [data-testid="stCheckbox"] label { color: var(--bn-text) !important; font-size: 13px !important; }
    .stApp [data-testid="stRadio"] [data-baseweb="radio"] > div:first-child, .stApp [data-testid="stCheckbox"] [data-baseweb="checkbox"] > div:first-child { background-color: var(--bn-surface) !important; border-color: var(--bn-border) !important; }
    .stApp [data-testid="stRadio"] [aria-checked="true"] > div:first-child, .stApp [data-testid="stCheckbox"] [aria-checked="true"] > div:first-child { background-color: var(--bn-accent) !important; border-color: var(--bn-accent) !important; }

    /* Forms, alerts, expanders */
    .stApp [data-testid="stForm"] { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; padding: 20px 22px; }
    .stApp [data-testid="stAlertContainer"] { background: var(--bn-surface) !important; border: 1px solid var(--bn-border) !important; border-left-width: 3px !important; border-radius: 6px !important; color: var(--bn-text) !important; }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) [data-testid="stAlertContainer"] { border-left-color: var(--bn-green) !important; }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) [data-testid="stAlertContainer"] { border-left-color: var(--bn-muted) !important; }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) [data-testid="stAlertContainer"] { border-left-color: var(--bn-red) !important; }
    .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) [data-testid="stAlertContainer"] { border-left-color: var(--bn-blue) !important; }
    .stApp [data-testid="stExpander"] { background: var(--bn-surface); border: 1px solid var(--bn-border) !important; border-radius: 8px !important; overflow: hidden; }
    .stApp [data-testid="stExpander"] details { background: transparent !important; border: none !important; }
    .stApp [data-testid="stExpander"] summary { padding: 10px 14px; font-weight: 500; color: var(--bn-text); }
    .stApp [data-testid="stExpanderDetails"] { padding: 4px 14px 14px; }

    /* Native metrics */
    .stApp [data-testid="stMetric"] { background: var(--bn-surface); border: 1px solid var(--bn-border); border-radius: 8px; padding: 14px 18px; }
    .stApp [data-testid="stMetricLabel"] p { color: var(--bn-muted) !important; font-size: 12px !important; font-weight: 500 !important; }
    .stApp [data-testid="stMetricValue"] { color: var(--bn-text) !important; font-size: 24px !important; font-weight: 600 !important; letter-spacing: -0.02em; }

    /* Bordered containers */
    .stApp [data-testid="stVerticalBlockBorderWrapper"] { background: var(--bn-surface); border-color: var(--bn-border) !important; border-radius: 8px !important; }

    /* Code */
    .stApp code { color: var(--bn-text) !important; background: var(--bn-surface-alt) !important; border-radius: 4px; padding: 2px 6px; }
    .stApp pre, .stApp [data-testid="stCode"] { background: var(--bn-surface) !important; border: 1px solid var(--bn-border) !important; border-radius: 8px !important; }
    .stApp [data-testid="stJson"] { background: var(--bn-surface-alt) !important; border: 1px solid var(--bn-border) !important; border-radius: 8px !important; }

    /* Spinner / progress */
    .stApp [data-testid="stSpinner"] i { border-color: var(--bn-text) transparent transparent transparent !important; }

    /* Scrollbar */
    .stApp ::-webkit-scrollbar { width: 8px; height: 8px; }
    .stApp ::-webkit-scrollbar-track { background: transparent; }
    .stApp ::-webkit-scrollbar-thumb { background: var(--bn-border); border-radius: 4px; }
</style>
"""


def _build_css(theme: str) -> str:
    palette = PALETTES.get(theme, PALETTES["light"])
    variables = "\n".join(f"        --bn-{key.replace('_', '-')}: {value};" for key, value in palette.items())
    return CSS_TEMPLATE.replace("        --bn-bg: #fafafa;\n        --bn-surface: #ffffff;\n        --bn-surface-alt: #f6f6f6;\n        --bn-sidebar: #fafafa;\n        --bn-border: #e4e4e4;\n        --bn-border-soft: #ececec;\n        --bn-text: #171717;\n        --bn-muted: #626262;\n        --bn-nav-active: #ededed;\n        --bn-green: #08734f;\n        --bn-red: #c02a3b;\n        --bn-blue: #0068d6;\n        --bn-blue-text: #0056ad;\n        --bn-blue-soft: #eaf4ff;\n        --bn-accent: #171717;\n        --bn-accent-text: #ffffff;\n        --bn-accent-hover: #2f2f2f;\n        --bn-chart-grid: #e7e7e7;\n        --bn-switch-on: #171717;\n        --bn-switch-knob: #ffffff;\n        --bn-shadow: rgba(23, 23, 23, 0.04);", variables)


def render_html(markup: str) -> None:
    """Renderiza HTML compactado, evitando que a indentação vire bloco de código."""
    compact = " ".join(line.strip() for line in markup.strip().splitlines())
    st.markdown(compact, unsafe_allow_html=True)


def apply_theme(theme: str = "light") -> None:
    """Injeta a folha de estilo com a paleta escolhida."""
    st.markdown(_build_css(theme), unsafe_allow_html=True)


def sidebar(current_page: str = "visao", theme: str = "light", active: bool = True) -> None:
    """Marca, navegação, alternância de tema e status local da sidebar."""
    items = [
        ("visao", "Visão geral", "grid"),
        ("transacoes", "Transações", "arrows"),
        ("estrategia", "Estratégia", "chart"),
    ]
    nav_html = "".join(
        f'<a target="_self" class="bn-nav-item{" active" if page == current_page else ""}" '
        f'href="{_href(page, theme)}">{_icon(icon, 18)}<span>{escape(label)}</span></a>'
        for page, label, icon in items
    )
    render_html(
        f"""<div class="bn-sidebar">
            <div class="bn-sidebar-top">
                <a target="_self" class="bn-brand" href="{_href("visao", theme)}">{_icon("bot", 26)}<span>nexbot</span></a>
                <nav class="bn-nav">{nav_html}</nav>
            </div>
            <div class="bn-sidebar-bottom">
                <a target="_self" class="bn-nav-item{" active" if current_page == "configuracoes" else ""}"
                   href="{_href("configuracoes", theme)}">
                    {_icon("gear", 18)}<span>Configurações</span>
                </a>
                <div class="bn-local-status">
                    <span class="bn-local-dot"></span>
                    <span>{"Executando localmente" if active else "Processo parado"}</span>
                </div>
            </div>
        </div>"""
    )


def sidebar_brand(title: str = "Nexbot", subtitle: str = "") -> None:
    """Cabeçalho de marca da barra lateral (compatibilidade)."""
    sub_html = f'<div class="bn-kv-label">{escape(subtitle)}</div>' if subtitle else ""
    render_html(f'<div class="bn-brand" style="padding: 0 0 16px; border-bottom: 1px solid var(--bn-border);">{_icon("bot", 26)}<span>{escape(title)}</span>{sub_html}</div>')


def sidebar_nav(active_page: str, on_navigate=None) -> None:
    """Menu de navegação lateral (compatibilidade)."""
    sidebar(active_page, "light", True)


def sidebar_local_status(active: bool = True) -> None:
    """Status de execução local na sidebar."""
    render_html(f'<div class="bn-local-status"><span class="bn-local-dot"></span><span>{"Executando localmente" if active else "Processo parado"}</span></div>')


def theme_options_block(theme: str = "light", page: str = "visao") -> None:
    """Seletor de tema claro/escuro exibido na tela de Configurações."""
    options = "".join(
        f'<a target="_self" class="bn-theme-option{" active" if value == theme else ""}" '
        f'href="{_href(page, value)}">{label}</a>'
        for value, label in THEME_LABELS.items()
    )
    render_html(
        f'<div class="bn-theme" style="padding: 0;"><span class="bn-theme-label">Tema</span>'
        f'<div class="bn-theme-options">{options}</div></div>'
    )


def header_bar(
    title: str = "Painel local",
    binance_connected: bool = False,
    bot_active: bool = False,
    theme: str = "light",
    page: str = "visao",
) -> None:
    """Barra superior: título da área, alternância de tema, status da Binance e do robô."""
    conn_class = "on" if binance_connected else "off"
    conn_text = "Binance conectada" if binance_connected else "Binance desconectada"
    bot_text = "Robô ativo" if bot_active else "Robô inativo"
    switch_class = "bn-switch" if bot_active else "bn-switch off"
    bot_href = _href(page, theme, bot="0" if bot_active else "1")
    render_html(
        f"""<div class="bn-header">
            <div class="bn-header-title">{escape(title)}</div>
            <div class="bn-header-status">
                <div class="bn-conn"><span class="bn-conn-dot {conn_class}"></span><span>{escape(conn_text)}</span></div>
                <a target="_self" class="bn-bot-pill" href="{bot_href}"><span>{escape(bot_text)}</span><span class="{switch_class}"></span></a>
            </div>
        </div>"""
    )


def page_title(title: str) -> None:
    """Título grande da página, como no frame do Figma."""
    render_html(f'<h1 class="bn-page-title">{escape(title)}</h1>')


def section_header(title: str, subtitle: str = "") -> None:
    """Cabeçalho de seção."""
    sub_html = f'<span class="bn-section-sub">{escape(subtitle)}</span>' if subtitle else ""
    render_html(f'<div class="bn-section"><span class="bn-section-title">{escape(title)}</span>{sub_html}</div>')


def metrics_row(cards: list[dict]) -> None:
    """Linha de indicadores dentro de um único card com divisórias."""
    items = []
    for card in cards:
        sub_value = str(card.get("sub_value", ""))
        sub_class = ""
        if sub_value.startswith("+"):
            sub_class = " bn-positive"
        elif sub_value.startswith("-") or sub_value.startswith("−"):
            sub_class = " bn-negative"
        sub_html = f'<div class="bn-metric-sub{sub_class}">{escape(sub_value)}</div>' if sub_value else ""
        currency_html = f'<span class="bn-currency">{escape(str(card["currency"]))}</span>' if card.get("currency") else ""
        items.append(
            f"""<div class="bn-metric">
                <div class="bn-metric-label">{escape(str(card.get("label", "")))}</div>
                <div class="bn-metric-value"><span class="bn-value">{escape(str(card.get("value", "")))}</span>{currency_html}</div>
                {sub_html}
            </div>"""
        )
    render_html(f'<div class="bn-metrics-card">{"".join(items)}</div>')


def _format_axis_value(value: float) -> str:
    rounded = round(value, 2)
    if abs(rounded) >= 1000:
        return f"{rounded:,.0f}".replace(",", ".")
    if abs(rounded) >= 100:
        return f"{rounded:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{rounded:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _build_chart_svg(values: list[float], min_value: float, max_value: float) -> str:
    width, height = 1048, 166
    grid_positions = [6, 54, 102, 150]
    span = max_value - min_value
    if span <= 0:
        span = 1.0
    points = []
    for index, value in enumerate(values):
        x = (index / max(1, len(values) - 1)) * width
        y = grid_positions[-1] - ((value - min_value) / span) * (grid_positions[-1] - grid_positions[0])
        points.append((x, y))
    line_path = "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in points)
    area_path = f"{line_path} L{width},{height} L0,{height} Z"
    grid_html = "".join(f'<line x1="0" y1="{y}" x2="{width}" y2="{y}" stroke="var(--bn-chart-grid)" stroke-width="1" stroke-dasharray="3 5"/>' for y in grid_positions)
    last_x, last_y = points[-1]
    return f"""<svg viewBox="0 0 {width} {height}" preserveAspectRatio="none" role="img" aria-label="Evolução do patrimônio">
        <defs><linearGradient id="bn-chart-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="var(--bn-blue)" stop-opacity="0.08"/><stop offset="100%" stop-color="var(--bn-blue)" stop-opacity="0"/></linearGradient></defs>
        {grid_html}
        <path d="{area_path}" fill="url(#bn-chart-fill)"/>
        <path d="{line_path}" fill="none" stroke="var(--bn-blue)" stroke-width="2.2" vector-effect="non-scaling-stroke" stroke-linecap="round" stroke-linejoin="round"/>
        <circle cx="{last_x:.2f}" cy="{last_y:.2f}" r="3" fill="var(--bn-blue)"/>
    </svg>"""


def chart_container(title: str, unit: str, values: list[float], dates: list[str], active_period: str = "30D", theme: str = "light", page: str = "visao") -> None:
    """Card 'Evolução do patrimônio' com gráfico SVG, eixos e abas de período."""
    values = [float(value) for value in values if value is not None] or [0.0, 0.0]
    low, high = min(values), max(values)
    pad = (high - low) * 0.08 if high != low else max(1.0, abs(high) * 0.02)
    low -= pad
    high += pad
    axis_labels = [high, high - (high - low) / 3, low + (high - low) / 3, low]
    axis_html = "".join(f'<span style="top: {top}px">{escape(_format_axis_value(value))}</span>' for value, top in zip(axis_labels, [0, 47, 95, 143]))
    periods_html = "".join(
        f'<a target="_self" class="bn-period{" active" if period == active_period else ""}" '
        f'href="{_href(page, theme, period=period if period != "30D" else "")}">{period}</a>'
        for period in ("7D", "30D", "90D", "Tudo")
    )
    date_html = "".join(f"<span>{escape(date)}</span>" for date in dates)
    render_html(
        f"""<div class="bn-chart-card">
            <div class="bn-chart-head">
                <div class="bn-chart-title"><strong>{escape(title)}</strong><span class="bn-currency">{escape(unit)}</span></div>
                <div class="bn-periods">{periods_html}</div>
            </div>
            <div class="bn-chart-body"><div class="bn-chart-plot">{_build_chart_svg(values, low, high)}</div><div class="bn-chart-y">{axis_html}</div></div>
            <div class="bn-chart-dates">{date_html}</div>
        </div>"""
    )


def period_tabs(active: str = "30D", tabs: list[str] = None) -> str:
    """Abas de período (compatibilidade)."""
    tabs = tabs or ["7D", "30D", "90D", "Tudo"]
    btns = "".join(f'<span class="bn-period{" active" if tab == active else ""}">{escape(tab)}</span>' for tab in tabs)
    return f'<div class="bn-periods">{btns}</div>'


def transaction_table(transactions: list[dict]) -> None:
    """Tabela de transações no padrão do frame financeiro."""
    if not transactions:
        empty_state("📋", "Nenhuma transação", "As transações aparecerão aqui quando o robô operar.")
        return

    rows = []
    for tx in transactions:
        side = tx.get("side", "buy")
        side_text = "Compra" if side == "buy" else "Venda"
        pnl = tx.get("pnl", 0)
        pnl_class = "positive" if pnl >= 0 else "negative"
        pnl_sign = "+" if pnl >= 0 else "−"
        status = tx.get("status", "closed")
        if status == "active":
            status_html = '<span class="bn-badge">Em andamento</span>'
        else:
            status_html = '<span class="muted">Encerrada</span>'
        rows.append(
            f"""<tr>
                <td class="num muted">{escape(str(tx.get("time", "")))}</td>
                <td class="pair">{escape(str(tx.get("pair", "")))}</td>
                <td>{escape(side_text)}</td>
                <td class="num align-right">{escape(str(tx.get("entry", "")))}</td>
                <td class="num align-right">{escape(str(tx.get("current_or_exit", "")))}</td>
                <td class="num align-right">{escape(str(tx.get("quantity", "")))}</td>
                <td class="result {pnl_class} align-right">{escape(f"{pnl_sign}{_brl_number(abs(pnl))}")}</td>
                <td class="status-cell">{status_html}</td>
            </tr>"""
        )

    render_html(
        f"""<div class="bn-table-scroll">
            <table class="bn-table">
                <colgroup>
                    <col style="width: 9.2%"><col style="width: 12.5%"><col style="width: 9.4%"><col style="width: 12.1%">
                    <col style="width: 12.9%"><col style="width: 12.9%"><col style="width: 13.9%"><col style="width: 17.1%">
                </colgroup>
                <thead><tr>
                    <th style="padding-left: 10px;">Horário</th><th>Par</th><th>Lado</th><th style="text-align: right;">Entrada</th>
                    <th style="text-align: right;">Atual / Saída</th><th style="text-align: right;">Quantidade</th>
                    <th style="text-align: right;">Resultado (USDT)</th><th class="status-cell">Status</th>
                </tr></thead>
                <tbody>{"".join(rows)}</tbody>
            </table>
        </div>"""
    )


def transactions_card(transactions: list[dict], date_label: str = "", theme: str = "light", page: str = "visao") -> None:
    """Card completo 'Últimas transações' com tabela e rodapé."""
    date_html = f'<span class="bn-card-sub">{escape(date_label)}</span>' if date_label else ""
    count = len(transactions)
    render_html(
        f"""<div class="bn-card">
            <div class="bn-card-head"><span class="bn-card-title">Últimas transações</span>{date_html}</div>
            {_transaction_table_markup(transactions)}
            <div class="bn-card-foot"><span class="bn-count">{count} transações mais recentes</span><a target="_self" class="bn-outline-button" href="{_href("transacoes", theme)}">Ver histórico completo</a></div>
        </div>"""
    )


def _transaction_table_markup(transactions: list[dict]) -> str:
    if not transactions:
        return '<div class="bn-card-foot"><span class="bn-count">Nenhuma transação registrada até agora.</span></div>'
    rows = []
    for tx in transactions:
        side = tx.get("side", "buy")
        side_text = "Compra" if side == "buy" else "Venda"
        pnl = tx.get("pnl", 0)
        pnl_class = "positive" if pnl >= 0 else "negative"
        pnl_sign = "+" if pnl >= 0 else "−"
        status = tx.get("status", "closed")
        status_html = '<span class="bn-badge">Em andamento</span>' if status == "active" else '<span class="muted">Encerrada</span>'
        rows.append(
            f"""<tr>
                <td class="num muted">{escape(str(tx.get("time", "")))}</td>
                <td class="pair">{escape(str(tx.get("pair", "")))}</td>
                <td>{escape(side_text)}</td>
                <td class="num align-right">{escape(str(tx.get("entry", "")))}</td>
                <td class="num align-right">{escape(str(tx.get("current_or_exit", "")))}</td>
                <td class="num align-right">{escape(str(tx.get("quantity", "")))}</td>
                <td class="result {pnl_class} align-right">{escape(f"{pnl_sign}{_brl_number(abs(pnl))}")}</td>
                <td class="status-cell">{status_html}</td>
            </tr>"""
        )
    return f"""<div class="bn-table-scroll"><table class="bn-table"><colgroup>
                <col style="width: 9.2%"><col style="width: 12.5%"><col style="width: 9.4%"><col style="width: 12.1%">
                <col style="width: 12.9%"><col style="width: 12.9%"><col style="width: 13.9%"><col style="width: 17.1%">
            </colgroup><thead><tr>
                <th style="padding-left: 10px;">Horário</th><th>Par</th><th>Lado</th><th style="text-align: right;">Entrada</th>
                <th style="text-align: right;">Atual / Saída</th><th style="text-align: right;">Quantidade</th>
                <th style="text-align: right;">Resultado (USDT)</th><th class="status-cell">Status</th>
            </tr></thead><tbody>{"".join(rows)}</tbody></table></div>"""


def transactions_section_header(title: str = "Últimas transações", date_str: str = "") -> None:
    """Cabeçalho da seção de transações com data."""
    date_html = f'<span class="bn-section-sub">{escape(date_str)}</span>' if date_str else ""
    render_html(f'<div class="bn-section"><span class="bn-section-title">{escape(title)}</span>{date_html}</div>')


def history_link(text: str = "Ver histórico completo", count: int = 0, theme: str = "light") -> None:
    """Link para histórico completo (compatibilidade)."""
    count_html = f"{count} transações mais recentes" if count else ""
    render_html(f'<div class="bn-card" style="padding: 12px 19px;"><div style="display:flex; align-items:center; justify-content:space-between; gap:16px;"><span class="bn-card-sub">{escape(count_html)}</span><a target="_self" class="bn-outline-button" href="{_href("transacoes", theme)}">{escape(text)}</a></div></div>')


def footer(update_time: str = "", demo_note: str = "Layout demonstrativo — Dados simulados") -> None:
    """Rodapé global."""
    time_html = f"<span>Última atualização às {escape(update_time)}</span>" if update_time else ""
    render_html(f'<div class="bn-footer">{time_html}<span>{escape(demo_note)}</span></div>')


def empty_state(icon: str, title: str, description: str, hint: str = "") -> None:
    """Bloco de estado vazio."""
    hint_html = f'<div class="bn-empty-text" style="margin-top: 8px;">{escape(hint)}</div>' if hint else ""
    render_html(f'<div class="bn-empty"><div class="bn-empty-icon">{escape(icon)}</div><div class="bn-empty-title">{escape(title)}</div><div class="bn-empty-text">{escape(description)}</div>{hint_html}</div>')


def feature_grid(items: list[dict]) -> None:
    """Grade responsiva de recursos/etapas."""
    cards = []
    for item in items:
        cards.append(f'<div class="bn-feature"><div class="bn-feature-icon">{escape(item.get("icon", "◆"))}</div><div class="bn-feature-title">{escape(item.get("title", ""))}</div><div class="bn-feature-text">{escape(item.get("description", ""))}</div></div>')
    render_html(f'<div class="bn-feature-grid">{"".join(cards)}</div>')


def allocation_card(rows: list[dict], title: str = "Distribuição da carteira", subtitle: str = "Participação por ativo", tag: str = "USDT + BTC") -> None:
    """Card com barras de participação dos ativos."""
    if not rows:
        return
    bars = []
    for row in rows:
        percent = max(0.0, min(100.0, float(row.get("percent", 0.0))))
        color = row.get("color", "var(--bn-blue)")
        bars.append(f'<div class="bn-alloc-row"><div class="bn-alloc-head"><span class="bn-alloc-label">{escape(str(row.get("label", "")))}</span><span class="bn-alloc-value">{escape(str(row.get("value", "")))} • {percent:.1f}%</span></div><div class="bn-alloc-track"><div class="bn-alloc-fill" style="width:{percent:.2f}%;background:{escape(color)};"></div></div></div>')
    render_html(f'<div class="bn-card"><div class="bn-card-head"><div><div class="bn-card-title">{escape(title)}</div><div class="bn-card-sub">{escape(subtitle)}</div></div><span class="bn-tag">{escape(tag)}</span></div><div style="padding: 0 19px 18px;">{"".join(bars)}</div></div>')


def kv_card(title: str, subtitle: str, rows: list[tuple[str, str]], tag: str = "") -> None:
    """Card de detalhes em formato chave/valor."""
    if not rows:
        return
    body = "".join(f'<div class="bn-kv"><span class="bn-kv-label">{escape(label)}</span><span class="bn-kv-value">{escape(value)}</span></div>' for label, value in rows)
    tag_html = f'<span class="bn-tag">{escape(tag)}</span>' if tag else ""
    render_html(f'<div class="bn-card"><div class="bn-card-head"><div><div class="bn-card-title">{escape(title)}</div><div class="bn-card-sub">{escape(subtitle)}</div></div>{tag_html}</div><div style="padding: 0 19px 16px;">{body}</div></div>')


def strategy_card(name: str, strategy_id: str, symbol: str, timeframe: str, enabled: bool, parameters: dict, on_toggle=None) -> None:
    """Card de estratégia."""
    status_class = "active" if enabled else ""
    status_label = "Ativa" if enabled else "Inativa"
    param_rows = "".join(f'<div class="bn-kv"><span class="bn-kv-label">{escape(key.replace("_", " ").title())}</span><span class="bn-kv-value">{escape(str(value))}</span></div>' for key, value in parameters.items())
    render_html(
        f"""<div class="bn-strategy-card">
            <div class="bn-strategy-head"><div><div class="bn-strategy-name">{escape(name)}</div><div class="bn-strategy-meta">ID: {escape(str(strategy_id))}</div></div><span class="bn-status-pill {status_class}">{escape(status_label)}</span></div>
            <div style="display: flex; gap: 24px; flex-wrap: wrap; margin-bottom: 12px;"><div><div class="bn-strategy-meta">Par</div><div class="bn-strategy-symbol">{escape(symbol)}</div></div><div><div class="bn-strategy-meta">Timeframe</div><div class="bn-strategy-timeframe">{escape(timeframe)}</div></div></div>
            <details style="border-top: 1px solid var(--bn-border); padding-top: 10px;"><summary style="cursor: pointer; font-weight: 500; color: var(--bn-text);">Parâmetros</summary><div class="bn-kv-list" style="margin-top: 6px;">{param_rows}</div></details>
        </div>"""
    )
