"""Relatório do backtest honesto (Lote 9 — Decisão 6).

Monta o relatório a partir do resultado do ``runner``: resumo com taxas
ida+volta e slippage, motivo de cada fechamento, dentro/fora da amostra,
Monte Carlo, comparação com a régua da main e as premissas escritas.

Nada aqui muda parâmetro nenhum: o relatório só mostra números. Se o
backtest mostrar algo ruim, o relatório anota — não "corrige" nada.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from cryptobot_lab.backtest.runner import (
    CLOSE_REASONS,
    DAYS,
    IN_SAMPLE_DAYS,
    MONTE_CARLO_RUNS,
    MONTE_CARLO_SEED,
    OUT_SAMPLE_DAYS,
    monte_carlo,
    split_by_close,
    trade_pct_returns,
)
from cryptobot_lab.money import ZERO, to_money

# Régua da main antes deste lote (backtest solto do Lote 9 — Decisão 5,
# risco 2%, sem slippage, com o relógio da regra diária quebrado — ver
# "comparacao_com_regua" e as premissas). Guardada aqui para a comparação
# antes/depois não depender de arquivo externo.
BASELINE_MAIN = {
    "fonte": "backtest_30d_risco_depois.json (Lote 9 — Decisão 5, main 2da3344)",
    "patrimonio_final_liquido": 9615.93,
    "realizado_liquido": -384.07,
    "posicoes_fechadas": 103,
    "ganhos_liquidos": 23,
    "perdas_liquidas": 80,
    "taxas_totais": 163.33,
    "slippage_total": 0.0,
    "maior_ganho_liquido": 20.58,
    "maior_perda_liquida": -32.86,
    "maior_queda_do_pico": -220.74,
    "stops": 103,
    "fechamentos_por_close": 0,
    "inversoes": 0,
}

# Por que 0,05% de derrapagem por perna? O BTCUSDT é um dos pares mais
# líquidos do mundo e, em condições normais, uma ordem a mercado de
# ~2.000 USDT (20% de 10.000) executa a poucos centésimos de distância do
# preço do sinal. Mas o robô opera justamente em rompimentos e viradas —
# momentos de movimento rápido — e o backtest só enxerga o preço de
# fechamento do candle, nunca o preço exato da execução. 0,05% (5 pontos
# base, ~25 USDT num BTC a 50.000) é conservador: maior que o spread
# típico, menor que o custo de uma execução ruim. Se o robô for lucrativo
# mesmo pagando isso em cada perna, o resultado não depende de execução
# perfeita. O valor é um parâmetro do runner (SLIPPAGE_PCT), não do robô.
SLIPPAGE_CHOICE = (
    "Derrapagem (slippage) de 0,05% do nocional por perna (entrada e saída). "
    "Modelo simples e conservador: toda execução sai 0,05% pior que o preço "
    "do sinal (compra mais cara, venda mais barata). O BTCUSDT é muito "
    "líquido, mas o robô opera em rompimentos e viradas, quando o preço "
    "anda rápido, e o backtest só vê o fechamento do candle — nunca o preço "
    "exato da execução. Cobrar 0,05% em cada perna evita que o resultado "
    "dependa de execução perfeita."
)

# Premissas escritas: o que o backtest assume e o que ele NÃO modela.
# Vão no relatório e no JSON, para ninguém ler o número sem ler isto.
ASSUMPTIONS = [
    "Janela fixa de 30 dias operados (05/11 a 05/12/2026) + 300 candles de "
    "aquecimento, com candles reais da Binance Futures (testnet, públicos). "
    "A janela é a mesma da régua dos lotes anteriores.",
    "Só BTCUSDT, só trend_trail, alavancagem 1x, capital inicial 10.000 USDT. "
    "Risco de 2% por operação com teto de 20% por entrada (Decisão 5), pausa "
    "de 2 candles após o stop (Decisão 2), CLOSE na virada confirmada "
    "(Decisão 1) e regra diária (Decisão do limite diário) — os mesmos "
    "parâmetros do robô ao vivo, sem nenhum ajuste neste lote.",
    "Taxa taker de 0,04% por lado (entrada e saída), calculada sobre o "
    "nocional de cada trade registrado.",
    SLIPPAGE_CHOICE,
    "O stop é conferido só dentro de cada candle de 5 min (mínima/máxima do "
    "candle). O robô ao vivo confere o preço a cada 10 segundos e também tem "
    "o stop enviado na Binance (STOP_MARKET): ao vivo o stop pode bater "
    "antes — e a um preço diferente — do que o backtest mostra.",
    "O trailing stop só anda no fechamento de cada candle de 5 min. Ao vivo "
    "ele anda a cada atualização de preço (10 s).",
    "Liquidez infinita assumida: qualquer quantidade executa na hora, sem "
    "mover o preço e sem ordem parcialmente executada.",
    "Funding rate NÃO modelado: em Futures, posições abertas pagam ou "
    "recebem funding a cada 8 horas; o backtest ignora esse custo (ou "
    "receita).",
    "Sem falhas de rede, sem rejeição de ordem da Binance, sem pausa do "
    "robô e sem intervenção manual. Fechamento manual: zero neste backtest "
    "(a categoria existe no relatório para o futuro, quando houver).",
    "A regra diária é avaliada no dia do backtest (relógio simulado): cada "
    "dia UTC tem seu próprio limite, como ao vivo. A trava do dia olha o "
    "realizado BRUTO (sem taxas/slippage), porque os custos são calculados "
    "por fora no relatório — a diferença é pequena perto do limite (~200 USDT).",
    "A posição aberta no fim da janela NÃO é forçada a fechar: a taxa e a "
    "derrapagem de saída dela ainda não foram cobradas, e o lucro/prejuízo "
    "dela não entra no realizado.",
    "O Monte Carlo sorteia as operações COM reposição (bootstrap, 1.000 "
    "sorteios, semente fixa 42): cada sorteio monta uma nova sequência "
    "sorteando 174 operações dentre as observadas, podendo repetir umas e "
    "deixar outras de fora. É um teste de robustez, não uma previsão de ganho.",
    "Isto é só régua de calibração (decisão do Cristiano, 2026-12-05): "
    "resultado negativo NÃO é avaliação do robô nem motivo para mudar "
    "parâmetro.",
]

CLOSE_REASON_LABELS = {
    "stop": "stop (preço bateu no stop original)",
    "trailing": "trailing (stop já tinha subido antes de bater)",
    "close": "CLOSE (virada confirmada, tese morreu)",
    "manual": "manual (fechamento pela pessoa)",
    "outro": "outro (não identificado — não deveria acontecer)",
}


def _money(value) -> float:
    return round(float(to_money(value)), 2)


def _fmt(value) -> str:
    """Decimal/float -> texto com 2 casas e vírgula (padrão brasileiro)."""
    return f"{float(to_money(value)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _segment(records: list[dict], label: str) -> dict:
    """Resumo de um período (dentro ou fora da amostra)."""
    nets = [to_money(r["net"]) for r in records]
    wins = sum(1 for value in nets if value > 0)
    total = sum(nets, ZERO)
    by_reason: dict[str, int] = {}
    for record in records:
        by_reason[record["reason"]] = by_reason.get(record["reason"], 0) + 1
    return {
        "periodo": label,
        "posicoes_fechadas": len(records),
        "ganhos": wins,
        "perdas": len(records) - wins,
        "resultado_liquido": _money(total),
        "fechamentos_por_motivo": {
            reason: by_reason.get(reason, 0) for reason in CLOSE_REASONS
        },
    }


def _assumptions_for(days: int, in_days: int, out_days: int, trades: int,
                     periodo: list[str], base: list[str] | None = None) -> list[str]:
    """Premissas do relatório, com a janela e o número de operações reais.

    A lista base (ASSUMPTIONS, ou ``base`` quando dada — o Lote 10 já
    troca nela o símbolo e o número de operações) descreve a janela
    padrão de 30 dias e o Monte Carlo com 174 operações (o número da
    régua). Aqui as duas premissas que dependem da janela são reescritas
    com os valores reais desta rodada — para um backtest de 7 dias
    ninguém ler "30 dias" nem "174 operações" como se fosse desta janela.
    """
    window_text = (
        f"Janela de {days} dias operados ({periodo[0]} a {periodo[1]}) + "
        "300 candles de aquecimento, com candles reais da Binance "
        "Futures (testnet, públicos). "
    )
    if days == DAYS:
        window_text += "A janela é a mesma da régua dos lotes anteriores."
    else:
        window_text += (
            "A janela termina no mesmo dia da régua (05/12/2026); só o "
            "começo muda. Não é a régua de 30 dias — não compare os "
            "números com ela."
        )
    mc_text = (
        "O Monte Carlo sorteia as operações COM reposição (bootstrap, "
        f"1.000 sorteios, semente fixa 42): cada sorteio monta uma nova "
        f"sequência sorteando {trades} "
        f"{'operação' if trades == 1 else 'operações'} dentre as "
        "observadas, podendo repetir umas e deixar outras de fora. É um "
        "teste de robustez, não uma previsão de ganho."
    )
    assumptions = list(base) if base is not None else list(ASSUMPTIONS)
    assumptions[0] = window_text
    for index, text in enumerate(assumptions):
        if text.startswith("O Monte Carlo sorteia"):
            assumptions[index] = mc_text
            break
    if out_days == 0:
        assumptions.append(
            "Janela curta demais para validação fora da amostra: todas as "
            "operações ficaram dentro da amostra, porque não sobrou nenhum "
            "dia para validar. O número fora da amostra é zero por falta "
            "de dias, não por falta de operações."
        )
    elif days != DAYS:
        assumptions.append(
            f"Divisão dentro/fora da amostra proporcional à janela: "
            f"primeiros {in_days} dias dentro, últimos {out_days} dias "
            "fora. Com só "
            f"{out_days} {'dia' if out_days == 1 else 'dias'} fora da "
            "amostra, a validação é fraca — poucas operações cabem nela."
        )
    return assumptions


def _nao_prova(days: int, out_days: int) -> str:
    """O que o backtest não prova, com o tamanho real da janela."""
    if out_days == 0:
        fora = "não houve validação fora da amostra (a janela é curta demais)"
    else:
        fora = (
            f"o resultado fora da amostra (últimos {out_days} "
            f"{'dia' if out_days == 1 else 'dias'}) não depende de ajuste "
            "feito olhando esses dias — nenhum ajuste foi feito"
        )
    return (
        "Não prova que o robô vai ganhar dinheiro ao vivo: o passado não "
        "se repete, o stop ao vivo pode executar pior, o funding não foi "
        f"contado e {days} {'dia é' if days == 1 else 'dias são'} pouco. "
        "O que ele prova é outra coisa: que o robô roda do início ao fim "
        f"sem erro, que os custos estão explícitos e que {fora}."
    )


def build_report(result) -> dict:
    """Monta o relatório completo a partir do resultado do runner."""
    days = getattr(result, "days", DAYS)
    in_days = getattr(result, "in_sample_days", IN_SAMPLE_DAYS)
    out_days = getattr(result, "out_sample_days", OUT_SAMPLE_DAYS)
    # Lote 10 — Multi-moedas: o relatório é por moeda (``result.symbol``,
    # padrão BTCUSDT para resultados antigos). A régua da main só existe
    # para BTC: nas outras moedas não há "antes" para comparar — o texto
    # da comparação diz isso em vez de comparar com o BTC.
    symbol = getattr(result, "symbol", "BTCUSDT") or "BTCUSDT"
    records = result.records
    nets = [to_money(r["net"]) for r in records]
    wins = sum(1 for value in nets if value > 0)
    total_net = sum(nets, ZERO)
    best = max(nets) if nets else ZERO
    worst = min(nets) if nets else ZERO

    by_reason: dict[str, dict] = {}
    for reason in CLOSE_REASONS:
        subset = [r for r in records if r["reason"] == reason]
        by_reason[reason] = {
            "quantidade": len(subset),
            "resultado_liquido": _money(sum((to_money(r["net"]) for r in subset), ZERO)),
        }

    inside, outside = split_by_close(records, result.cut_ts)
    returns = trade_pct_returns(records)
    mc = monte_carlo(returns)

    # Premissas por moeda: o texto padrão fala de BTCUSDT e de 174
    # operações (o backtest de BTC) — troca pelo símbolo e pela
    # quantidade real deste backtest.
    assumptions = [
        assumption.replace("BTCUSDT", symbol).replace(
            "174 operações", f"{len(records)} operações"
        )
        for assumption in ASSUMPTIONS
    ]

    new = {
        "patrimonio_final_liquido": _money(result.net_equity_final),
        "realizado_liquido": _money(result.net_realized),
        "posicoes_fechadas": len(records),
        "ganhos_liquidos": wins,
        "perdas_liquidas": len(records) - wins,
        "taxas_totais": _money(result.total_fees),
        "slippage_total": _money(result.total_slippage),
        "maior_ganho_liquido": _money(best),
        "maior_perda_liquida": _money(worst),
        "maior_queda_do_pico": _money(result.max_drawdown_gross),
        "stops": result.stops,
        "fechamentos_por_close": result.closes_close,
        "inversoes": result.inversions,
    }
    if days == DAYS and symbol == "BTCUSDT":
        comparison = {
            "aplicavel": True,
            "regua_main_antes": BASELINE_MAIN,
            "backtest_honesto_depois": new,
            "diferencas": {
                key: _money(to_money(new[key]) - to_money(BASELINE_MAIN[key]))
                for key in (
                    "patrimonio_final_liquido",
                    "realizado_liquido",
                    "posicoes_fechadas",
                    "taxas_totais",
                )
            },
            "por_que_mudou": (
                "O número PODE mudar, e mudou por causa do modelo mais honesto — "
                "não porque a estratégia mudou (nenhum parâmetro foi tocado). "
                "Duas diferenças de modelo: (1) slippage de 0,05% por perna, que "
                "não existia no script solto e custa "
                f"{_fmt(result.total_slippage)} USDT no total; (2) o relógio "
                "simulado da regra diária: no script solto os 30 dias caíam "
                "todos no mesmo dia do calendário e a trava do dia bloqueava as "
                "entradas depois da primeira perda acumulada de ~200 USDT, o "
                "que travou 207 decisões e segurou o número de operações; aqui "
                "cada dia tem seu próprio limite, como ao vivo — por isso o "
                "número de operações e o resultado mudam. O backtest continua "
                "sendo só régua de calibração."
            ),
        }
    elif symbol == "BTCUSDT":
        # A régua da main é um backtest de 30 dias (05/11–05/12/2026).
        # Comparar uma janela de 7 dias com ela seria comparar períodos
        # diferentes — os números não são comparáveis, então o relatório
        # não mostra a comparação; mostra o motivo, para ninguém
        # confundir.
        comparison = {
            "aplicavel": False,
            "regua_main_antes": BASELINE_MAIN,
            "motivo": (
                f"A régua da main é um backtest de 30 dias (05/11 a "
                f"05/12/2026, 174 operações). Esta janela tem {days} dias "
                "e cobre só parte dela, então a comparação direta não "
                "vale: períodos diferentes dão números diferentes mesmo "
                "sem nada mudar no robô. Para comparar com a régua, rode "
                "os 30 dias; para acompanhar a semana, compare este "
                "backtest de 7 dias com o de 7 dias da semana anterior."
            ),
        }
    elif days == DAYS:
        # A régua da main só existe para BTCUSDT: nas outras moedas não
        # há "antes" para comparar — este é o primeiro backtest honesto
        # desta moeda, e ele vira a régua dela daqui para frente.
        comparison = {
            "aplicavel": False,
            "regua_main_antes": None,
            "backtest_honesto_depois": new,
            "diferencas": {},
            "por_que_mudou": (
                "A régua da main só existe para BTCUSDT (líquido 9.615,93 em "
                "103 operações, no script solto antigo): não há 'antes' para "
                f"comparar o {symbol} — este é o primeiro backtest honesto "
                "desta moeda, e ele vira a régua dela daqui para frente. O "
                "backtest continua sendo só régua de calibração."
            ),
        }
    else:
        # Nem a janela é a da régua (30 dias) nem a moeda é o BTCUSDT:
        # não há "antes" para comparar, por dois motivos ao mesmo tempo.
        comparison = {
            "aplicavel": False,
            "regua_main_antes": None,
            "backtest_honesto_depois": new,
            "diferencas": {},
            "motivo": (
                f"A régua da main só existe para BTCUSDT em 30 dias "
                f"(05/11 a 05/12/2026, 174 operações). Este backtest é de "
                f"{symbol} em {days} dias, então não há 'antes' para "
                "comparar — períodos e moedas diferentes dão números "
                "diferentes mesmo sem nada mudar no robô."
            ),
        }

    periodo_operado = [
        datetime.fromtimestamp(
            result.operated_start_ts / 1000, tz=timezone.utc
        ).strftime("%d/%m/%Y %H:%M"),
        datetime.fromtimestamp(
            result.operated_end_ts / 1000, tz=timezone.utc
        ).strftime("%d/%m/%Y %H:%M"),
    ]

    return {
        "titulo": f"Backtest honesto — {days} dias (trend_trail, {symbol})",
        "janela": {
            "dias_operados": days,
            "periodo_operado": periodo_operado,
            "dentro_da_amostra_dias": in_days,
            "fora_da_amostra_dias": out_days,
            "candles_5m_total": result.candles_5m,
            "candles_operados": result.candles_operated,
            "capital_inicial": 10000.0,
            "simbolo": symbol,
            "estrategia": "trend_trail",
            "alavancagem": "1x",
        },
        "parametros": {
            "risco_por_operacao_pct": result.sizing.get("risk_per_trade_pct"),
            "teto_por_entrada_pct": result.sizing.get("max_position_pct"),
            "taxa_taker_por_lado_pct": 0.04,
            "slippage_por_perna_pct": 0.05,
            "aquecimento_candles_5m": 300,
        },
        "resumo": {
            "posicoes_fechadas": len(records),
            "ganhos_liquidos": wins,
            "perdas_liquidas": len(records) - wins,
            "sinais": result.signals,
            "stops_executados": result.stops,
            "fechamentos_por_close": result.closes_close,
            "inversoes": result.inversions,
            "inversoes_travadas_pela_regra_do_dia": result.inversions_blocked,
            "entradas_travadas_pela_regra_do_dia": result.daily_blocks,
            "entradas_bloqueadas_pela_pausa_pos_stop": result.pause_blocks,
            "entradas_cortadas_pelo_teto_de_20pct": result.cap_blocks,
            "trades_registrados": result.trades_recorded,
            "taxas_totais": _money(result.total_fees),
            "slippage_total": _money(result.total_slippage),
            "patrimonio_final_bruto": _money(result.gross_equity_final),
            "realizado_bruto": _money(result.gross_realized),
            "patrimonio_final_liquido": _money(result.net_equity_final),
            "realizado_liquido": _money(result.net_realized),
            "pico_patrimonio_bruto": _money(result.peak_gross_equity),
            "maior_queda_do_pico": _money(result.max_drawdown_gross),
            "maior_ganho_liquido": _money(best),
            "maior_perda_liquida": _money(worst),
            "posicao_aberta_no_fim": result.open_position,
        },
        "fechamentos_por_motivo": {
            reason: {
                "rotulo": CLOSE_REASON_LABELS[reason],
                **values,
            }
            for reason, values in by_reason.items()
        },
        "dentro_da_amostra": _segment(
            inside, f"primeiros {in_days} dias operados (para observar)"
        ),
        "fora_da_amostra": _segment(
            outside, f"últimos {out_days} dias operados (para validar)"
        ),
        "patrimonio_liquido_no_corte": _money(result.equity_at_cut),
        "monte_carlo": mc,
        "comparacao_com_regua": comparison,
        "premissas": _assumptions_for(
            days, in_days, out_days, len(records), periodo_operado,
            base=assumptions,
        ),
        "o_que_este_backtest_nao_prova": _nao_prova(days, out_days),
    }


def render_text(report: dict) -> str:
    """Relatório em texto simples, para imprimir no terminal."""
    lines: list[str] = []
    resumo = report["resumo"]
    janela = report["janela"]
    days = janela["dias_operados"]
    in_days = janela["dentro_da_amostra_dias"]
    lines.append(f"=== BACKTEST HONESTO — {days} DIAS ===")
    lines.append(
        f"Janela: {days} dias ({janela['periodo_operado'][0]} -> "
        f"{janela['periodo_operado'][1]}) | "
        + (
            "a régua de calibração (comparável com a main)"
            if days == DAYS
            else "ciclo semanal — NÃO é a régua de 30 dias, não compare "
            "os números com ela"
        )
    )
    lines.append(
        f"Período operado: {janela['periodo_operado'][0]} -> {janela['periodo_operado'][1]}"
    )
    lines.append(
        f"Candles operados: {janela['candles_operados']} (5m) | "
        f"sinais BUY={resumo['sinais'].get('BUY', 0)} "
        f"SELL={resumo['sinais'].get('SELL', 0)}"
    )
    lines.append(
        f"Posições fechadas: {resumo['posicoes_fechadas']} | ganhos (líq.): "
        f"{resumo['ganhos_liquidos']} | perdas (líq.): {resumo['perdas_liquidas']} | "
        f"stops: {resumo['stops_executados']} | CLOSE: {resumo['fechamentos_por_close']} "
        f"(inversões: {resumo['inversoes']}, travadas: "
        f"{resumo['inversoes_travadas_pela_regra_do_dia']})"
    )
    lines.append(
        "Fechamentos por motivo: "
        + ", ".join(
            f"{reason}={values['quantidade']}"
            for reason, values in report["fechamentos_por_motivo"].items()
        )
    )
    lines.append(
        f"Taxas totais (0,04% por lado): {_fmt(resumo['taxas_totais'])} | "
        f"Slippage total (0,05% por perna): {_fmt(resumo['slippage_total'])}"
    )
    lines.append(
        f"Patrimônio bruto: 10.000,00 -> {_fmt(resumo['patrimonio_final_bruto'])} | "
        f"realizado bruto: {_fmt(resumo['realizado_bruto'])}"
    )
    lines.append(
        f"Patrimônio LÍQUIDO: 10.000,00 -> {_fmt(resumo['patrimonio_final_liquido'])} | "
        f"realizado líquido: {_fmt(resumo['realizado_liquido'])}"
    )
    lines.append(
        f"Pico de patrimônio (bruto): {_fmt(resumo['pico_patrimonio_bruto'])} | "
        f"maior queda do pico: {_fmt(resumo['maior_queda_do_pico'])}"
    )
    lines.append(
        f"Maior ganho líq.: {_fmt(resumo['maior_ganho_liquido'])} | "
        f"maior perda líq.: {_fmt(resumo['maior_perda_liquida'])}"
    )
    inside = report["dentro_da_amostra"]
    outside = report["fora_da_amostra"]
    lines.append(
        f"Dentro da amostra ({inside['periodo']}): {inside['posicoes_fechadas']} "
        f"operações, líquido {_fmt(inside['resultado_liquido'])}"
    )
    lines.append(
        f"Fora da amostra ({outside['periodo']}): {outside['posicoes_fechadas']} "
        f"operações, líquido {_fmt(outside['resultado_liquido'])}"
    )
    lines.append(
        f"Patrimônio líquido no corte (fim do {in_days}º dia): "
        f"{_fmt(report['patrimonio_liquido_no_corte'])}"
    )
    mc = report["monte_carlo"]
    if mc:
        lines.append(
            f"Monte Carlo ({mc['runs']} sorteios, semente {mc['seed']}): "
            f"patrimônio final mediana {_fmt(mc['patrimonio_final_mediana'])}, "
            f"pior {_fmt(mc['patrimonio_final_pior'])}, melhor "
            f"{_fmt(mc['patrimonio_final_melhor'])}, p05 "
            f"{_fmt(mc['patrimonio_final_p05'])}, p95 "
            f"{_fmt(mc['patrimonio_final_p95'])}; chance de prejuízo: "
            f"{mc['probabilidade_de_prejuizo'] * 100:.1f}%"
        )
    comp = report["comparacao_com_regua"]
    if comp.get("aplicavel"):
        lines.append(
            f"Régua da main (antes): líquido {_fmt(comp['regua_main_antes']['patrimonio_final_liquido'])} "
            f"em {comp['regua_main_antes']['posicoes_fechadas']} operações, taxas "
            f"{_fmt(comp['regua_main_antes']['taxas_totais'])} | "
            f"Honesto (depois): líquido {_fmt(comp['backtest_honesto_depois']['patrimonio_final_liquido'])} "
            f"em {comp['backtest_honesto_depois']['posicoes_fechadas']} operações, taxas "
            f"{_fmt(comp['backtest_honesto_depois']['taxas_totais'])} + slippage "
            f"{_fmt(comp['backtest_honesto_depois']['slippage_total'])}"
        )
    elif comp.get("motivo"):
        lines.append(f"Comparação com a régua: não se aplica. {comp['motivo']}")
    else:
        lines.append(
            f"Honesto: líquido {_fmt(comp['backtest_honesto_depois']['patrimonio_final_liquido'])} "
            f"em {comp['backtest_honesto_depois']['posicoes_fechadas']} operações, taxas "
            f"{_fmt(comp['backtest_honesto_depois']['taxas_totais'])} + slippage "
            f"{_fmt(comp['backtest_honesto_depois']['slippage_total'])} "
            "(sem régua anterior para esta moeda — a régua da main só existe para BTCUSDT)"
        )
    if resumo["posicao_aberta_no_fim"]:
        pos = resumo["posicao_aberta_no_fim"]
        base_asset = str(janela.get("simbolo", "BTCUSDT")).replace("USDT", "")
        lines.append(
            f"Posição ABERTA no fim: {pos['side']} {pos['qty']} {base_asset} entrada "
            f"{pos['entrada']:.2f} atual {pos['atual']:.2f} stop {pos['stop']:.2f} "
            "(não forçada a fechar; taxa de saída ainda não cobrada)"
        )
    lines.append("")
    lines.append("PREMISSAS (o que o backtest assume e o que NÃO modela):")
    for assumption in report["premissas"]:
        lines.append(f"- {assumption}")
    lines.append("")
    lines.append(report["o_que_este_backtest_nao_prova"])
    return "\n".join(lines)
