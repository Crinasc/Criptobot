"""Conversão de trades reais do banco para as tabelas/gráficos da interface.

Dinheiro em Decimal (Lote 9 — Decisão 4): P&L, taxas e totais são
Decimal; quantidades continuam float e só viram Decimal na
multiplicação pelo preço. A formatação (``format_price``) aceita
Decimal e mostra 2 casas, como antes.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from cryptobot_lab.data.account_analytics import (
    holdings_from_snapshot,
    prices_from_snapshot,
    realized_pnl_map,
    unrealized_pnl_map,
)
from cryptobot_lab.exchange.auto_sync import preferred_snapshot
from cryptobot_lab.data.database import Database
from cryptobot_lab.core.engine import remaining_entry_cost
from cryptobot_lab.money import FOUR_DP, ZERO, quantize_money, to_money


def format_pair(symbol: str) -> str:
    if symbol.upper().endswith("USDT"):
        return f"{symbol[:-4].upper()}/USDT"
    return symbol.upper()


def format_price(value) -> str:
    return f"{to_money(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def format_quantity(value: float, symbol: str) -> str:
    asset = symbol.upper().replace("USDT", "")
    number = f"{value:,.4f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{number} {asset}"


def parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _trade_realized_pnl(
    trade,
    position,
    entry_fee_total=ZERO,
    entry_qty_total=ZERO,
) -> Decimal:
    """P&L realizado de um trade de fechamento (long ou short), já com taxas.

    Mesma fórmula de ``daily_loss._trade_realized_pnl``. Tudo Decimal;
    a quantidade vira Decimal só para a proporção.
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


def _entry_fee_totals_from_trades(
    trades,
) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    """Taxa e quantidade de entrada acumuladas por posição, de trades já lidos."""
    fees: dict[int, Decimal] = {}
    quantities: dict[int, Decimal] = {}
    for trade in trades:
        if not trade.is_entry or trade.position_id <= 0:
            continue
        fees[trade.position_id] = fees.get(trade.position_id, ZERO) + to_money(
            trade.total_cost or trade.fee or 0
        )
        quantities[trade.position_id] = (
            quantities.get(trade.position_id, ZERO) + to_money(trade.quantity)
        )
    return fees, quantities


def _entry_fee_totals(database: Database) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    """Taxa e quantidade de entrada acumuladas por posição."""
    return _entry_fee_totals_from_trades(database.get_all_trades(limit=10000))


class DashboardCache:
    """Leituras do banco reutilizadas dentro de UM refresh do dashboard.

    O cache vive só durante um refresh (15 s): no refresh seguinte tudo é
    lido de novo, então a tela nunca mostra dado velho de um refresh
    anterior depois que algo mudou. Sem ele, cada refresh lia os mesmos
    10.000 trades 3 vezes (uma por função) e todas as posições 4 vezes.
    """

    def __init__(self, database: Database):
        self._database = database
        self._positions = None
        self._trades = None
        self._entry_fees = None

    def positions(self):
        """Todas as posições (abertas e fechadas), lidas uma só vez."""
        if self._positions is None:
            self._positions = self._database.get_all_positions()
        return self._positions

    def trades(self, limit: int = 500):
        """Trades mais recentes, até ``limit`` (lidos uma só vez, até 10.000)."""
        if self._trades is None:
            self._trades = self._database.get_all_trades(limit=10000)
        return self._trades[:limit]

    def entry_fee_totals(self) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
        """Taxa e quantidade de entrada por posição, calculadas uma só vez."""
        if self._entry_fees is None:
            self._entry_fees = _entry_fee_totals_from_trades(self.trades(10000))
        return self._entry_fees


