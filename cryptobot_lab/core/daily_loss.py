"""Regra de perda máxima do dia (limite diário de perda).

Fórmula aprovada pelo usuário (2026-12-05):

    limite do dia = max(2% do patrimônio total, 50% do lucro já realizado no dia)

Quando a perda realizada do dia atinge o limite, o motor bloqueia NOVAS
entradas até o fim do dia (calendário UTC). Posições já abertas continuam
sendo gerenciadas normalmente (stop/trailing e fechamentos manuais não são
bloqueados pela trava).

Exemplo, com conta de 10.000 USDT:
- Dia sem lucro ainda (realizado 0): limite = max(200, 0) = 200. Se perder
  200 no dia, param as novas entradas.
- Dia com 400 de lucro (realizado +400): limite = max(200, 200) = 200. Pode
  devolver até 200 desse lucro antes de parar — o dia ainda terminaria com
  200 de lucro.
- Dia com 1.000 de lucro: limite = max(200, 500) = 500.

Definições (para não haver ambiguidade):
- ``realized_today`` é o P&L realizado LÍQUIDO do dia (soma dos fechamentos
  do dia, já com taxas), em USDT. Pode ser negativo (prejuízo do dia).
- ``perda_do_dia = max(0, -realized_today)``. Se o dia está no lucro, a
  perda é 0 e a trava nunca bate — o piso de 2% só limita a perda acumulada,
  não o lucro.
- A trava bate quando ``perda_do_dia >= limite``. Ou seja, perder
  exatamente o limite já bloqueia novas entradas.

Os percentuais são configuráveis em Settings (``daily_loss_pct`` e
``daily_loss_profit_share_pct``), com defaults 2.0 e 50.0.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from cryptobot_lab.data.database import Database
from cryptobot_lab.money import FOUR_DP, ZERO, quantize_money, to_money

DEFAULT_DAILY_LOSS_PCT = 2.0
DEFAULT_DAILY_LOSS_PROFIT_SHARE_PCT = 50.0

# Mesma ordem de grandeza do teto usado na tela de transações: cobre o dia
# inteiro sem varrer o banco todo a cada checagem de entrada.
_REALIZED_TODAY_TRADE_LIMIT = 10000


def daily_loss_limit(
    total_equity,
    realized_today,
    loss_pct: float = DEFAULT_DAILY_LOSS_PCT,
    profit_share_pct: float = DEFAULT_DAILY_LOSS_PROFIT_SHARE_PCT,
) -> Decimal:
    """Limite de perda do dia, em USDT (Decimal).

    ``max(total_equity * loss_pct / 100, max(0, realized_today) * profit_share_pct / 100)``.
    Só o lucro positivo do dia alimenta a segunda perna: num dia no prejuízo
    ela vale 0 e o limite é o piso de ``loss_pct`` do patrimônio.
    Os percentuais continuam float (são proporções, não dinheiro) e viram
    Decimal só na multiplicação.
    """
    equity_part = max(ZERO, to_money(total_equity)) * to_money(loss_pct) / Decimal(100)
    profit_part = max(ZERO, to_money(realized_today)) * to_money(profit_share_pct) / Decimal(100)
    return max(equity_part, profit_part)


def daily_loss_so_far(realized_today) -> Decimal:
    """Perda acumulada do dia, em USDT (0 quando o dia está no lucro)."""
    return max(ZERO, -to_money(realized_today))


def daily_limit_hit(
    realized_today,
    total_equity,
    loss_pct: float = DEFAULT_DAILY_LOSS_PCT,
    profit_share_pct: float = DEFAULT_DAILY_LOSS_PROFIT_SHARE_PCT,
) -> bool:
    """True quando a perda do dia atingiu (ou passou) o limite do dia."""
    return daily_loss_so_far(realized_today) >= daily_loss_limit(
        total_equity, realized_today, loss_pct, profit_share_pct
    )


def _parse_utc(value: str) -> datetime | None:
    """Timestamp ISO -> datetime UTC; None quando inválido ou vazio."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _trade_realized_pnl(
    trade,
    position,
    entry_fee_total=ZERO,
    entry_qty_total=ZERO,
) -> Decimal:
    """P&L realizado de um trade de fechamento (long ou short), já com taxas.

    Mesma fórmula de ``transaction_view._trade_realized_pnl``: bruto pela
    diferença entre preço de saída e preço médio de entrada, menos taxa de
    saída e menos a parte proporcional da taxa de entrada. Tudo Decimal;
    a quantidade vira Decimal só para a proporção (não é dinheiro).
    """
    if trade.is_entry:
        return ZERO
    avg_entry = to_money(position.avg_entry_price) if position else to_money(trade.price)
    pos_side = position.side if position else ("long" if trade.side == "sell" else "short")
    qty = to_money(trade.quantity)
    if pos_side == "short":
        gross = (avg_entry - to_money(trade.price)) * qty
    else:
        gross = (to_money(trade.price) - avg_entry) * qty
    entry_fee_share = ZERO
    entry_qty_total = to_money(entry_qty_total)
    if entry_qty_total > 0:
        entry_fee_share = to_money(entry_fee_total) * min(
            Decimal(1), qty / entry_qty_total
        )
    exit_cost = to_money(trade.total_cost or trade.fee or 0)
    return gross - exit_cost - entry_fee_share


