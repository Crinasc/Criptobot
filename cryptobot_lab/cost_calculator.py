"""Calculadora de custos de operações simuladas (taxas, spread, slippage)."""

from dataclasses import dataclass
from typing import Callable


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
    """Breakdown completo dos custos de uma operação simulada."""
    gross_value: float
    buy_fee: float
    sell_fee: float
    spread_cost: float
    slippage_cost: float
    total_costs: float
    net_profit: float

    # Detalhes para auditoria
    entry_price: float
    exit_price: float
    quantity: float
    side: str  # "buy" ou "sell"
    is_maker: bool
    commission_used: float
    spread_pct_used: float
    slippage_pct_used: float

    def to_dict(self) -> dict:
        return {
            "gross_value": self.gross_value,
            "buy_fee": self.buy_fee,
            "sell_fee": self.sell_fee,
            "spread_cost": self.spread_cost,
            "slippage_cost": self.slippage_cost,
            "total_costs": self.total_costs,
            "net_profit": self.net_profit,
            "details": {
                "entry_price": self.entry_price,
                "exit_price": self.exit_price,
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

        # Determina comissão efetiva
        is_buyer_entry = side == "buy"
        is_buyer_exit = side == "sell"
        commission_entry = self.commission.effective_commission(is_maker, is_buyer_entry)
        commission_exit = self.commission.effective_commission(is_maker, is_buyer_exit)

        # Valor bruto da operação
        gross_value = quantity * (exit_price - entry_price) if side == "buy" else quantity * (entry_price - exit_price)

        # Taxas de compra e venda
        buy_notional = quantity * entry_price if side == "buy" else quantity * exit_price
        sell_notional = quantity * exit_price if side == "buy" else quantity * entry_price
        buy_fee = buy_notional * commission_entry
        sell_fee = sell_notional * commission_exit

        # Custo de spread (diferença bid/ask no momento da execução)
        # Para buy: paga ask na entrada, recebe bid na saída
        # Para sell: recebe bid na entrada, paga ask na saída
        if side == "buy":
            spread_cost_entry = quantity * (self.book_ticker.ask_price - self.book_ticker.mid_price)
            spread_cost_exit = quantity * (self.book_ticker.mid_price - self.book_ticker.bid_price)
        else:
            spread_cost_entry = quantity * (self.book_ticker.mid_price - self.book_ticker.bid_price)
            spread_cost_exit = quantity * (self.book_ticker.ask_price - self.book_ticker.mid_price)
        spread_cost = spread_cost_entry + spread_cost_exit

        # Slippage estimado via profundidade do livro
        slippage_cost = 0.0
        slippage_pct = 0.0
        if self.depth and slippage_qty > 0:
            if side == "buy":
                # Compra no ask: estima preço médio de execução consumindo asks
                avg_entry = self.depth.estimate_avg_price(self.depth.asks, slippage_qty)
                # Vende no bid: estima preço médio consumindo bids
                avg_exit = self.depth.estimate_avg_price(self.depth.bids, slippage_qty)
            else:
                # Vende no bid (short entry)
                avg_entry = self.depth.estimate_avg_price(self.depth.bids, slippage_qty)
                # Compra no ask (short exit)
                avg_exit = self.depth.estimate_avg_price(self.depth.asks, slippage_qty)

            if avg_entry is not None and avg_exit is not None:
                # Slippage = diferença entre preço de referência e preço estimado de execução
                if side == "buy":
                    slippage_entry = (avg_entry - entry_price) * quantity
                    slippage_exit = (exit_price - avg_exit) * quantity
                else:
                    slippage_entry = (entry_price - avg_entry) * quantity
                    slippage_exit = (avg_exit - exit_price) * quantity
                slippage_cost = slippage_entry + slippage_exit
                slippage_pct = (slippage_cost / (quantity * entry_price)) * 100 if entry_price > 0 else 0.0

        total_costs = buy_fee + sell_fee + spread_cost + slippage_cost
        net_profit = gross_value - total_costs

        spread_pct_used = self.book_ticker.spread_pct
        commission_used = (commission_entry + commission_exit) / 2

        return CostBreakdown(
            gross_value=gross_value,
            buy_fee=buy_fee,
            sell_fee=sell_fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_costs=total_costs,
            net_profit=net_profit,
            entry_price=entry_price,
            exit_price=exit_price,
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
        """Calcula custos de uma única perna (compra OU venda)."""
        is_buyer = is_buy
        commission = self.commission.effective_commission(is_maker, is_buyer)
        notional = quantity * price
        fee = notional * commission

        # Spread cost
        if is_buy:
            spread_cost = quantity * (self.book_ticker.ask_price - self.book_ticker.mid_price)
        else:
            spread_cost = quantity * (self.book_ticker.mid_price - self.book_ticker.bid_price)

        # Slippage
        slippage_cost = 0.0
        if self.depth:
            slippage_qty = target_slippage_qty or quantity
            levels = self.depth.asks if is_buy else self.depth.bids
            avg_price = self.depth.estimate_avg_price(levels, slippage_qty)
            if avg_price is not None:
                slippage_cost = abs(avg_price - price) * quantity

        return {
            "fee": fee,
            "spread_cost": spread_cost,
            "slippage_cost": slippage_cost,
            "total_cost": fee + spread_cost + slippage_cost,
            "commission_used": commission,
            "spread_pct": self.book_ticker.spread_pct,
        }


def default_simulated_calculator() -> CostCalculator:
    """Taxa taker de 0,10% sem spread nem slippage, para o modo simulado."""
    commission = CommissionInfo(
        symbol="BTCUSDT",
        maker_commission=0.001,
        taker_commission=0.001,
        buyer_commission=0.001,
        seller_commission=0.001,
        discount_enabled_account=False,
        discount_enabled_symbol=False,
        discount_asset="",
        discount_rate=0.0,
    )
    book = BookTickerInfo(
        symbol="BTCUSDT",
        bid_price=1.0,
        bid_qty=1.0,
        ask_price=1.0,
        ask_qty=1.0,
        spread=0.0,
        spread_pct=0.0,
        mid_price=1.0,
    )
    return CostCalculator(commission, book, None)