def load_transaction_rows(
    database: Database,
    limit: int = 500,
    pnl_map: dict[str, float] | None = None,
    cache: "DashboardCache | None" = None,
) -> list[dict]:
    """Converte os trades reais do banco em linhas da tabela de transações.

    ``cache`` (opcional) reutiliza as leituras do refresh atual do
    dashboard; sem ele, cada chamada lê o banco do zero, como antes.
    """
    positions = {
        position.id: position
        for position in (cache.positions() if cache is not None else database.get_all_positions())
    }
    trades = cache.trades(limit) if cache is not None else database.get_all_trades(limit=limit)
    entry_fees, entry_quantities = (
        cache.entry_fee_totals() if cache is not None else _entry_fee_totals(database)
    )

    upnl_map: dict[str, float] = {}
    all_prices: dict[str, float] = {}
    if pnl_map is None:
        settings = database.load_settings()
        snapshot = preferred_snapshot(settings, database=database)
        pnl_map = {}
        snapshots = {}
        if snapshot:
            snapshots[str(snapshot.get("environment", ""))] = snapshot
        # Carrega snapshots em cache para cobrir os dois ambientes.
        try:
            from cryptobot_lab.exchange.auto_sync import load_sync_cache
            for env_name, snap in (load_sync_cache(database).get("binance_futures_snapshots") or {}).items():
                if isinstance(snap, dict):
                    snapshots[str(env_name)] = snap
        except Exception:
            pass
        if snapshots:
            for env_name, snap in snapshots.items():
                holdings = holdings_from_snapshot(snap)
                prices = prices_from_snapshot(snap)
                all_prices.update(prices)
                pnl_map.update(
                    realized_pnl_map(trades, environment=env_name, holdings=holdings)
                )
                upnl_map.update(
                    unrealized_pnl_map(
                        trades,
                        prices=prices,
                        environment=env_name,
                        holdings=holdings,
                    )
                )
        else:
            pnl_map = realized_pnl_map(trades)

    rows: list[dict] = []

    for trade in trades:
        position = positions.get(trade.position_id)
        is_open = bool(position and position.status == "open")
        avg_entry = position.avg_entry_price if position else trade.price
        current_price = position.current_price if is_open and position else trade.price
        pos_side = position.side if position else ("long" if trade.side == "buy" else "short")

        # Ordens importadas da Binance não têm posição local.
        is_exchange_order = bool(trade.exchange_order_id) and position is None

        pnl_known = True
        if is_exchange_order:
            entry_value = trade.price
            current_or_exit = trade.price
            key = trade.exchange_order_id or f"id:{trade.id}"
            if trade.side == "sell":
                # Venda importada: pode ter fechado um long (realizado) ou
                # aberto um short (não realizado) — ou um pouco dos dois.
                realized_part = to_money(pnl_map.get(key, pnl_map.get(f"id:{trade.id}", 0)) or 0)
                unrealized_part = to_money(upnl_map.get(key, upnl_map.get(f"id:{trade.id}", 0)) or 0)
                has_realized = key in pnl_map or f"id:{trade.id}" in pnl_map
                has_unrealized = key in upnl_map or f"id:{trade.id}" in upnl_map
                if has_realized or has_unrealized:
                    pnl = realized_part + unrealized_part
                    if has_unrealized:
                        current_or_exit = float(all_prices.get(str(trade.symbol).upper(), trade.price) or trade.price)
                else:
                    pnl = ZERO
                    pnl_known = False
            else:
                realized_part = to_money(pnl_map.get(key, pnl_map.get(f"id:{trade.id}", 0)) or 0)
                unrealized_part = to_money(upnl_map.get(key, upnl_map.get(f"id:{trade.id}", 0)) or 0)
                has_realized = key in pnl_map or f"id:{trade.id}" in pnl_map
                has_unrealized = key in upnl_map or f"id:{trade.id}" in upnl_map
                if has_realized or has_unrealized:
                    pnl = realized_part + unrealized_part
                    if has_unrealized:
                        current_or_exit = float(all_prices.get(str(trade.symbol).upper(), trade.price) or trade.price)
                else:
                    pnl = ZERO
                    pnl_known = False
        elif trade.is_entry:
            entry_value = trade.price
            current_or_exit = current_price
            if is_open and current_price:
                total_entry_quantity = to_money(
                    entry_quantities.get(trade.position_id, trade.quantity)
                )
                open_fraction = (
                    min(Decimal(1), to_money(position.quantity) / total_entry_quantity)
                    if total_entry_quantity > 0
                    else Decimal(1)
                )
                open_quantity = to_money(trade.quantity) * open_fraction
                entry_cost_share = (
                    entry_fees.get(trade.position_id, ZERO)
                    * (to_money(trade.quantity) / total_entry_quantity)
                    * open_fraction
                    if total_entry_quantity > 0
                    else to_money(trade.total_cost or trade.fee or 0)
                )
                if pos_side == "short":
                    pnl = (to_money(trade.price) - to_money(current_price)) * open_quantity - entry_cost_share
                else:
                    pnl = (to_money(current_price) - to_money(trade.price)) * open_quantity - entry_cost_share
            else:
                pnl = ZERO
        else:
            entry_value = avg_entry
            current_or_exit = trade.price
            pnl = _trade_realized_pnl(
                trade,
                position,
                entry_fees.get(trade.position_id, 0.0),
                entry_quantities.get(trade.position_id, 0.0),
            )

        executed = parse_time(trade.executed_at)
        local = executed.astimezone()
        total_usdt = to_money(trade.price) * to_money(trade.quantity)

        rows.append(
            {
                "time": local.strftime("%H:%M:%S"),
                "date": local.strftime("%d/%m/%Y"),
                "pair": format_pair(trade.symbol),
                "side": trade.side,
                "price": format_price(trade.price),
                "entry": format_price(entry_value),
                "current_or_exit": format_price(current_or_exit),
                "quantity": format_quantity(trade.quantity, trade.symbol),
                "total_usdt": format_price(total_usdt),
                "fee": format_price(trade.fee),
                "pnl": pnl,
                "status": "active" if is_open else "closed",
                "position_side": pos_side,
                "is_imported": is_exchange_order,
                "pnl_known": pnl_known,
                "_timestamp": executed,
            }
        )

    return rows


