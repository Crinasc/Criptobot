"""Carteira simulada e motor de execução de operações."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Callable

from cryptobot_lab.cost_calculator import CostCalculator, CostBreakdown
from cryptobot_lab.database import Database, Position, Trade, SimulatedWallet as DBWallet


@dataclass(frozen=True)
class ExecutionResult:
    """Resultado de uma execução simulada."""
    success: bool
    message: str
    position: Position | None = None
    trade: Trade | None = None
    wallet: DBWallet | None = None
    cost_breakdown: CostBreakdown | None = None


class SimulatedWalletManager:
    """Gerencia a carteira simulada (saldo, posições, P&L)."""

    def __init__(self, database: Database):
        self.db = database

    def get_wallet(self) -> DBWallet:
        return self.db.load_wallet()

    def set_initial_capital(self, capital: float) -> DBWallet:
        """Define capital inicial e reseta carteira."""
        if capital <= 0:
            raise ValueError("Capital inicial deve ser positivo.")
        return self.db.reset_wallet(capital)

    def update_equity(self, current_btc_price: float) -> DBWallet:
        """Atualiza patrimônio total baseado no preço atual do BTC."""
        wallet = self.db.load_wallet()
        position = self.db.get_open_position("ema_trend")
        
        unrealized = 0.0
        if position and position.quantity > 0:
            if position.side == "long":
                unrealized = (current_btc_price - position.avg_entry_price) * position.quantity
            else:
                unrealized = (position.avg_entry_price - current_btc_price) * position.quantity
            unrealized -= position.fees_paid  # já descontado no realized
        
        total_equity = wallet.available_balance + wallet.invested_capital + unrealized
        
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=wallet.available_balance,
            invested_capital=wallet.invested_capital,
            total_equity=total_equity,
            realized_pnl=wallet.realized_pnl,
            unrealized_pnl=unrealized,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.db.save_wallet(updated)
        return updated

    def can_open_position(self, required_margin: float) -> tuple[bool, str]:
        """Verifica se há saldo suficiente para abrir posição."""
        wallet = self.db.load_wallet()
        if wallet.available_balance < required_margin:
            return False, f"Saldo insuficiente: {wallet.available_balance:.2f} USDT disponível, {required_margin:.2f} USDT necessário."
        return True, ""

    def reserve_margin(self, margin: float) -> DBWallet:
        """Reserva margem para nova posição (move de disponível para investido)."""
        wallet = self.db.load_wallet()
        if wallet.available_balance < margin:
            raise ValueError("Saldo insuficiente para reservar margem.")
        
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=wallet.available_balance - margin,
            invested_capital=wallet.invested_capital + margin,
            total_equity=wallet.total_equity,
            realized_pnl=wallet.realized_pnl,
            unrealized_pnl=wallet.unrealized_pnl,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.db.save_wallet(updated)
        return updated

    def release_margin(self, margin: float, realized_pnl: float = 0.0) -> DBWallet:
        """Libera margem ao fechar posição (move de investido para disponível + P&L)."""
        wallet = self.db.load_wallet()
        
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=wallet.available_balance + margin + realized_pnl,
            invested_capital=max(0.0, wallet.invested_capital - margin),
            total_equity=wallet.total_equity,
            realized_pnl=wallet.realized_pnl + realized_pnl,
            unrealized_pnl=wallet.unrealized_pnl,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.db.save_wallet(updated)
        return updated

    def update_unrealized_pnl(self, unrealized: float) -> DBWallet:
        """Atualiza P&L não realizado."""
        wallet = self.db.load_wallet()
        total_equity = wallet.available_balance + wallet.invested_capital + unrealized
        
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=wallet.available_balance,
            invested_capital=wallet.invested_capital,
            total_equity=total_equity,
            realized_pnl=wallet.realized_pnl,
            unrealized_pnl=unrealized,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.db.save_wallet(updated)
        return updated


class ExecutionEngine:
    """Motor de execução simulada de compras e vendas."""

    def __init__(
        self,
        database: Database,
        cost_calculator_factory: Callable[[], CostCalculator] | None = None,
    ):
        self.db = database
        self.wallet_manager = SimulatedWalletManager(database)
        self.cost_calculator_factory = cost_calculator_factory

    def _get_cost_calculator(self) -> CostCalculator | None:
        if self.cost_calculator_factory:
            return self.cost_calculator_factory()
        return None

    def _round_qty(self, qty: float, step_size: float = 0.00001) -> float:
        """Arredonda quantidade para step size da Binance (padrão 0.00001 para BTC)."""
        if step_size <= 0:
            return qty
        d = Decimal(str(qty))
        step = Decimal(str(step_size))
        return float((d // step) * step)

    def execute_buy(
        self,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None = None,
        usdt_amount: float | None = None,
        is_maker: bool = False,
        stop_price: float = 0.0,
    ) -> ExecutionResult:
        """
        Executa compra simulada (entrada long ou saída short).
        
        Args:
            strategy_id: ID da estratégia
            symbol: Par (ex: BTCUSDT)
            price: Preço de referência
            quantity: Quantidade do ativo base (se não informado, usa usdt_amount)
            usdt_amount: Valor em USDT para comprar (se quantity não informado)
            is_maker: Se ordem é maker (limite)
            stop_price: Stop loss inicial
        """
        wallet = self.db.load_wallet()
        
        # Calcula quantidade se não informada
        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")
        
        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")
        
        notional = quantity * price
        
        # Verifica saldo
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)
        
        # Calcula custos
        cost_breakdown = None
        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price,
                quantity=quantity,
                is_buy=True,
                is_maker=is_maker,
            )
            fee = leg["fee"]
            spread_cost = leg["spread_cost"]
            slippage_cost = leg["slippage_cost"]
            total_cost = leg["total_cost"]
            cost_breakdown = CostBreakdown(
                gross_value=0.0,
                buy_fee=fee,
                sell_fee=0.0,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=price,
                exit_price=0.0,
                quantity=quantity,
                side="buy",
                is_maker=is_maker,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )
        
        required_margin = notional + total_cost
        
        # Reserva margem
        self.wallet_manager.reserve_margin(required_margin)
        
        # Cria posição
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side="long",
            quantity=quantity,
            entry_price=price,
            avg_entry_price=price,
            current_price=price,
            stop_price=stop_price,
            take_profit_price=0.0,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=0.0,
            fees_paid=total_cost,
        )
        position_id = self.db.create_position(position)
        position = Position(**{**position.__dict__, "id": position_id})
        
        # Registra trade
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy",
            quantity=quantity,
            price=price,
            fee=fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=total_cost,
            is_entry=True,
            executed_at=now,
            strategy_id=strategy_id,
            cost_breakdown=cost_breakdown.to_dict() if cost_breakdown else "",
        )
        self.db.create_trade(trade)
        
        return ExecutionResult(
            success=True,
            message=f"Compra simulada: {quantity} {symbol} @ {price}",
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

    def execute_sell(
        self,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None = None,
        close_position: bool = False,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """
        Executa venda simulada (saída long ou entrada short).
        
        Args:
            strategy_id: ID da estratégia
            symbol: Par
            price: Preço de referência
            quantity: Quantidade (se None, fecha posição toda)
            close_position: Se True, fecha posição completamente
            is_maker: Se ordem é maker
        """
        wallet = self.db.load_wallet()
        position = self.db.get_open_position(strategy_id)
        
        if not position:
            return ExecutionResult(False, "Nenhuma posição aberta para esta estratégia.")
        
        if position.side == "long":
            # Saída de long
            if quantity is None or close_position:
                quantity = position.quantity
            quantity = min(self._round_qty(quantity), position.quantity)
            
            if quantity <= 0:
                return ExecutionResult(False, "Quantidade inválida.")
            
            # Calcula custos
            cost_breakdown = None
            calculator = self._get_cost_calculator()
            total_cost = 0.0
            fee = 0.0
            spread_cost = 0.0
            slippage_cost = 0.0
            
            if calculator:
                leg = calculator.calculate_single_leg(
                    price=price,
                    quantity=quantity,
                    is_buy=False,
                    is_maker=is_maker,
                )
                fee = leg["fee"]
                spread_cost = leg["spread_cost"]
                slippage_cost = leg["slippage_cost"]
                total_cost = leg["total_cost"]
                cost_breakdown = CostBreakdown(
                    gross_value=0.0,
                    buy_fee=0.0,
                    sell_fee=fee,
                    spread_cost=spread_cost,
                    slippage_cost=slippage_cost,
                    total_costs=total_cost,
                    net_profit=-total_cost,
                    entry_price=0.0,
                    exit_price=price,
                    quantity=quantity,
                    side="sell",
                    is_maker=is_maker,
                    commission_used=leg["commission_used"],
                    spread_pct_used=leg["spread_pct"],
                    slippage_pct_used=0.0,
                )
            
            # P&L realizado desta venda parcial
            gross_pnl = (price - position.avg_entry_price) * quantity
            net_pnl = gross_pnl - total_cost
            
            # Atualiza posição
            remaining_qty = position.quantity - quantity
            new_fees = position.fees_paid + total_cost
            new_realized = position.realized_pnl + net_pnl
            
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            
            if remaining_qty <= 0.000001:  # Fechou totalmente
                updated_position = Position(
                    id=position.id,
                    symbol=position.symbol,
                    side=position.side,
                    quantity=0.0,
                    entry_price=position.entry_price,
                    avg_entry_price=position.avg_entry_price,
                    current_price=price,
                    stop_price=position.stop_price,
                    take_profit_price=position.take_profit_price,
                    strategy_id=position.strategy_id,
                    status="closed",
                    opened_at=position.opened_at,
                    closed_at=now,
                    realized_pnl=new_realized,
                    fees_paid=new_fees,
                )
                self.db.update_position(updated_position)
                # Libera a margem total que foi reservada (notional + custos)
                reserved_margin = position.quantity * position.avg_entry_price + position.fees_paid
                self.wallet_manager.release_margin(reserved_margin, new_realized)
            else:
                updated_position = Position(
                    id=position.id,
                    symbol=position.symbol,
                    side=position.side,
                    quantity=remaining_qty,
                    entry_price=position.entry_price,
                    avg_entry_price=position.avg_entry_price,
                    current_price=position.current_price,
                    stop_price=position.stop_price,
                    take_profit_price=position.take_profit_price,
                    strategy_id=position.strategy_id,
                    status="open",
                    opened_at=position.opened_at,
                    closed_at="",
                    realized_pnl=new_realized,
                    fees_paid=new_fees,
                )
                self.db.update_position(updated_position)
                # Libera margem proporcional
                released_margin = quantity * position.avg_entry_price
                self.wallet_manager.release_margin(released_margin, net_pnl)
            
            # Registra trade
            trade = Trade(
                id=0,
                position_id=position.id,
                symbol=symbol,
                side="sell",
                quantity=quantity,
                price=price,
                fee=fee,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_cost=total_cost,
                is_entry=False,
                executed_at=now,
                strategy_id=strategy_id,
                cost_breakdown=cost_breakdown.to_dict() if cost_breakdown else "",
            )
            self.db.create_trade(trade)
            
            return ExecutionResult(
                success=True,
                message=f"Venda simulada: {quantity} {symbol} @ {price} | P&L: {net_pnl:.2f} USDT",
                position=self.db.get_position(position.id),
                trade=trade,
                wallet=self.db.load_wallet(),
                cost_breakdown=cost_breakdown,
            )
        
        else:
            # Entrada short (não implementado no MVP - apenas long)
            return ExecutionResult(False, "Short selling não implementado no MVP.")

    def update_position_price(self, strategy_id: str, current_price: float) -> Position | None:
        """Atualiza preço atual da posição e P&L não realizado."""
        position = self.db.get_open_position(strategy_id)
        if not position:
            return None
        
        updated = Position(
            **{**position.__dict__, "current_price": current_price}
        )
        self.db.update_position(updated)
        
        # Atualiza unrealized P&L na carteira
        if position.side == "long":
            unrealized = (current_price - position.avg_entry_price) * position.quantity
        else:
            unrealized = (position.avg_entry_price - current_price) * position.quantity
        unrealized -= position.fees_paid
        
        self.wallet_manager.update_unrealized_pnl(unrealized)
        
        return updated

    def check_stop_loss(self, strategy_id: str, current_price: float) -> bool:
        """Verifica se stop loss foi atingido."""
        position = self.db.get_open_position(strategy_id)
        if not position or position.stop_price <= 0:
            return False
        
        if position.side == "long":
            return current_price <= position.stop_price
        else:
            return current_price >= position.stop_price

    def update_trailing_stop(self, strategy_id: str, new_stop: float) -> Position | None:
        """Atualiza trailing stop (só avança a favor da posição)."""
        position = self.db.get_open_position(strategy_id)
        if not position:
            return None
        
        if position.side == "long" and new_stop > position.stop_price:
            updated = Position(**{**position.__dict__, "stop_price": new_stop})
            self.db.update_position(updated)
            return updated
        elif position.side == "short" and new_stop < position.stop_price:
            updated = Position(**{**position.__dict__, "stop_price": new_stop})
            self.db.update_position(updated)
            return updated
        
        return position  # Não atualiza se piorar o stop