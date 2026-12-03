"""Conversão de trades reais do banco para as tabelas/gráficos da interface."""

from datetime import datetime, timedelta, timezone

from cryptobot_lab.database import Database


def format_pair(symbol: str) -> str:
    if symbol.upper().endswith("USDT"):
        return f"{symbol[:-4].upper()}/USDT"
    return symbol.upper()


def format_price(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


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


def _trade_realized_pnl(trade, position) -> float:
    """P&L realizado de um trade de fechamento (long ou short)."""
    if trade.is_entry:
        return 0.0
    avg_entry = position.avg_entry_price if position else trade.price
    pos_side = position.side if position else ("long" if trade.side == "sell" else "short")
    if pos_side == "short":
        return (avg_entry - trade.price) * trade.quantity - trade.fee
    return (trade.price - avg_entry) * trade.quantity - trade.fee


def load_transaction_rows(database: Database, limit: int = 500) -> list[dict]:
    """Converte os trades reais do banco em linhas da tabela de transações."""
    positions = {position.id: position for position in database.get_all_positions()}
    rows: list[dict] = []

    for trade in database.get_all_trades(limit=limit):
        position = positions.get(trade.position_id)
        is_open = bool(position and position.status == "open")
        avg_entry = position.avg_entry_price if position else trade.price
        current_price = position.current_price if is_open and position else trade.price
        pos_side = position.side if position else ("long" if trade.side == "buy" else "short")

        if trade.is_entry:
            entry_value = trade.price
            current_or_exit = current_price
            pnl = 0.0
        else:
            entry_value = avg_entry
            current_or_exit = trade.price
            pnl = _trade_realized_pnl(trade, position)

        executed = parse_time(trade.executed_at)
        local = executed.astimezone()

        rows.append(
            {
                "time": local.strftime("%H:%M:%S"),
                "date": local.strftime("%d/%m/%Y"),
                "pair": format_pair(trade.symbol),
                "side": trade.side,
                "entry": format_price(entry_value),
                "current_or_exit": format_price(current_or_exit),
                "quantity": format_quantity(trade.quantity, trade.symbol),
                "pnl": pnl,
                "status": "active" if is_open else "closed",
                "position_side": pos_side,
                "_timestamp": executed,
            }
        )

    return rows


def realized_pnl_today(database: Database, limit: int = 500) -> float:
    """P&L realizado hoje (trades de fechamento no dia local)."""
    today = datetime.now().astimezone().date()
    positions = {position.id: position for position in database.get_all_positions()}
    total = 0.0
    for trade in database.get_all_trades(limit=limit):
        if trade.is_entry:
            continue
        if parse_time(trade.executed_at).astimezone().date() != today:
            continue
        total += _trade_realized_pnl(trade, positions.get(trade.position_id))
    return round(total, 4)


def realized_pnl_series(database: Database, limit: int = 500) -> list[dict]:
    """Série temporal do P&L realizado acumulado (trades de fechamento)."""
    positions = {position.id: position for position in database.get_all_positions()}
    trades = sorted(
        database.get_all_trades(limit=limit),
        key=lambda trade: parse_time(trade.executed_at),
    )

    points: list[dict] = []
    cumulative = 0.0
    for trade in trades:
        if trade.is_entry:
            continue
        cumulative += _trade_realized_pnl(trade, positions.get(trade.position_id))
        points.append(
            {
                "time": parse_time(trade.executed_at),
                "value": round(cumulative, 4),
            }
        )

    if points:
        points.insert(
            0,
            {"time": points[0]["time"] - timedelta(minutes=1), "value": 0.0},
        )

    return points