def realized_pnl_today(
    database: Database, limit: int = 500, cache: "DashboardCache | None" = None
) -> Decimal:
    """P&L realizado hoje (trades de fechamento no dia local, Decimal)."""
    today = datetime.now().astimezone().date()
    positions = {
        position.id: position
        for position in (cache.positions() if cache is not None else database.get_all_positions())
    }
    entry_fees, entry_quantities = (
        cache.entry_fee_totals() if cache is not None else _entry_fee_totals(database)
    )
    total = ZERO
    for trade in (
        cache.trades(limit) if cache is not None else database.get_all_trades(limit=limit)
    ):
        if trade.is_entry or trade.position_id <= 0:
            # Entradas e ordens importadas da Binance (sem posição local).
            continue
        if parse_time(trade.executed_at).astimezone().date() != today:
            continue
        total += _trade_realized_pnl(
            trade,
            positions.get(trade.position_id),
            entry_fees.get(trade.position_id, 0.0),
            entry_quantities.get(trade.position_id, 0.0),
        )
    return quantize_money(total, FOUR_DP)


def realized_pnl_series(
    database: Database, limit: int = 500, cache: "DashboardCache | None" = None
) -> list[dict]:
    """Série temporal do P&L realizado acumulado (trades de fechamento)."""
    positions = {
        position.id: position
        for position in (cache.positions() if cache is not None else database.get_all_positions())
    }
    entry_fees, entry_quantities = (
        cache.entry_fee_totals() if cache is not None else _entry_fee_totals(database)
    )
    trades = sorted(
        cache.trades(limit) if cache is not None else database.get_all_trades(limit=limit),
        key=lambda trade: parse_time(trade.executed_at),
    )

    points: list[dict] = []
    cumulative = ZERO
    for trade in trades:
        if trade.is_entry or trade.position_id <= 0:
            continue
        cumulative += _trade_realized_pnl(
            trade,
            positions.get(trade.position_id),
            entry_fees.get(trade.position_id, 0.0),
            entry_quantities.get(trade.position_id, 0.0),
        )
        points.append(
            {
                "time": parse_time(trade.executed_at),
                "value": quantize_money(cumulative, FOUR_DP),
            }
        )

    if points:
        points.insert(
            0,
            {"time": points[0]["time"] - timedelta(minutes=1), "value": ZERO},
        )

    return points
