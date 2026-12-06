"""Resultado (P&L) calculado a partir das ordens reais da conta Binance.

As ordens importadas não têm posição local, então o P&L do app é reconstruído
com FIFO por par, nos dois lados: cada compra abre um lote long (ou fecha um
short) e cada venda fecha um lote long (ou abre um lote short). Os preços
atuais (snapshot da conta) alimentam o resultado aberto.
"""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

EPSILON = 1e-12


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _fifo_sort_key(trade: Any) -> tuple[datetime, int, int]:
    """Desempata execuções no mesmo segundo pela ordem persistida/da corretora."""
    executed_at = _parse_time(getattr(trade, "executed_at", ""))
    if executed_at is None:
        executed_at = datetime.min.replace(tzinfo=timezone.utc)

    sequence = int(getattr(trade, "id", 0) or 0)
    if sequence <= 0:
        order_id = str(getattr(trade, "exchange_order_id", "") or "").split(":")[-1]
        if order_id.isdigit():
            sequence = int(order_id)

    # Em registros sem ID ordenável, entrada antes de saída evita descartar
    # uma compra/venda que ocorreu no mesmo segundo.
    tie_break = 0 if getattr(trade, "is_entry", False) else 1
    return executed_at, sequence, tie_break


def trade_environment(trade: Any) -> str:
    """Ambiente de origem de uma ordem real (demo/testnet)."""
    breakdown = trade.cost_breakdown if isinstance(trade.cost_breakdown, dict) else {}
    mode = str(breakdown.get("mode", "")).strip().lower()
    if mode in ("demo", "testnet"):
        return mode
    order_id = str(getattr(trade, "exchange_order_id", "") or "")
    if ":" in order_id:
        return order_id.split(":", 1)[0]
    return ""


def real_trades(trades: list[Any], environment: str | None = None) -> list[Any]:
    """Ordens reais (com orderId da Binance), opcionalmente de um ambiente."""
    selected = [trade for trade in trades if getattr(trade, "exchange_order_id", "")]
    if environment:
        selected = [
            trade for trade in selected if trade_environment(trade) == environment
        ]
    return selected


def _base_asset(symbol: str) -> str:
    symbol = symbol.upper()
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def _lot_side(lot: list[Any]) -> str:
    """Lado de um lote: ``"long"`` (compra) ou ``"short"`` (venda)."""
    return str(lot[4]) if len(lot) > 4 else "long"


def _unexplained_outflow(
    trades: list[Any], holdings: dict[str, float]
) -> dict[str, float]:
    """Quantidade comprada que não foi vendida e também não está na conta.

    Conversão, transferência ou reset da Demo tiram o ativo sem gerar uma
    ordem. Essa quantidade não pode continuar no FIFO, senão uma venda
    posterior realiza prejuízo contra uma compra que já saiu da carteira.

    No Futures a posição não aparece no saldo: o snapshot só traz USDT
    (a margem), então um ativo que não está em ``holdings`` não diz nada
    sobre a posição — só vale reconciliar o ativo que aparece no saldo.
    Conta sem saldo nenhum (``holdings`` vazio) continua significando que
    nada está em carteira, como antes.
    """
    bought: dict[str, float] = defaultdict(float)
    sold: dict[str, float] = defaultdict(float)
    for trade in trades:
        quantity = float(trade.quantity)
        if quantity <= 0:
            continue
        symbol = str(trade.symbol).upper()
        if trade.side == "buy":
            bought[symbol] += quantity
        else:
            sold[symbol] += quantity

    outflow: dict[str, float] = {}
    for symbol in set(bought) | set(sold):
        base = _base_asset(symbol)
        if holdings and base not in holdings:
            # Sem saldo desse ativo no snapshot, não dá para afirmar que a
            # compra saiu da carteira (no Futures ela vive na posição).
            continue
        held = max(0.0, float(holdings.get(base, 0.0) or 0.0))
        extra = bought[symbol] - sold[symbol] - held
        if extra > EPSILON:
            outflow[symbol] = extra
    return outflow


