"""Backtest honesto do Criptobot (Lote 9 — Decisão 6).

Roda a ``trend_trail`` de verdade (o mesmo código do robô ao vivo: estratégia,
dimensionamento por risco, pausa pós-stop, CLOSE e regra diária) sobre candles
reais da Binance Futures, numa janela fixa de 30 dias, e devolve números com
custos explícitos. Não é o robô ao vivo: nada aqui envia ordem, e nenhum
parâmetro da estratégia muda por causa do resultado — o backtest é só régua
de calibração (decisão do Cristiano, 2026-12-05).

O que este runner faz diferente do script solto que existia antes
(``backtest_30d.py`` e suas variantes dos lotes 9):

1. **Relógio simulado.** O robô ao vivo grava cada trade com a data real, e
   a regra diária ("sem novas entradas quando a perda do dia bate o limite")
   olha o dia UTC do trade. No script solto, os 30 dias de backtest caíam
   todos no mesmo dia do calendário (o dia em que o script rodava): depois
   que a perda acumulada batia ~200 USDT, nenhuma entrada nova era aceita
   no resto da simulação — 207 decisões travadas num único dia UTC no
   backtest do CLOSE. Aqui o relógio é simulado: cada trade é gravado com
   a data do candle que o gerou, e a regra diária é avaliada no dia do
   backtest, como o robô faria ao vivo. O código do robô não foi mudado
   para isso: o runner só ajusta o "hoje" que a regra diária enxerga
   (``cryptobot_lab.core.daily_loss.datetime``) e a data gravada nos
   trades do banco temporário do backtest.
2. **Slippage explícito.** Derrapagem de 0,05% sobre o nocional de cada
   perna (entrada e saída), cobrada como custo visível no relatório —
   nunca escondida dentro do preço.
3. **Motivo de cada fechamento.** Stop, trailing (stop que já tinha
   subido antes de bater), CLOSE (virada confirmada) ou manual.
4. **Dentro/fora da amostra + Monte Carlo.** Ver ``report.py``.

Uso (a partir da raiz do repositório, com o venv do projeto)::

    python -m cryptobot_lab.backtest.runner --days 30 --out backtest_30d_honesto.json
    python -m cryptobot_lab.backtest.runner --days 7 --out backtest_7d_honesto.json

A janela é um parâmetro (``--days``), com 30 dias como padrão — a régua
de 30 dias continua funcionando exatamente como antes. Com 7 dias, a
janela é a MESMA janela final (termina em 05/12/2026, ou seja,
28/11 a 05/12/2026), com os mesmos 300 candles de aquecimento, as
mesmas taxas, a mesma derrapagem e as mesmas premissas — só a janela
muda. A divisão dentro/fora da amostra é proporcional à janela
(primeiros ~2/3 dentro, o resto fora): 30 dias -> 20 dentro + 10 fora;
7 dias -> 5 dentro + 2 fora. Com 7 dias, o "fora da amostra" tem só
2 dias — é uma validação fraca, e o relatório diz isso com clareza.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from cryptobot_lab.core import daily_loss as daily_loss_module
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import Database, Settings
from cryptobot_lab.money import ZERO, to_money

from cryptobot_lab.backtest import report as report_module

SYMBOL = "BTCUSDT"
STRATEGY_ID = "trend_trail"

# Janela de 30 dias operados por padrão (a régua dos lotes 0–9), em UTC.
# Fim: 2026-12-05 21:52 — o último candle completo de 5m abre às 21:45.
# O fim é FIXO: qualquer janela (7 ou 30 dias) termina aqui; só o
# começo muda. 7 dias -> 28/11 a 05/12/2026.
WINDOW_END = datetime(2026, 12, 5, 21, 52, tzinfo=timezone.utc)
DAYS = 30  # padrão; use --days para outra janela (ex.: 7, ciclo semanal)
DEFAULT_DAYS = DAYS
WARMUP_5M = 300  # candles de aquecimento, sem operar
IN_SAMPLE_DAYS = 20  # primeiros 20 dias (de 30): dentro da amostra
OUT_SAMPLE_DAYS = 10  # últimos 10 dias (de 30): fora da amostra (validação)
CANDLES_PER_DAY_5M = 288  # 24h * 12 candles de 5m por hora
INITIAL_EQUITY = Decimal("10000")

# Custos: taxa taker 0,04% por lado (Binance Futures) e derrapagem de
# 0,05% por perna — ver report.py (SLIPPAGE_CHOICE) para o porquê.
TAKER_FEE_PCT = Decimal("0.0004")
SLIPPAGE_PCT = Decimal("0.0005")

MONTE_CARLO_RUNS = 1000
MONTE_CARLO_SEED = 42

KLINES_BASE = "https://testnet.binancefuture.com/fapi/v1/klines"
INTERVAL_MS = {"5m": 300_000, "15m": 900_000}

CLOSE_REASONS = ("stop", "trailing", "close", "manual", "outro")


def split_days(days: int) -> tuple[int, int]:
    """Divide a janela em dentro/fora da amostra, proporcional ao tamanho.

    A regra é sempre a mesma: os primeiros ~2/3 da janela são "dentro
    da amostra" (para observar) e o resto é "fora da amostra" (para
    validar). Com 30 dias dá 20 + 10, igual a antes; com 7 dias dá
    5 + 2. Janela de 1 dia não tem fora da amostra (1 + 0) — o relatório
    diz isso, em vez de inventar uma divisão que não existe.
    """
    if days <= 1:
        return days, 0
    inside = max(1, round(days * 2 / 3))
    inside = min(inside, days - 1)
    return inside, days - inside


def window_dates(days: int) -> tuple[datetime, datetime]:
    """Começo e fim da janela operada, em UTC.

    O fim é sempre WINDOW_END (05/12/2026 21:52); o começo recua
    ``days`` dias a partir dele. 7 dias -> 28/11/2026 21:52.
    """
    return WINDOW_END - timedelta(days=days), WINDOW_END


def window_candle_counts(days: int) -> tuple[int, int]:
    """Quantos candles de 5m a janela tem: (operados, total com aquecimento)."""
    operated = days * CANDLES_PER_DAY_5M
    return operated, operated + WARMUP_5M


# ---------------------------------------------------------------------------
# Custos e motivo de fechamento (funções puras, testadas à mão)
# ---------------------------------------------------------------------------


def fee_for(notional) -> Decimal:
    """Taxa taker de uma perna: 0,04% do nocional (quantidade × preço)."""
    return to_money(notional) * TAKER_FEE_PCT


def slippage_for(notional) -> Decimal:
    """Derrapagem de uma perna: 0,05% do nocional (quantidade × preço)."""
    return to_money(notional) * SLIPPAGE_PCT


def classify_stop_close(initial_stop, current_stop, side: str) -> str:
    """Motivo de um fechamento por stop: ``stop`` ou ``trailing``.

    Se o stop já tinha andado a favor da posição antes de bater (subiu
    num long, desceu num short), o fechamento foi pelo trailing — o
    lucro parcial já estava protegido. Se o stop ainda era o inicial,
    foi o stop original.
    """
    initial = to_money(initial_stop)
    current = to_money(current_stop)
    if side == "long":
        moved = current > initial
    else:
        moved = current < initial
    return "trailing" if moved else "stop"


def split_by_close(records: list[dict], cut_ms: int) -> tuple[list[dict], list[dict]]:
    """Separa as posições fechadas em dentro/fora da amostra.

    A posição conta no período em que FECHOU (pela data do candle de
    fechamento). Posição aberta na virada do corte só conta quando
    fechar — ela não é dividida no meio.
    """
    inside = [r for r in records if r["exit_ts"] < cut_ms]
    outside = [r for r in records if r["exit_ts"] >= cut_ms]
    return inside, outside


def trade_pct_returns(records: list[dict]) -> list[float]:
    """Retorno de cada operação em % do patrimônio que havia na hora.

    ``equity_before`` é o patrimônio líquido logo antes do fechamento.
    O Monte Carlo reembaralha estes retornos: a ordem muda a composição
    do patrimônio, então o resultado final muda — é isso que o Monte
    Carlo mede.
    """
    returns = []
    for record in records:
        before = to_money(record.get("equity_before") or 0)
        if before > 0:
            returns.append(float(to_money(record["net"]) / before))
    return returns


def monte_carlo(
    returns_pct: list[float],
    initial_equity: Decimal = INITIAL_EQUITY,
    runs: int = MONTE_CARLO_RUNS,
    seed: int = MONTE_CARLO_SEED,
) -> dict | None:
    """Monte Carlo simples e honesto: sorteia as operações COM reposição.

    Cada sorteio monta uma nova sequência de N operações sorteadas com
    reposição (bootstrap) a partir dos retornos observados, e aplica os
    retornos sobre o patrimônio inicial. Devolve a distribuição do
    patrimônio final e da maior queda do pico no caminho. Semente fixa:
    o mesmo comando dá sempre o mesmo resultado.

    Por que COM reposição? Reembaralhar sem reposição não mudaria o
    patrimônio final — o produto dos retornos não depende da ordem, só
    o caminho (drawdown) mudaria. Sorteando com reposição, a composição
    de cada sorteio muda (algumas operações se repetem, outras ficam de
    fora) e o final varia de verdade.

    Limite honesto: o sorteio preserva cada operação observada, mas
    destrói a sequência real e assume que o futuro sorteia operações
    parecidas com as do passado. É um teste de robustez, não uma
    previsão.
    """
    import random

    if not returns_pct:
        return None
    rng = random.Random(seed)
    start = float(initial_equity)
    finals: list[float] = []
    max_drawdowns: list[float] = []
    for _ in range(runs):
        sampled = rng.choices(returns_pct, k=len(returns_pct))
        equity = start
        peak = start
        worst_dd = 0.0
        for ret in sampled:
            equity *= 1.0 + ret
            peak = max(peak, equity)
            worst_dd = min(worst_dd, equity - peak)
        finals.append(equity)
        max_drawdowns.append(worst_dd)
    finals.sort()
    max_drawdowns.sort()

    def _pct(values: list[float], pct: float) -> float:
        index = min(len(values) - 1, max(0, int(pct * len(values))))
        return values[index]

    losses = sum(1 for value in finals if value < start)
    return {
        "runs": runs,
        "seed": seed,
        "trades_usados": len(returns_pct),
        "patrimonio_final_mediana": round(_pct(finals, 0.50), 2),
        "patrimonio_final_p05": round(_pct(finals, 0.05), 2),
        "patrimonio_final_p95": round(_pct(finals, 0.95), 2),
        "patrimonio_final_pior": round(finals[0], 2),
        "patrimonio_final_melhor": round(finals[-1], 2),
        "probabilidade_de_prejuizo": round(losses / runs, 4),
        "maior_queda_mediana": round(_pct(max_drawdowns, 0.50), 2),
        "maior_queda_p95": round(_pct(max_drawdowns, 0.95), 2),
    }


# ---------------------------------------------------------------------------
# Relógio simulado (só dentro do backtest, nunca no robô ao vivo)
# ---------------------------------------------------------------------------


class _SimClock(datetime):
    """``datetime`` que responde "agora" com a data do candle do backtest.

    A regra diária usa ``datetime.now(timezone.utc)`` para saber que dia
    é hoje. Sem isto, os 30 dias do backtest cairiam todos no dia real
    em que o script roda, e a trava do dia bloquearia o resto da
    simulação depois da primeira perda acumulada de ~200 USDT. O relógio
    simulado só é instalado durante ``run_backtest`` e é restaurado no
    fim — o código do robô não muda.
    """

    _now: datetime = datetime(2026, 11, 5, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):  # noqa: D102 - espelha datetime.now
        current = cls._now
        if tz is None:
            return current.replace(tzinfo=None)
        return current.astimezone(tz)


@contextmanager
def simulated_clock():
    """Instala o relógio simulado em ``daily_loss`` e restaura no fim."""
    original = daily_loss_module.datetime
    daily_loss_module.datetime = _SimClock
    try:
        yield _SimClock
    finally:
        daily_loss_module.datetime = original


# ---------------------------------------------------------------------------
# Busca de candles (Binance Futures, dados públicos, sem login)
# ---------------------------------------------------------------------------


def fetch_klines(interval: str, start_ms: int, end_ms: int, symbol: str = SYMBOL) -> list[Candle]:
    """Busca todos os candles no intervalo, paginando (limite 1500)."""
    step = INTERVAL_MS[interval]
    candles: list[Candle] = []
    cursor = start_ms
    while cursor < end_ms:
        url = (
            f"{KLINES_BASE}?symbol={symbol}&interval={interval}&limit=1500"
            f"&startTime={cursor}&endTime={end_ms}"
        )
        req = urllib.request.Request(
            url, headers={"User-Agent": "criptobot-backtest/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        if not raw:
            break
        for k in raw:
            candles.append(
                Candle(
                    timestamp=int(k[0]),
                    open=float(k[1]),
                    high=float(k[2]),
                    low=float(k[3]),
                    close=float(k[4]),
                    volume=float(k[5]),
                )
            )
        last_ts = int(raw[-1][0])
        if last_ts + step <= cursor:
            break
        cursor = last_ts + step
        time.sleep(0.2)
    # O último candle ainda está formando: descarta, como o motor real.
    if candles:
        candles = candles[:-1]
    return candles


def fetch_window(
    days: int = DAYS, symbol: str = SYMBOL
) -> tuple[list[Candle], list[Candle]]:
    """Busca a janela de ``days`` dias + aquecimento, nos dois timeframes.

    O fim é sempre 05/12/2026: com 7 dias a janela operada é
    28/11 a 05/12/2026; com 30 dias (padrão), 05/11 a 05/12/2026.
    ``symbol`` (Lote 10 — Multi-moedas) é a moeda buscada.
    """
    end_ms = int(WINDOW_END.timestamp() * 1000)
    operated, total = window_candle_counts(days)
    start_ms = end_ms - (total + CANDLES_PER_DAY_5M) * 300_000
    kl5 = fetch_klines("5m", start_ms, end_ms, symbol=symbol)
    kl15 = fetch_klines("15m", start_ms, end_ms, symbol=symbol)
    # Corta para exatamente ``days`` dias operados + 300 de aquecimento.
    kl5 = kl5[-total:]
    kl15 = [c for c in kl15 if c.timestamp >= kl5[0].timestamp - 900_000]
    return kl5, kl15


def fmt_ts(ms: int) -> str:
    """Timestamp (ms) -> 'dia/mês hora:min' no fuso local."""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(
        datetime.now().astimezone().tzinfo
    ).strftime("%d/%m %H:%M")


# ---------------------------------------------------------------------------
# O backtest em si (usa o código real do robô, não uma cópia da lógica)
# ---------------------------------------------------------------------------


@dataclass
class _OpenTrade:
    position_id: int
    side: str
    initial_stop: Decimal


@dataclass
class BacktestResult:
    """Tudo que o relatório precisa, já calculado pelo runner."""

    symbol: str = SYMBOL
    records: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    equity_curve: list[dict] = field(default_factory=list)
    signals: dict = field(default_factory=dict)
    stops: int = 0
    closes_close: int = 0
    inversions: int = 0
    inversions_blocked: int = 0
    daily_blocks: int = 0
    pause_blocks: int = 0
    cap_blocks: int = 0
    trades_recorded: int = 0
    total_fees: Decimal = ZERO
    total_slippage: Decimal = ZERO
    gross_equity_final: Decimal = ZERO
    gross_realized: Decimal = ZERO
    net_equity_final: Decimal = ZERO
    net_realized: Decimal = ZERO
    peak_gross_equity: Decimal = ZERO
    max_drawdown_gross: Decimal = ZERO
    open_position: dict | None = None
    operated_start_ts: int = 0
    operated_end_ts: int = 0
    window_start_ts: int = 0
    window_end_ts: int = 0
    candles_5m: int = 0
    candles_operated: int = 0
    cut_ts: int = 0
    equity_at_cut: Decimal = ZERO
    sizing: dict = field(default_factory=dict)
    days: int = DAYS
    in_sample_days: int = IN_SAMPLE_DAYS
    out_sample_days: int = OUT_SAMPLE_DAYS

    def to_dict(self) -> dict:
        """Versão JSON do resultado (Decimal vira float com 2 casas)."""

        def _money(value) -> float:
            return round(float(to_money(value)), 2)

        return {
            "symbol": self.symbol,
            "records": [
                {
                    **r,
                    "gross": _money(r["gross"]),
                    "fees": _money(r["fees"]),
                    "slippage": _money(r["slippage"]),
                    "net": _money(r["net"]),
                    "equity_before": _money(r["equity_before"]),
                }
                for r in self.records
            ],
            "events": self.events,
            "equity_curve": self.equity_curve,
            "signals": self.signals,
            "stops": self.stops,
            "closes_close": self.closes_close,
            "inversions": self.inversions,
            "inversions_blocked": self.inversions_blocked,
            "daily_blocks": self.daily_blocks,
            "pause_blocks": self.pause_blocks,
            "cap_blocks": self.cap_blocks,
            "trades_recorded": self.trades_recorded,
            "total_fees": _money(self.total_fees),
            "total_slippage": _money(self.total_slippage),
            "gross_equity_final": _money(self.gross_equity_final),
            "gross_realized": _money(self.gross_realized),
            "net_equity_final": _money(self.net_equity_final),
            "net_realized": _money(self.net_realized),
            "peak_gross_equity": _money(self.peak_gross_equity),
            "max_drawdown_gross": _money(self.max_drawdown_gross),
            "open_position": self.open_position,
            "operated_start_ts": self.operated_start_ts,
            "operated_end_ts": self.operated_end_ts,
            "window_start_ts": self.window_start_ts,
            "window_end_ts": self.window_end_ts,
            "candles_5m": self.candles_5m,
            "candles_operated": self.candles_operated,
            "cut_ts": self.cut_ts,
            "equity_at_cut": _money(self.equity_at_cut),
            "sizing": self.sizing,
            "days": self.days,
            "in_sample_days": self.in_sample_days,
            "out_sample_days": self.out_sample_days,
        }


def _rewrite_new_trades(db: Database, watermark: int, candle_close: datetime):
    """Grava a data do candle nos trades novos do banco temporário.

    O executor grava ``executed_at`` com o relógio real da máquina. No
    backtest isso colocaria os 30 dias todos "hoje" e quebraria a regra
    diária (ver o docstring do módulo). Aqui a data é corrigida para a
    do candle que gerou o trade, logo depois de cada passo — o próximo
    candle já enxerga a data certa. Só o banco temporário do backtest
    é tocado; o banco do robô ao vivo nunca passa por aqui.
    """
    stamp = candle_close.isoformat(timespec="seconds")
    with db.connection() as conn:
        cur = conn.execute("SELECT MAX(id) FROM trades")
        row = cur.fetchone()
        new_max = row[0] if row and row[0] is not None else watermark
        if new_max > watermark:
            conn.execute(
                "UPDATE trades SET executed_at = ? WHERE id > ?",
                (stamp, watermark),
            )
            conn.commit()
        return new_max


def _position_costs(db: Database, position_id: int):
    """Taxas + slippage de uma posição, a partir dos trades registrados.

    Cada perna (entrada e saída) paga 0,04% de taxa e 0,05% de
    derrapagem sobre o nocional (quantidade × preço de execução).
    """
    fees = ZERO
    slippage = ZERO
    for trade in db.get_trades_for_position(position_id):
        notional = to_money(trade.quantity) * to_money(trade.price)
        fees += fee_for(notional)
        slippage += slippage_for(notional)
    return fees, slippage


def run_backtest(
    candles_5m: list[Candle],
    candles_15m: list[Candle],
    *,
    initial_equity: Decimal = INITIAL_EQUITY,
    warmup: int = WARMUP_5M,
    days: int = DAYS,
    in_sample_days: int | None = None,
    symbol: str = SYMBOL,
) -> BacktestResult:
    """Roda a trend_trail real sobre os candles dados e devolve o resultado.

    Os candles de 5m alimentam a estratégia; os de 15m, o filtro de
    direção. O motor é o ``ExecutionEngine`` de verdade, em modo
    Simulado, com a regra diária e o porteiro de risco ligados — a
    única diferença para o ao vivo é o relógio simulado e o banco
    temporário.

    ``days`` é o tamanho da janela operada (30 por padrão, 7 no ciclo
    semanal). A divisão dentro/fora da amostra é proporcional à janela
    (ver ``split_days``); com 30 dias continua 20 + 10, como antes.
    ``symbol`` (Lote 10 — Multi-moedas) é a moeda deste backtest: cada
    moeda roda separada, com seu próprio banco temporário e patrimônio
    inicial.
    """
    result = BacktestResult(symbol=symbol)
    result.days = days
    if in_sample_days is None:
        in_sample_days, out_sample_days = split_days(days)
    else:
        out_sample_days = max(0, days - in_sample_days)
    result.in_sample_days = in_sample_days
    result.out_sample_days = out_sample_days
    result.window_start_ts = candles_5m[0].timestamp
    result.window_end_ts = candles_5m[-1].timestamp
    result.candles_5m = len(candles_5m)
    result.candles_operated = max(0, len(candles_5m) - warmup)
    result.operated_start_ts = candles_5m[warmup].timestamp
    result.operated_end_ts = candles_5m[-1].timestamp
    cut_index = warmup + in_sample_days * CANDLES_PER_DAY_5M
    # Janela curta (ex.: teste com candles sintéticos): o corte cai no
    # último candle e tudo fica dentro da amostra.
    cut_index = min(cut_index, len(candles_5m) - 1)
    result.cut_ts = candles_5m[cut_index].timestamp

    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "backtest.db")
        db.initialize()
        db.reset_wallet(initial_equity)
        db.save_settings(
            Settings(
                execution_mode="simulated",
                execution_product="usdm_futures",
                bot_enabled=True,
            )
        )
        engine = ExecutionEngine(db)
        strategy = TrendTrailStrategy(db, engine, symbol=symbol)
        strategy.entries_enabled = False
        result.sizing = {
            "risk_per_trade_pct": strategy._num("risk_per_trade_pct", 2.0),
            "max_position_pct": strategy._num("max_position_pct", 20.0),
            "taker_fee_pct": float(TAKER_FEE_PCT),
            "slippage_pct": float(SLIPPAGE_PCT),
        }

        open_trade: _OpenTrade | None = None
        recorded_ids: set[int] = set()
        close_reasons: dict[int, str] = {}
        entry_ts_by_id: dict[int, int] = {}
        trade_watermark = 0
        cumulative_fees = ZERO
        cumulative_slippage = ZERO
        htf_idx = 0
        signals = {"BUY": 0, "SELL": 0}
        events: list[dict] = []

        def feed_htf_upto(close_ms: int) -> None:
            nonlocal htf_idx
            while (
                htf_idx < len(candles_15m)
                and candles_15m[htf_idx].timestamp + 900_000 <= close_ms
            ):
                strategy.on_higher_timeframe_candle(candles_15m[htf_idx])
                htf_idx += 1

        def sync_costs(candle_close: datetime) -> None:
            """Soma taxas/slippage dos trades novos e corrige a data deles."""
            nonlocal trade_watermark, cumulative_fees, cumulative_slippage
            with db.connection() as conn:
                rows = conn.execute(
                    "SELECT id, quantity, price FROM trades WHERE id > ?",
                    (trade_watermark,),
                ).fetchall()
            for trade_id, qty, price in rows:
                notional = to_money(qty) * to_money(price)
                cumulative_fees += fee_for(notional)
                cumulative_slippage += slippage_for(notional)
            trade_watermark = _rewrite_new_trades(
                db, trade_watermark, candle_close
            )

        def record_closed(candle: Candle, net_equity_now: Decimal) -> None:
            """Registra posições que fecharam neste candle, com motivo."""
            for pos in db.get_all_positions():
                if pos.status != "closed" or pos.id in recorded_ids:
                    continue
                recorded_ids.add(pos.id)
                fees, slippage = _position_costs(db, pos.id)
                gross = to_money(pos.realized_pnl)
                net = gross - fees - slippage
                reason = close_reasons.get(pos.id, "outro")
                result.records.append(
                    {
                        "position_id": pos.id,
                        "side": pos.side,
                        "qty": float(pos.quantity),
                        "entry_price": float(pos.avg_entry_price),
                        "entry_ts": entry_ts_by_id.get(pos.id, candle.timestamp),
                        "exit_price": float(pos.current_price),
                        "exit_ts": candle.timestamp,
                        "reason": reason,
                        "gross": gross,
                        "fees": fees,
                        "slippage": slippage,
                        "net": net,
                        "equity_before": net_equity_now - net,
                    }
                )

        def check_stop(candle: Candle) -> None:
            """Fecha no stop se o candle tocou nele, como o motor real."""
            nonlocal open_trade
            pos = db.get_open_position(STRATEGY_ID, symbol)
            if not pos or pos.stop_price <= 0:
                return
            hit = (
                candle.low <= pos.stop_price
                if pos.side == "long"
                else candle.high >= pos.stop_price
            )
            if not hit:
                return
            fill = pos.stop_price
            if pos.side == "long" and candle.open < fill:
                fill = candle.open
            elif pos.side == "short" and candle.open > fill:
                fill = candle.open
            if pos.side == "long":
                res = engine.execute_sell(
                    STRATEGY_ID, pos.symbol, fill, close_position=True
                )
            else:
                res = engine.execute_buy(
                    STRATEGY_ID, pos.symbol, fill, quantity=pos.quantity
                )
            if res.success:
                result.stops += 1
                reason = classify_stop_close(
                    open_trade.initial_stop if open_trade else pos.stop_price,
                    pos.stop_price,
                    pos.side,
                )
                close_reasons[pos.id] = reason
                open_trade = None
                strategy.position = None
                strategy.notify_stop_out(pos.side, candle.timestamp)
                events.append(
                    {
                        "quando": fmt_ts(candle.timestamp),
                        "evento": f"STOP {pos.side} @ {fill:.2f} ({reason}) | {res.message}",
                    }
                )
            else:
                events.append(
                    {
                        "quando": fmt_ts(candle.timestamp),
                        "evento": f"STOP FALHOU {pos.side}: {res.message}",
                    }
                )

        with simulated_clock() as clock:
            for i, candle in enumerate(candles_5m):
                close_ms = candle.timestamp + 300_000
                close_dt = datetime.fromtimestamp(
                    close_ms / 1000, tz=timezone.utc
                )
                clock._now = close_dt
                if i < warmup:
                    feed_htf_upto(close_ms)
                    strategy.on_candle_closed(candle)
                    continue
                if i == warmup:
                    strategy.entries_enabled = True
                    print(
                        "Início da operação (após aquecimento): "
                        f"{fmt_ts(candle.timestamp)} | {symbol} {candle.close:.2f} | "
                        f"direção 15m: {strategy._htf_trend or 'indefinida'}"
                    )
                check_stop(candle)
                sync_costs(close_dt)
                feed_htf_upto(close_ms)
                sig = strategy.on_candle_closed(candle)
                if sig.type in (SignalType.BUY, SignalType.SELL, SignalType.CLOSE):
                    if sig.type == SignalType.CLOSE:
                        open_pos = db.get_open_position(STRATEGY_ID, symbol)
                        if open_pos is not None:
                            close_reasons[open_pos.id] = "close"
                        outcome = engine.execute_decision(
                            STRATEGY_ID, symbol, sig
                        )
                        result.closes_close += 1
                        if outcome.success and "Inversão: " in outcome.message:
                            result.inversions += 1
                        elif (
                            outcome.success
                            and "Inversão travada" in outcome.message
                        ):
                            result.inversions_blocked += 1
                        events.append(
                            {
                                "quando": fmt_ts(candle.timestamp),
                                "evento": (
                                    f"CLOSE @ {sig.price:.2f} | {sig.reason} | "
                                    f"{outcome.message}"
                                ),
                            }
                        )
                    else:
                        signals[sig.type.name] += 1
                        outcome = engine.execute_decision(
                            STRATEGY_ID, symbol, sig
                        )
                        events.append(
                            {
                                "quando": fmt_ts(candle.timestamp),
                                "evento": (
                                    f"ENTRADA {sig.type.name} {sig.quantity} "
                                    f"{symbol.replace('USDT', '')} @ "
                                    f"{sig.price:.2f} stop {sig.stop_price:.2f} | "
                                    f"{sig.reason} | {outcome.message}"
                                ),
                            }
                        )
                        if not outcome.success and (
                            "Limite de perda do dia" in outcome.message
                            or "limite de perda do dia" in outcome.message.lower()
                        ):
                            result.daily_blocks += 1
                    if outcome.success and outcome.position is not None:
                        strategy.confirm_entry(outcome.position)
                        fresh = db.get_open_position(STRATEGY_ID, symbol)
                        if fresh is not None and fresh.status == "open":
                            open_trade = _OpenTrade(
                                position_id=fresh.id,
                                side=fresh.side,
                                initial_stop=to_money(fresh.stop_price),
                            )
                            entry_ts_by_id.setdefault(fresh.id, candle.timestamp)
                    sync_costs(close_dt)
                engine.update_position_price(STRATEGY_ID, candle.close, symbol=symbol)
                wallet = db.load_wallet()
                gross_equity = to_money(wallet.total_equity)
                net_equity = gross_equity - cumulative_fees - cumulative_slippage
                result.equity_curve.append(
                    {
                        "quando": fmt_ts(candle.timestamp),
                        "ts": candle.timestamp,
                        "patrimonio_bruto": round(float(gross_equity), 2),
                        "patrimonio_liquido": round(float(net_equity), 2),
                    }
                )
                if i == cut_index - 1:
                    result.equity_at_cut = net_equity
                record_closed(candle, net_equity)

        result.signals = signals
        result.events = events
        result.pause_blocks = getattr(strategy, "_pause_blocks", 0)
        result.cap_blocks = getattr(strategy, "_cap_blocks", 0)
        result.trades_recorded = len(db.get_all_trades(limit=10000))
        result.total_fees = cumulative_fees
        result.total_slippage = cumulative_slippage
        wallet = db.load_wallet()
        result.gross_equity_final = to_money(wallet.total_equity)
        result.gross_realized = to_money(wallet.realized_pnl)
        result.net_equity_final = (
            result.gross_equity_final - cumulative_fees - cumulative_slippage
        )
        result.net_realized = result.gross_realized - cumulative_fees - cumulative_slippage
        gross_points = [
            to_money(point["patrimonio_bruto"]) for point in result.equity_curve
        ]
        result.peak_gross_equity = max(gross_points) if gross_points else INITIAL_EQUITY
        peak = INITIAL_EQUITY
        worst_dd = ZERO
        for point in gross_points:
            peak = max(peak, point)
            worst_dd = min(worst_dd, point - peak)
        result.max_drawdown_gross = worst_dd
        open_pos = db.get_open_position(STRATEGY_ID, symbol)
        if open_pos is not None:
            entry_fees, entry_slip = _position_costs(db, open_pos.id)
            result.open_position = {
                "side": open_pos.side,
                "qty": float(open_pos.quantity),
                "entrada": float(open_pos.avg_entry_price),
                "atual": float(open_pos.current_price),
                "stop": float(open_pos.stop_price),
                "taxas_entrada": round(float(entry_fees), 2),
                "slippage_entrada": round(float(entry_slip), 2),
            }

    return result


# ---------------------------------------------------------------------------
# Linha de comando
# ---------------------------------------------------------------------------


def default_out(days: int, symbol: str = SYMBOL) -> str:
    """Nome padrão do JSON do relatório para a janela e a moeda dadas."""
    if symbol == SYMBOL:
        return f"backtest_{days}d_honesto.json"
    return f"backtest_{days}d_honesto_{symbol}.json"


def build_parser() -> argparse.ArgumentParser:
    """Argumentos de linha de comando do backtest."""
    parser = argparse.ArgumentParser(
        description=(
            "Backtest honesto (trend_trail, uma moeda por vez). "
            "Janela padrão de 30 dias (a régua); --days 7 roda o ciclo semanal."
        )
    )
    parser.add_argument(
        "--symbol",
        default=SYMBOL,
        help="moeda do backtest (ex.: BTCUSDT, ETHUSDT). Padrão: BTCUSDT.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DAYS,
        help=(
            "tamanho da janela operada, em dias (padrão: 30, a régua; "
            "7 = ciclo semanal, 28/11 a 05/12/2026)"
        ),
    )
    parser.add_argument(
        "--out",
        default=None,
        help=(
            "arquivo JSON onde o relatório será salvo "
            "(padrão: backtest_<dias>d_honesto.json)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Busca os candles, roda o backtest, imprime e salva o relatório."""
    args = build_parser().parse_args(argv)
    if args.days < 1:
        print("Erro: --days precisa ser 1 ou mais.")
        return 2
    symbol = str(args.symbol or SYMBOL).strip().upper()
    out = args.out or default_out(args.days, symbol)

    print(f"Buscando candles reais da Binance Futures (testnet, público) — {symbol}...")
    kl5, kl15 = fetch_window(args.days, symbol=symbol)
    print(f"{len(kl5)} candles 5m, {len(kl15)} candles 15m")
    print(
        f"Período total: {fmt_ts(kl5[0].timestamp)} -> {fmt_ts(kl5[-1].timestamp)} | "
        f"{symbol} início {kl5[0].close:.2f} fim {kl5[-1].close:.2f}"
    )

    result = run_backtest(kl5, kl15, days=args.days, symbol=symbol)
    report = report_module.build_report(result)
    print()
    print(report_module.render_text(report))
    Path(out).write_text(
        json.dumps(
            {"resultado": result.to_dict(), "relatorio": report},
            indent=2,
            ensure_ascii=False,
            default=float,
        ),
        encoding="utf-8",
    )
    print()
    print(f"Resultado salvo em {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