def _entry_fee_totals(database: Database) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    """Taxa e quantidade de entrada acumuladas por posição (Decimal)."""
    fees: dict[int, Decimal] = {}
    quantities: dict[int, Decimal] = {}
    for trade in database.get_all_trades(limit=_REALIZED_TODAY_TRADE_LIMIT):
        if not trade.is_entry or trade.position_id <= 0:
            continue
        fees[trade.position_id] = fees.get(trade.position_id, ZERO) + to_money(
            trade.total_cost or trade.fee or 0
        )
        quantities[trade.position_id] = (
            quantities.get(trade.position_id, ZERO) + to_money(trade.quantity)
        )
    return fees, quantities


def realized_pnl_today_utc(
    database: Database,
    day: date | None = None,
    *,
    trades=None,
    positions=None,
    entry_fee_totals=None,
) -> float:
    """P&L realizado líquido do dia (calendário UTC), em USDT.

    Soma os trades de fechamento (``is_entry=False``) de posições locais
    cujo ``executed_at`` cai no dia UTC informado (hoje, por padrão).
    Ordens importadas da Binance sem posição local (``position_id <= 0``)
    ficam fora, como em ``transaction_view.realized_pnl_today`` — a
    diferença aqui é a base de data: UTC, e não o fuso local.

    ``trades`` / ``positions`` / ``entry_fee_totals`` (opcionais) recebem
    dados já lidos pelo chamador (ex.: o cache do refresh do dashboard),
    para não varrer o banco de novo; sem eles, lê do banco como antes.
    Devolve Decimal (arredondado a 4 casas, como antes).
    """
    target = day or datetime.now(timezone.utc).date()
    if positions is None:
        positions = database.get_all_positions()
    positions_map = {position.id: position for position in positions}
    if entry_fee_totals is None:
        entry_fee_totals = _entry_fee_totals(database)
    entry_fees, entry_quantities = entry_fee_totals
    total = ZERO
    if trades is None:
        trades = database.get_all_trades(limit=_REALIZED_TODAY_TRADE_LIMIT)
    for trade in trades:
        if trade.is_entry or trade.position_id <= 0:
            continue
        executed = _parse_utc(trade.executed_at)
        if executed is None or executed.date() != target:
            continue
        total += _trade_realized_pnl(
            trade,
            positions_map.get(trade.position_id),
            entry_fees.get(trade.position_id, ZERO),
            entry_quantities.get(trade.position_id, ZERO),
        )
    return quantize_money(total, FOUR_DP)


@dataclass(frozen=True)
class DailyLossStatus:
    """Foto da regra do dia num instante: limite, realizado, perda e trava."""

    limit: Decimal
    realized_today: Decimal
    loss_today: Decimal
    total_equity: Decimal
    hit: bool


def daily_loss_status(
    database: Database,
    settings=None,
    day: date | None = None,
    *,
    wallet=None,
    trades=None,
    positions=None,
    entry_fee_totals=None,
) -> DailyLossStatus:
    """Avalia a regra do dia com os percentuais de Settings e a carteira atual.

    ``settings`` pode ser omitido (lê do banco). O patrimônio é o
    ``total_equity`` da carteira carregada (disponível + investido +
    não realizado). ``wallet`` / ``trades`` / ``positions`` /
    ``entry_fee_totals`` (opcionais) recebem dados já lidos pelo chamador,
    para não reler o banco; sem eles, lê do banco como antes.
    """
    if settings is None:
        settings = database.load_settings()
    if wallet is None:
        wallet = database.load_wallet()
    total_equity = to_money(wallet.total_equity)
    if total_equity <= 0:
        total_equity = (
            to_money(wallet.available_balance)
            + to_money(wallet.invested_capital)
            + to_money(wallet.unrealized_pnl)
        )
    realized_today = realized_pnl_today_utc(
        database,
        day=day,
        trades=trades,
        positions=positions,
        entry_fee_totals=entry_fee_totals,
    )
    limit = daily_loss_limit(
        total_equity,
        realized_today,
        settings.daily_loss_pct,
        settings.daily_loss_profit_share_pct,
    )
    loss_today = daily_loss_so_far(realized_today)
    return DailyLossStatus(
        limit=limit,
        realized_today=realized_today,
        loss_today=loss_today,
        total_equity=total_equity,
        # Uma só comparação, em daily_limit_hit: a trava aqui e nos testes
        # nunca mais diverge.
        hit=daily_limit_hit(
            realized_today,
            total_equity,
            settings.daily_loss_pct,
            settings.daily_loss_profit_share_pct,
        ),
    )