def _discard_oldest_long(queue: deque[list[float]], quantity: float) -> float:
    """Remove quantidade dos lotes long mais antigos. Devolve o que não coube.

    Lotes short não são tocados: uma saída sem explicação tira moeda da
    carteira, não uma posição vendida.
    """
    remaining = quantity
    index = 0
    while remaining > EPSILON and index < len(queue):
        lot = queue[index]
        if _lot_side(lot) != "long":
            index += 1
            continue
        lot_qty = lot[0]
        take = min(lot_qty, remaining)
        remaining -= take
        if lot_qty - take <= EPSILON:
            del queue[index]
        else:
            queue[index][0] = lot_qty - take
            index += 1
    return remaining


def _consume(
    queue: deque[list[float]], side: str, quantity: float
) -> tuple[list[tuple[list[Any], float]], float]:
    """Consome quantidade dos lotes mais antigos de um lado (FIFO).

    Devolve os pares (lote, quantidade consumida) e o total consumido.
    Lotes do outro lado ficam intactos e na ordem.
    """
    matched: list[tuple[list[Any], float]] = []
    consumed = 0.0
    remaining = quantity
    index = 0
    while remaining > EPSILON and index < len(queue):
        lot = queue[index]
        if _lot_side(lot) != side:
            index += 1
            continue
        lot_qty = lot[0]
        take = min(lot_qty, remaining)
        matched.append((lot, take))
        consumed += take
        remaining -= take
        if lot_qty - take <= EPSILON:
            del queue[index]
        else:
            queue[index][0] = lot_qty - take
            index += 1
    return matched, consumed


def _fifo(
    trades: list[Any],
    environment: str | None = None,
    holdings: dict[str, float] | None = None,
) -> tuple[
    list[tuple[datetime | None, float, int, str]],
    dict[str, deque[list[float]]],
    dict[str, float],
]:
    """Processa as ordens em FIFO, nos dois lados.

    Cada lote guarda ``[quantidade, preço unitário, id, exchange_order_id,
    lado]``. No lote long o preço unitário é o custo com a taxa de compra;
    no lote short é o valor líquido recebido por unidade na venda (preço
    menos a taxa). Uma compra fecha shorts antes de abrir long; uma venda
    fecha longs antes de abrir short. A taxa da ordem é repartida entre a
    parte que fecha e a parte que abre, na proporção das quantidades.

    Retorna fechamentos realizados, lotes abertos e P&L realizado atribuído
    a cada abertura (por exchange_order_id ou id:<db_id>).
    """
    lots: dict[str, deque[list[float]]] = defaultdict(deque)
    # (executed_at, pnl, trade_id, exchange_order_id)
    sales: list[tuple[datetime | None, float, int, str]] = []
    opening_realized: dict[str, float] = {}

    ordered = sorted(real_trades(trades, environment), key=_fifo_sort_key)
    pending_out = _unexplained_outflow(ordered, holdings) if holdings is not None else {}

    def _credit_opening(lot: list[Any], pnl_value: float) -> None:
        trade_id = int(lot[2]) if len(lot) > 2 else 0
        exchange_order_id = str(lot[3]) if len(lot) > 3 else ""
        if exchange_order_id:
            opening_realized[exchange_order_id] = opening_realized.get(exchange_order_id, 0.0) + pnl_value
        if trade_id:
            key = f"id:{trade_id}"
            opening_realized[key] = opening_realized.get(key, 0.0) + pnl_value

    def _trade_ref(trade: Any) -> tuple[int, str]:
        return (
            int(getattr(trade, "id", 0) or 0),
            str(getattr(trade, "exchange_order_id", "") or ""),
        )

    for trade in ordered:
        quantity = float(trade.quantity)
        if quantity <= 0:
            continue
        symbol = str(trade.symbol).upper()
        fee = float(trade.fee)
        price = float(trade.price)
        queue = lots[symbol]
        trade_id, exchange_order_id = _trade_ref(trade)

        # Saída sem explicação só atinge lotes long (moeda que saiu da
        # carteira); lotes short ficam intactos.
        pending_out[symbol] = _discard_oldest_long(
            queue, pending_out.get(symbol, 0.0)
        )

        if trade.side == "buy":
            # Compra: primeiro fecha short; o que sobrar abre long.
            matched, closed_qty = _consume(queue, "short", quantity)
            if closed_qty > EPSILON:
                close_fee = fee * (closed_qty / quantity)
                pnl = (
                    sum(take * (lot[1] - price) for lot, take in matched)
                    - close_fee
                )
                for lot, take in matched:
                    lot_pnl = take * (lot[1] - price) - close_fee * (take / closed_qty)
                    _credit_opening(lot, lot_pnl)
                sales.append((_parse_time(trade.executed_at), pnl, trade_id, exchange_order_id))
            remaining = quantity - closed_qty
            if remaining > EPSILON:
                open_fee = fee * (remaining / quantity)
                unit_cost = (price * remaining + open_fee) / remaining
                queue.append([remaining, unit_cost, trade_id, exchange_order_id, "long"])
            continue

        # Venda: primeiro fecha long; o que sobrar abre short.
        matched, closed_qty = _consume(queue, "long", quantity)
        if closed_qty > EPSILON:
            close_fee = fee * (closed_qty / quantity)
            pnl = (
                price * closed_qty
                - close_fee
                - sum(take * lot[1] for lot, take in matched)
            )
            for lot, take in matched:
                lot_pnl = take * price - close_fee * (take / closed_qty) - take * lot[1]
                _credit_opening(lot, lot_pnl)
            sales.append((_parse_time(trade.executed_at), pnl, trade_id, exchange_order_id))
        remaining = quantity - closed_qty
        if remaining > EPSILON:
            open_fee = fee * (remaining / quantity)
            unit_proceeds = (price * remaining - open_fee) / remaining
            queue.append([remaining, unit_proceeds, trade_id, exchange_order_id, "short"])

    return sales, lots, opening_realized


