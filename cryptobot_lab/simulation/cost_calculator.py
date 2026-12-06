"""Calculadora de custos de operações simuladas (taxas, spread, slippage).

Dinheiro em Decimal (Lote 9 — Decisão 4): taxas, spread, slippage,
valor bruto e lucro líquido são Decimal. As ENTRADAS podem chegar como
float (o cliente da Binance devolve números, os testes passam floats)
e viram Decimal na entrada, com ``to_money`` — nunca há float no meio
da conta. Quantidades continuam float (não são dinheiro). Comissões e
percentuais (``commission_used``, ``spread_pct_used``,
``slippage_pct_used``) são proporções, não dinheiro — continuam float.
``to_dict`` (JSON de auditoria do trade) converte os Decimals em
float, porque JSON não aceita Decimal; o objeto vivo guarda Decimal.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from cryptobot_lab.money import ZERO, to_money


@dataclass(frozen=True)
class CommissionInfo:
    """Informações de comissão da Binance para um símbolo."""
    symbol: str
    maker_commission: float
    taker_commission: float
    buyer_commission: float
    seller_commission: float
    discount_enabled_account: bool
    discount_enabled_symbol: bool
    discount_asset: str
    discount_rate: float

    def effective_commission(self, is_maker: bool, is_buyer: bool) -> float:
        """Retorna comissão efetiva considerando desconto BNB se aplicável."""
        base = self.maker_commission if is_maker else self.taker_commission
        if self.discount_enabled_account and self.discount_enabled_symbol:
            return base * (1.0 - self.discount_rate)
        return base


@dataclass(frozen=True)
class BookTickerInfo:
    """Informações do book ticker (bid/ask/spread)."""
    symbol: str
    bid_price: float
    bid_qty: float
    ask_price: float
    ask_qty: float
    spread: float
    spread_pct: float
    mid_price: float


@dataclass(frozen=True)
class DepthInfo:
    """Informações de profundidade do livro para estimar slippage."""
    symbol: str
    bids: list[tuple[float, float]]
    asks: list[tuple[float, float]]
    estimate_avg_price: Callable[[list[tuple[float, float]], float], float | None]


@dataclass(frozen=True)
class CostBreakdown:
    """Breakdown completo dos custos de uma operação simulada.

    Dinheiro em Decimal; quantidade (float) e percentuais (float) não
    são dinheiro.
    """
    gross_value: Decimal
    buy_fee: Decimal
    sell_fee: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    total_costs: Decimal
    net_profit: Decimal

    # Detalhes para auditoria
    entry_price: Decimal
    exit_price: Decimal
    quantity: float
    side: str  # "buy" ou "sell"
    is_maker: bool
    commission_used: float
    spread_pct_used: float
    slippage_pct_used: float

    def to_dict(self) -> dict:
        # JSON não aceita Decimal: o breakdown gravado no trade usa
        # float (detalhe de auditoria); o objeto vivo guarda Decimal.
        return {
            "gross_value": float(self.gross_value),
            "buy_fee": float(self.buy_fee),
            "sell_fee": float(self.sell_fee),
            "spread_cost": float(self.spread_cost),
            "slippage_cost": float(self.slippage_cost),
            "total_costs": float(self.total_costs),
            "net_profit": float(self.net_profit),
            "details": {
                "entry_price": float(self.entry_price),
                "exit_price": float(self.exit_price),
                "quantity": self.quantity,
                "side": self.side,
                "is_maker": self.is_maker,
                "commission_used": self.commission_used,
                "spread_pct_used": self.spread_pct_used,
                "slippage_pct_used": self.slippage_pct_used,
            },
        }


class CostCalculator:
    """Calcula todos os custos de uma operação simulada usando dados reais da Binance."""

    def __init__(
        self,
        commission: CommissionInfo,
        book_ticker: BookTickerInfo,
        depth: DepthInfo | None = None,
    ):
        self.commission = commission
        self.book_ticker = book_ticker
        self.depth = depth

    def calculate_round_trip(
        self,
        entry_price: float,
        exit_price: float,
        quantity: float,
        side: str = "buy",  # "buy" = compra primeiro, depois vende; "sell" = vende primeiro (short)
        is_maker: bool = False,
        target_slippage_qty: float | None = None,
    ) -> CostBreakdown:
        """
        Calcula custos completos de ida e volta (compra + venda ou venda + compra).

        Args:
            entry_price: Preço de entrada (referência)
            exit_price: Preço de saída (referência)
            quantity: Quantidade do ativo base (ex: BTC)
            side: "buy" para long, "sell" para short
            is_maker: Se a ordem é maker (limite) ou taker (mercado)
            target_slippage_qty: Quantidade para estimar slippage no book (default = quantity)
        """
        if side not in ("buy", "sell"):
            raise ValueError("side deve ser 'buy' ou 'sell'")

        slippage_qty = target_slippage_qty or quantity

        # Fronteira: tudo que é dinheiro vira Decimal na entrada.
        entry = to_money(entry_price)
        exit_ = to_money(exit_price)
        qty = to_money(quantity)
        bid = to_money(self.book_ticker.bid_price)
        ask = to_money(self.book_ticker.ask_price)
        mid = to_money(self.book_ticker.mid_price)

        # Determina comissão efetiva
        is_buyer_entry = side == "buy"
        is_buyer_exit = side == "sell"
        commission_entry = to_money(
            self.commission.effective_commission(is_maker, is_buyer_entry)
        )
        commission_exit = to_money(
            self.commission.effective_commission(is_maker, is_buyer_exit)
        )

        # Valor bruto da operação
        gross_value = qty * (exit_ - entry) if side == "buy" else qty * (entry - exit_)

        # Taxas de compra e venda
        buy_notional = qty * entry if side == "buy" else qty * exit_
        sell_notional = qty * exit_ if side == "buy" else qty * entry
        buy_fee = buy_notional * commission_entry
        sell_fee = sell_notional * commission_exit

        # Custo de spread (diferença bid/ask no momento da execução)
        # Para buy: paga ask na entrada, recebe bid na saída
        # Para sell: recebe bid na entrada, paga ask na saída
        if side == "buy":
            spread_cost_entry = qty * (ask - mid)
            spread_cost_exit = qty * (mid - bid)
        else:
            spread_cost_entry = qty * (mid - bid)
            spread_cost_exit = qty * (ask - mid)
        spread_cost = spread_cost_entry + spread_cost_exit

        # Slippage é apenas o custo além do melhor nível do livro. O spread
        # já é contabilizado separadamente acima.
        slippage_cost = ZERO
        slippage_pct = 0.0
        if self.depth and slippage_qty > 0:
            if side == "buy":
                avg_entry = self.depth.estimate_avg_price(self.depth.asks, slippage_qty)
                avg_exit = self.depth.estimate_avg_price(self.depth.bids, slippage_qty)
                slippage_entry = (
                    max(ZERO, to_money(avg_entry) - ask) * qty
                    if avg_entry is not None
                    else ZERO
                )
                slippage_exit = (
                    max(ZERO, bid - to_money(avg_exit)) * qty
                    if avg_exit is not None
                    else ZERO
                )
            else:
                avg_entry = self.depth.estimate_avg_price(self.depth.bids, slippage_qty)
                avg_exit = self.depth.estimate_avg_price(self.depth.asks, slippage_qty)
                slippage_entry = (
                    max(ZERO, bid - to_money(avg_entry)) * qty
                    if avg_entry is not None
                    else ZERO
                )
                slippage_exit = (
                    max(ZERO, to_money(avg_exit) - ask) * qty
                    if avg_exit is not None
                    else ZERO
                )
            slippage_cost = slippage_entry + slippage_exit
            slippage_pct = (
                float((slippage_cost / (qty * entry)) * 100)
                if qty > 0 and entry > 0
                else 0.0
            )

        total_costs = buy_fee + sell_fee + spread_cost + slippage_cost
        net_profit = gross_value - total_costs

        spread_pct_used = self.book_ticker.spread_pct
        commission_used = float((commission_entry + commission_exit) / 2)

        return CostBreakdown(
            gross_value=gross_value,
            buy_fee=buy_fee,
            sell_fee=sell_fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_costs=total_costs,
            net_profit=net_profit,
            entry_price=entry,
            exit_price=exit_,
            quantity=quantity,
            side=side,
            is_maker=is_maker,
            commission_used=commission_used,
            spread_pct_used=spread_pct_used,
            slippage_pct_used=slippage_pct,
        )

    def calculate_single_leg(
        self,
        price: float,
        quantity: float,
        is_buy: bool,
        is_maker: bool = False,
        target_slippage_qty: float | None = None,
    ) -> dict:
        """Calcula custos de uma única perna (compra OU venda).

        Devolve dinheiro em Decimal (``fee``, ``spread_cost``,
        ``slippage_cost``, ``total_cost``); comissão e percentual de
        spread continuam float (são proporções, não dinheiro).
        """
        is_buyer = is_buy
        commission = to_money(
            self.commission.effective_commission(is_maker, is_buyer)
        )
        price_dec = to_money(price)
        qty = to_money(quantity)
        notional = qty * price_dec
        fee = notional * commission

        # Spread cost
        bid = to_money(self.book_ticker.bid_price)
        ask = to_money(self.book_ticker.ask_price)
        mid = to_money(self.book_ticker.mid_price)
        if is_buy:
            spread_cost = qty * (ask - mid)
        else:
            spread_cost = qty * (mid - bid)

        # Slippage
        slippage_cost = ZERO
        if self.depth:
            slippage_qty = target_slippage_qty or quantity
            levels = self.depth.asks if is_buy else self.depth.bids
            avg_price = self.depth.estimate_avg_price(levels, slippage_qty)
            if avg_price is not None:
                touch = ask if is_buy else bid
                avg_dec = to_money(avg_price)
                slippage_cost = (
                    max(ZERO, avg_dec - touch) * qty
                    if is_buy
                    else max(ZERO, touch - avg_dec) * qty
                )

        return {
            "fee": fee,
            "spread_cost": spread_cost,
            "slippage_cost": slippage_cost,
            "total_cost": fee + spread_cost + slippage_cost,
            "commission_used": float(commission),
            "spread_pct": self.book_ticker.spread_pct,
        }
