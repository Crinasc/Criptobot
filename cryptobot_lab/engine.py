"""Carteira simulada e motor de execução de operações."""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Callable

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

    @staticmethod
    def _unrealized_for(position: Position, mark: float) -> float:
        """P&L flutuante líquido (já desconta taxas pagas na posição)."""
        if position.quantity <= 0:
            return 0.0
        if position.side == "long":
            pnl = (mark - position.avg_entry_price) * position.quantity
        else:
            pnl = (position.avg_entry_price - mark) * position.quantity
        return pnl - position.fees_paid

    def update_equity(self, current_btc_price: float) -> DBWallet:
        """Atualiza patrimônio total com base nas posições abertas."""
        wallet = self.db.load_wallet()
        positions = [p for p in self.db.get_all_positions() if p.status == "open"]

        unrealized = sum(
            self._unrealized_for(position, current_btc_price) for position in positions
        )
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
        
        available = wallet.available_balance - margin
        invested = wallet.invested_capital + margin
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=available,
            invested_capital=invested,
            total_equity=available + invested + wallet.unrealized_pnl,
            realized_pnl=wallet.realized_pnl,
            unrealized_pnl=wallet.unrealized_pnl,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.db.save_wallet(updated)
        return updated

    def release_margin(
        self,
        margin: float,
        realized_pnl: float = 0.0,
        unrealized_pnl: float | None = None,
    ) -> DBWallet:
        """Devolve a margem desta saída e soma só o P&L deste fechamento.

        `realized_pnl` é o resultado líquido desta perna (preço, taxa de
        entrada proporcional e taxa de saída). Não é o acumulado da posição.
        """
        wallet = self.db.load_wallet()
        available = wallet.available_balance + margin + realized_pnl
        invested = max(0.0, wallet.invested_capital - margin)
        if invested <= 1e-8:
            invested = 0.0
        if unrealized_pnl is None:
            unrealized_pnl = 0.0 if invested == 0.0 else wallet.unrealized_pnl
        updated = DBWallet(
            initial_capital=wallet.initial_capital,
            available_balance=available,
            invested_capital=invested,
            total_equity=available + invested + unrealized_pnl,
            realized_pnl=wallet.realized_pnl + realized_pnl,
            unrealized_pnl=unrealized_pnl,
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
        demo_client_factory: Callable[[Any], Any] | None = None,
    ):
        self.db = database
        self.wallet_manager = SimulatedWalletManager(database)
        self.cost_calculator_factory = cost_calculator_factory
        self.demo_client_factory = demo_client_factory
        self.logger = logging.getLogger("cryptobot_lab.engine")

    def _build_demo_client(self, settings):
        """Cria o cliente da Binance usado para enviar ordens reais na Demo."""
        if self.demo_client_factory is not None:
            return self.demo_client_factory(settings)
        from cryptobot_lab.binance_client import BinanceClient

        return BinanceClient(settings)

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

    @staticmethod
    def _order_time(timestamp_ms) -> str:
        """Converte o transactTime (ms) da Binance em ISO UTC."""
        if not timestamp_ms:
            return ""
        try:
            return datetime.fromtimestamp(int(timestamp_ms) / 1000, tz=timezone.utc).isoformat(
                timespec="seconds"
            )
        except (TypeError, ValueError, OSError):
            return ""

    def sync_wallet_from_demo(
        self,
        current_price: float,
        realized_delta: float = 0.0,
        prices: dict[str, float] | None = None,
    ):
        """
        Espelha o saldo em USDT da conta Demo na carteira local.

        O saldo disponível para novas compras passa a ser o saldo livre da Demo,
        e o capital investido é o custo das posições abertas registradas no app.
        """
        try:
            settings = self.db.load_settings()
        except Exception:
            return None
        if settings.execution_mode != "demo":
            return None

        try:
            client = self._build_demo_client(settings)
            if not client.is_configured():
                return None
            result = client.get_balances(("USDT",))
            if not result.get("success"):
                return None

            free_usdt = float(result["data"].get("USDT", {}).get("free", 0.0))
            positions = [p for p in self.db.get_all_positions() if p.status == "open"]
            marks = prices or {}
            unrealized = sum(
                self.wallet_manager._unrealized_for(p, marks.get(p.symbol, current_price))
                for p in positions
            )

            # Posições short são simuladas localmente (Spot Demo não tem margem short).
            # Não sobrescrevemos a carteira com o saldo livre da Demo quando há short,
            # senão perdemos a contabilidade da margem/realized local.
            has_simulated_short = any(p.side == "short" for p in positions)
            existing = self.db.load_wallet()
            if has_simulated_short:
                wallet = DBWallet(
                    initial_capital=existing.initial_capital,
                    available_balance=existing.available_balance,
                    invested_capital=existing.invested_capital,
                    total_equity=existing.available_balance + existing.invested_capital + unrealized,
                    realized_pnl=existing.realized_pnl + realized_delta,
                    unrealized_pnl=unrealized,
                    updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                )
                self.db.save_wallet(wallet)
                return wallet

            invested = sum(p.quantity * p.avg_entry_price for p in positions)
            wallet = DBWallet(
                initial_capital=existing.initial_capital,
                available_balance=free_usdt,
                invested_capital=invested,
                total_equity=free_usdt + invested + unrealized,
                realized_pnl=existing.realized_pnl + realized_delta,
                unrealized_pnl=unrealized,
                updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.db.save_wallet(wallet)
            return wallet
        except Exception as exc:
            self.logger.warning(f"Falha ao sincronizar carteira com a Demo: {exc}")
            return None

    def _execute_demo_buy(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        stop_price: float,
    ) -> ExecutionResult:
        """Compra MARKET na Demo: abre long ou fecha short."""
        position = self.db.get_open_position(strategy_id)
        if position and position.side == "short":
            return self._execute_demo_buy_to_close_short(
                settings, position, symbol, price, quantity, usdt_amount
            )

        try:
            client = self._build_demo_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente Demo: {exc}")
        if not client.is_configured():
            return ExecutionResult(
                False,
                "Modo Demo ativo, mas as chaves da API não estão configuradas.",
            )

        if quantity is not None:
            quote_amount = quantity * price
        elif usdt_amount is not None:
            quote_amount = usdt_amount
        else:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")

        filters = client.get_symbol_filters(symbol)
        if not filters.get("success"):
            return ExecutionResult(False, filters.get("message", "Falha ao consultar regras do par."))
        rules = filters["data"]

        balances = client.get_balances((rules["quote_asset"],))
        if not balances.get("success"):
            return ExecutionResult(False, balances.get("message", "Falha ao consultar saldo."))
        free_quote = float(balances["data"].get(rules["quote_asset"], {}).get("free", 0.0))

        # Nunca gasta mais do que o saldo livre (com folga para oscilação do preço).
        quote_amount = round(min(quote_amount, free_quote * 0.999), 8)
        if quote_amount <= 0:
            return ExecutionResult(False, "Saldo disponível insuficiente na conta Demo.")
        if quote_amount < rules["min_notional"]:
            return ExecutionResult(
                False,
                f"Ordem abaixo do mínimo da Demo: {quote_amount:.2f} {rules['quote_asset']} "
                f"< {rules['min_notional']:.2f}.",
            )

        placed = client.place_market_buy(symbol, quote_amount)
        if not placed.get("success"):
            return ExecutionResult(False, placed.get("message", "Falha ao enviar ordem de compra."))

        fill = client.parse_order_fill(
            placed["order"], rules["base_asset"], rules["quote_asset"]
        )
        if fill["executed_qty"] <= 0 or fill["avg_price"] <= 0:
            return ExecutionResult(False, "A Demo não executou a ordem de compra.")
        # Arredonda para o step negociável: a posição precisa ser vendável
        # exatamente pela quantidade registrada.
        net_qty = self._round_qty(fill["net_base_qty"], rules["step_size"])
        if net_qty <= 0:
            return ExecutionResult(False, "Quantidade líquida recebida inválida.")

        avg_price = fill["avg_price"]
        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")

        position = Position(
            id=0,
            symbol=symbol,
            side="long",
            quantity=net_qty,
            entry_price=avg_price,
            avg_entry_price=avg_price,
            current_price=avg_price,
            stop_price=stop_price,
            take_profit_price=0.0,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=0.0,
            fees_paid=fill["fee_quote"],
        )
        try:
            position_id = self.db.create_position(position)
            position = Position(**{**position.__dict__, "id": position_id})
        except Exception as exc:
            self.logger.exception("Compra Demo executada sem registro local")
            return ExecutionResult(
                False,
                f"A Demo executou a compra (ordem {fill['order_id']}), mas o app não gravou "
                f"a posição: {exc}",
            )

        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy",
            quantity=net_qty,
            price=avg_price,
            fee=fill["fee_quote"],
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=fill["fee_quote"],
            is_entry=True,
            executed_at=now,
            strategy_id=strategy_id,
            cost_breakdown={
                "mode": "demo",
                "order_id": fill["order_id"],
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
                "base_commission": fill["base_commission"],
                "quote_commission": fill["quote_commission"],
            },
        )
        self.db.create_trade(trade)
        self.sync_wallet_from_demo(avg_price)

        return ExecutionResult(
            success=True,
            message=(
                f"Compra DEMO executada: {net_qty:.8f} {symbol} @ {avg_price:,.2f} "
                f"(ordem {fill['order_id']})"
            ),
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
        )

    def _execute_demo_sell_to_open_short(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        stop_price: float,
    ) -> ExecutionResult:
        """Abre short simulado (Spot Demo não tem margem short nativa)."""
        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")

        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = quantity * price
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

        cost_breakdown = None
        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=False, is_maker=False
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
                is_maker=False,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )

        required_margin = notional + total_cost
        self.wallet_manager.reserve_margin(required_margin)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side="short",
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
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="sell",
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
        # Mantém saldo coerente com a Demo quando possível.
        self.sync_wallet_from_demo(price)
        return ExecutionResult(
            success=True,
            message=f"Short DEMO (simulado) aberto: {quantity} {symbol} @ {price:,.2f}",
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

    def _execute_demo_buy_to_close_short(
        self,
        settings,
        position: Position,
        symbol: str,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
    ) -> ExecutionResult:
        """Fecha short: no modo Demo usa fechamento simulado (Spot não tem short nativo)."""
        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida para fechar short.")

        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        cost_breakdown = None
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=True, is_maker=False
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
                is_maker=False,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )

        gross_pnl = (position.avg_entry_price - price) * quantity
        net_pnl = gross_pnl - total_cost
        remaining = position.quantity - quantity
        if remaining <= 0.000001:
            remaining = 0.0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        new_realized = position.realized_pnl + net_pnl
        new_fees = position.fees_paid + total_cost
        updated_position = Position(
            id=position.id,
            symbol=position.symbol,
            side=position.side,
            quantity=remaining,
            entry_price=position.entry_price,
            avg_entry_price=position.avg_entry_price,
            current_price=price,
            stop_price=position.stop_price,
            take_profit_price=position.take_profit_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=new_realized,
            fees_paid=new_fees,
        )
        self.db.update_position(updated_position)
        released_margin = position.quantity * position.avg_entry_price + position.fees_paid if remaining <= 0 else quantity * position.avg_entry_price
        self.wallet_manager.release_margin(released_margin, net_pnl)
        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=symbol,
            side="buy",
            quantity=quantity,
            price=price,
            fee=fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=total_cost,
            is_entry=False,
            executed_at=now,
            strategy_id=position.strategy_id,
            cost_breakdown=cost_breakdown.to_dict() if cost_breakdown else "",
        )
        self.db.create_trade(trade)
        self.sync_wallet_from_demo(price, realized_delta=net_pnl)
        return ExecutionResult(
            success=True,
            message=f"Short DEMO fechado: {quantity} {symbol} @ {price:,.2f} | P&L: {net_pnl:.2f} USDT",
            position=self.db.get_position(position.id),
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

    def _execute_demo_sell(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        close_position: bool,
        stop_price: float = 0.0,
    ) -> ExecutionResult:
        """Venda MARKET na Demo: fecha long ou abre short."""
        position = self.db.get_open_position(strategy_id)
        if not position or position.side != "long":
            return self._execute_demo_sell_to_open_short(
                settings, strategy_id, symbol, price, quantity, stop_price
            )

        try:
            client = self._build_demo_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente Demo: {exc}")
        if not client.is_configured():
            return ExecutionResult(
                False,
                "Modo Demo ativo, mas as chaves da API não estão configuradas.",
            )

        filters = client.get_symbol_filters(symbol)
        if not filters.get("success"):
            return ExecutionResult(False, filters.get("message", "Falha ao consultar regras do par."))
        rules = filters["data"]

        sell_qty = position.quantity if (quantity is None or close_position) else min(
            quantity, position.quantity
        )
        sell_qty = self._round_qty(sell_qty, rules["step_size"])
        if sell_qty <= 0:
            return ExecutionResult(False, "Quantidade de venda inválida após arredondamento.")

        placed = client.place_market_sell(symbol, sell_qty)
        if not placed.get("success"):
            return ExecutionResult(False, placed.get("message", "Falha ao enviar ordem de venda."))

        fill = client.parse_order_fill(
            placed["order"], rules["base_asset"], rules["quote_asset"]
        )
        if fill["executed_qty"] <= 0 or fill["avg_price"] <= 0:
            return ExecutionResult(False, "A Demo não executou a ordem de venda.")

        avg_price = fill["avg_price"]
        gross_pnl = (avg_price - position.avg_entry_price) * fill["executed_qty"]
        net_pnl = gross_pnl - fill["fee_quote"]
        remaining = position.quantity - fill["executed_qty"]
        # Poeira abaixo do step size é tratada como posição encerrada.
        if remaining < rules["step_size"] or remaining <= 0:
            remaining = 0.0

        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")
        updated_position = Position(
            id=position.id,
            symbol=position.symbol,
            side=position.side,
            quantity=remaining,
            entry_price=position.entry_price,
            avg_entry_price=position.avg_entry_price,
            current_price=avg_price,
            stop_price=position.stop_price,
            take_profit_price=position.take_profit_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=position.realized_pnl + net_pnl,
            fees_paid=position.fees_paid + fill["fee_quote"],
        )
        self.db.update_position(updated_position)

        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=symbol,
            side="sell",
            quantity=fill["executed_qty"],
            price=avg_price,
            fee=fill["fee_quote"],
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=fill["fee_quote"],
            is_entry=False,
            executed_at=now,
            strategy_id=strategy_id,
            cost_breakdown={
                "mode": "demo",
                "order_id": fill["order_id"],
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
                "base_commission": fill["base_commission"],
                "quote_commission": fill["quote_commission"],
            },
        )
        self.db.create_trade(trade)
        self.sync_wallet_from_demo(avg_price, realized_delta=net_pnl)

        return ExecutionResult(
            success=True,
            message=(
                f"Venda DEMO executada: {fill['executed_qty']:.8f} {symbol} @ "
                f"{avg_price:,.2f} | P&L: {net_pnl:.2f} USDT (ordem {fill['order_id']})"
            ),
            position=self.db.get_position(position.id),
            trade=trade,
            wallet=self.db.load_wallet(),
        )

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
        Executa compra simulada.

        - Sem posição aberta: abre LONG.
        - Com posição SHORT aberta: fecha (total ou parcial) o SHORT.
        """
        settings = self.db.load_settings()
        if settings.execution_mode == "demo":
            return self._execute_demo_buy(
                settings, strategy_id, symbol, price, quantity, usdt_amount, stop_price
            )

        position = self.db.get_open_position(strategy_id)
        if position and position.side == "short":
            return self._close_short_position(
                position, price, quantity, usdt_amount, is_maker=is_maker
            )

        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")

        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = quantity * price
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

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
        self.wallet_manager.reserve_margin(required_margin)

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

    def _close_short_position(
        self,
        position: Position,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Fecha posição short (total ou parcial)."""
        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida para fechar short.")

        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        cost_breakdown = None
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=True, is_maker=is_maker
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

        gross_pnl = (position.avg_entry_price - price) * quantity
        net_pnl = gross_pnl - total_cost
        remaining = position.quantity - quantity
        if remaining <= 0.000001:
            remaining = 0.0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        new_realized = position.realized_pnl + net_pnl
        new_fees = position.fees_paid + total_cost
        updated_position = Position(
            id=position.id,
            symbol=position.symbol,
            side=position.side,
            quantity=remaining,
            entry_price=position.entry_price,
            avg_entry_price=position.avg_entry_price,
            current_price=price,
            stop_price=position.stop_price,
            take_profit_price=position.take_profit_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=new_realized,
            fees_paid=new_fees,
        )
        self.db.update_position(updated_position)
        released_margin = (
            position.quantity * position.avg_entry_price + position.fees_paid
            if remaining <= 0
            else quantity * position.avg_entry_price
        )
        self.wallet_manager.release_margin(released_margin, net_pnl)
        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=position.symbol,
            side="buy",
            quantity=quantity,
            price=price,
            fee=fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=total_cost,
            is_entry=False,
            executed_at=now,
            strategy_id=position.strategy_id,
            cost_breakdown=cost_breakdown.to_dict() if cost_breakdown else "",
        )
        self.db.create_trade(trade)
        return ExecutionResult(
            success=True,
            message=f"Short fechado: {quantity} {position.symbol} @ {price} | P&L: {net_pnl:.2f} USDT",
            position=self.db.get_position(position.id),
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
        stop_price: float = 0.0,
    ) -> ExecutionResult:
        """
        Executa venda simulada.

        - Com posição LONG aberta: fecha (total ou parcial) o LONG.
        - Sem posição aberta: abre SHORT.
        """
        settings = self.db.load_settings()
        if settings.execution_mode == "demo":
            return self._execute_demo_sell(
                settings, strategy_id, symbol, price, quantity, close_position, stop_price
            )

        position = self.db.get_open_position(strategy_id)
        if position and position.side == "long":
            return self._close_long_position(position, price, quantity, close_position, is_maker)
        if position and position.side == "short":
            return ExecutionResult(False, "Já existe posição short aberta para esta estratégia.")
        return self._open_short_position(strategy_id, symbol, price, quantity, is_maker, stop_price)

    def _close_long_position(
        self,
        position: Position,
        price: float,
        quantity: float | None,
        close_position: bool,
        is_maker: bool,
    ) -> ExecutionResult:
        if quantity is None or close_position:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida.")

        cost_breakdown = None
        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=False, is_maker=is_maker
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

        gross_pnl = (price - position.avg_entry_price) * quantity
        net_pnl = gross_pnl - total_cost
        remaining_qty = position.quantity - quantity
        new_fees = position.fees_paid + total_cost
        new_realized = position.realized_pnl + net_pnl
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        if remaining_qty <= 0.000001:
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
            released_margin = quantity * position.avg_entry_price
            self.wallet_manager.release_margin(released_margin, net_pnl)

        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=position.symbol,
            side="sell",
            quantity=quantity,
            price=price,
            fee=fee,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=total_cost,
            is_entry=False,
            executed_at=now,
            strategy_id=position.strategy_id,
            cost_breakdown=cost_breakdown.to_dict() if cost_breakdown else "",
        )
        self.db.create_trade(trade)
        return ExecutionResult(
            success=True,
            message=f"Venda simulada: {quantity} {position.symbol} @ {price} | P&L: {net_pnl:.2f} USDT",
            position=self.db.get_position(position.id),
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

    def _open_short_position(
        self,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        is_maker: bool,
        stop_price: float,
    ) -> ExecutionResult:
        if quantity is None:
            return ExecutionResult(False, "Deve informar quantity para abrir short.")
        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = quantity * price
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

        cost_breakdown = None
        calculator = self._get_cost_calculator()
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=False, is_maker=is_maker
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

        required_margin = notional + total_cost
        self.wallet_manager.reserve_margin(required_margin)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side="short",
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
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="sell",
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
            message=f"Short aberto: {quantity} {symbol} @ {price}",
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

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