def _reconcile_holdings(
    lots: dict[str, deque[list[float]]],
    holdings: dict[str, float],
) -> dict[str, deque[list[float]]]:
    """Ajusta os lotes long abertos ao saldo real da conta.

    Ordens antigas podem não refletir o saldo atual (transferências, conversões
    ou reset da conta Demo). Sem esse ajuste o FIFO inventa uma posição maior
    que a real e o resultado aberto fica errado. Consome os lotes long mais
    antigos até sobrar exatamente a quantidade em carteira.

    Só vale para o ativo que aparece no saldo: no Futures o snapshot só traz
    USDT, então um long de BTC não é cortado por não aparecer no saldo (a
    posição Futures não é saldo Spot). Conta sem saldo nenhum (``holdings``
    vazio) zera os lotes long. Lotes short nunca são cortados aqui: short
    não é moeda em carteira.
    """
    for symbol in list(lots):
        queue = lots[symbol]
        base = _base_asset(symbol)
        if holdings and base not in holdings:
            continue
        actual = max(0.0, float(holdings.get(base, 0.0) or 0.0))
        long_total = sum(lot[0] for lot in queue if _lot_side(lot) == "long")
        excess = long_total - actual
        if excess > EPSILON:
            _discard_oldest_long(queue, excess)
        if not queue or sum(lot[0] for lot in queue) <= EPSILON:
            lots.pop(symbol, None)
    return lots


def summarize(
    trades: list[Any],
    prices: dict[str, float] | None = None,
    environment: str | None = None,
    today: datetime | None = None,
    holdings: dict[str, float] | None = None,
) -> dict[str, float]:
    """Resume resultado realizado/aberto das ordens reais.

    ``prices`` é indexado por símbolo (ex.: ``BTCUSDT``). ``holdings`` é o
    saldo real por ativo (ex.: ``{"BTC": 0.00018584}``) e serve para reconciliar
    os lotes abertos — mas só para o ativo que aparece no saldo: no Futures o
    snapshot só traz USDT, então um long de BTC não é cortado por não aparecer
    no saldo. ``today`` permite fixar a data de referência nos testes.
    """
    prices = prices or {}
    reference = today or datetime.now(timezone.utc)
    today_date = reference.astimezone().date()

    sales, lots, _ = _fifo(trades, environment, holdings=holdings)
    realized_total = sum(pnl for _, pnl, _, _ in sales)
    realized_today = sum(
        pnl
        for executed_at, pnl, _, _ in sales
        if executed_at and executed_at.astimezone().date() == today_date
    )
    if holdings is not None:
        lots = _reconcile_holdings(lots, holdings)

    unrealized_total = 0.0
    for symbol, queue in lots.items():
        current_price = prices.get(symbol)
        if current_price is None:
            continue
        for lot in queue:
            lot_qty, unit_cost = lot[0], lot[1]
            if lot_qty <= EPSILON:
                continue
            if _lot_side(lot) == "short":
                # Short ganha quando o preço cai abaixo do valor recebido.
                unrealized_total += lot_qty * (unit_cost - current_price)
            else:
                unrealized_total += lot_qty * (current_price - unit_cost)

    return {
        "realized_total": round(realized_total, 4),
        "realized_today": round(realized_today, 4),
        "unrealized_total": round(unrealized_total, 4),
        "total": round(realized_total + unrealized_total, 4),
    }


def realized_series(
    trades: list[Any],
    environment: str | None = None,
    holdings: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Série do resultado realizado acumulado (FIFO) das ordens reais."""
    sales, _, _ = _fifo(trades, environment, holdings=holdings)
    points: list[dict[str, Any]] = []
    cumulative = 0.0
    for executed_at, pnl, _, _ in sales:
        if executed_at is None:
            continue
        cumulative += pnl
        points.append({"time": executed_at, "value": round(cumulative, 4)})

    if points:
        points.insert(
            0,
            {"time": points[0]["time"] - timedelta(minutes=1), "value": 0.0},
        )
    return points


def realized_pnl_map(
    trades: list[Any],
    environment: str | None = None,
    holdings: dict[str, float] | None = None,
) -> dict[str, float]:
    """Mapa trade -> P&L final (realizado para fechamentos, e realizado atribuído a aberturas).

    A chave é ``exchange_order_id`` quando existir, senão ``id:<db_id>``.
    Para aberturas (compra long ou venda short), é a soma do P&L realizado
    dos fechamentos que consumiram os lotes desta abertura (pode ser
    negativo/positivo).
    """
    sales, _, opening_realized = _fifo(trades, environment, holdings=holdings)
    mapping: dict[str, float] = {}
    for _, pnl, trade_id, exchange_order_id in sales:
        if exchange_order_id:
            mapping[exchange_order_id] = pnl
        if trade_id:
            mapping[f"id:{trade_id}"] = pnl
    # Adiciona o P&L atribuído a aberturas (realizado). Para aberturas com saldo,
    # isso é só a parte fechada; o não realizado será adicionado separadamente.
    for key, pnl in opening_realized.items():
        mapping[key] = mapping.get(key, 0.0) + pnl
    return mapping


def unrealized_pnl_map(
    trades: list[Any],
    prices: dict[str, float] | None = None,
    environment: str | None = None,
    holdings: dict[str, float] | None = None,
) -> dict[str, float]:
    """Mapa de abertura -> P&L não realizado, por lote ainda em carteira.

    A chave é a ordem que abriu o lote (compra long ou venda short).
    """
    prices = prices or {}
    _, lots, _ = _fifo(trades, environment, holdings=holdings)
    mapping: dict[str, float] = {}
    for symbol, queue in lots.items():
        current_price = prices.get(symbol)
        if current_price is None:
            continue
        for lot in queue:
            lot_qty, unit_cost = lot[0], lot[1]
            if lot_qty <= EPSILON:
                continue
            trade_id = lot[2] if len(lot) > 2 else 0
            exchange_order_id = lot[3] if len(lot) > 3 else ""
            if _lot_side(lot) == "short":
                pnl = lot_qty * (unit_cost - current_price)
            else:
                pnl = lot_qty * (current_price - unit_cost)
            if exchange_order_id:
                mapping[exchange_order_id] = mapping.get(exchange_order_id, 0.0) + pnl
            if trade_id:
                key = f"id:{trade_id}"
                mapping[key] = mapping.get(key, 0.0) + pnl
    return mapping


def prices_from_snapshot(snapshot: dict[str, Any] | None) -> dict[str, float]:
    """Converte o snapshot da conta em preços por símbolo (BTC -> BTCUSDT)."""
    if not snapshot:
        return {}
    prices: dict[str, float] = {}
    for asset, balance in snapshot.get("balances", {}).items():
        price = float(balance.get("price_usdt", 0.0) or 0.0)
        if price > 0:
            prices[f"{str(asset).upper()}USDT"] = price
    return prices


def holdings_from_snapshot(snapshot: dict[str, Any] | None) -> dict[str, float]:
    """Quantidade real por ativo no snapshot (BTC -> 0.00018)."""
    if not snapshot:
        return {}
    return {
        str(asset).upper(): float(balance.get("total", 0.0) or 0.0)
        for asset, balance in snapshot.get("balances", {}).items()
    }
