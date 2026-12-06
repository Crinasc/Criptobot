"""Executor de ordens (Lote 8): envia, confere e reconcilia.

O ``OrderExecutor`` é quem fala com a corretora (ou com a carteira
simulada) — recebe uma decisão de entrada/saída, envia a ordem, confere
o que foi executado de verdade e registra só o que executou (o fill
vira a posição registrada). Ele NÃO decide se pode entrar (isso é o
porteiro, ``risk.py``) e NÃO decide o que fazer (isso é a estratégia):
só executa.

Extraído de ``core/engine.py`` sem mudar o que é enviado: mesmas
ordens, mesmos tamanhos, mesmas checagens de fill, mesmos retries e
mesma reconciliação de stops órfãos.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from cryptobot_lab.money import ZERO, to_money
from cryptobot_lab.simulation.cost_calculator import CostCalculator, CostBreakdown
from cryptobot_lab.data.database import Database, Position, Trade, SimulatedWallet as DBWallet



@dataclass(frozen=True)
class ExecutionResult:
    """Resultado de uma tentativa de execução."""
    success: bool
    message: str
    position: Position | None = None
    trade: Trade | None = None
    wallet: DBWallet | None = None
    cost_breakdown: CostBreakdown | None = None
def _trade_cost(trade: Trade) -> Decimal:
    """Custo total da execução, com compatibilidade para registros antigos."""
    return to_money(trade.total_cost or trade.fee or 0)


class OrderExecutor:
    """Envia ordens, confere a execução e registra o que executou."""

    def __init__(
        self,
        database: Database,
        wallet_manager,
        cost_calculator_factory: Callable[[str], CostCalculator | None] | None = None,
        futures_client_factory: Callable[[Any], Any] | None = None,
    ):
        """``wallet_manager`` é o SimulatedWalletManager do motor (a carteira).

        Recebido pronto para não criar dependência circular com
        ``engine.py``: o executor só usa ``reserve/release/can_open`` e
        ``_unrealized_for`` dele.
        """
        self.db = database
        self.wallet_manager = wallet_manager
        self.cost_calculator_factory = cost_calculator_factory
        self.futures_client_factory = futures_client_factory
        self.logger = logging.getLogger("cryptobot_lab.core.execution")

    # ---------- entrada/saída (o motor chama estes três) ----------
    def open_long(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None = None,
        usdt_amount: float | None = None,
        stop_price: float = 0.0,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Abre LONG: Futures Demo/Testnet ou Simulado, conforme settings."""
        if settings.execution_mode == "demo":
            return self._execute_futures_open(
                settings, strategy_id, symbol, "long", price, quantity, usdt_amount, stop_price
            )
        return self._open_simulated_long(
            strategy_id, symbol, price, quantity, usdt_amount, stop_price, is_maker=is_maker
        )

    def open_short(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None = None,
        stop_price: float = 0.0,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Abre SHORT: Futures Demo/Testnet ou Simulado, conforme settings."""
        if settings.execution_mode == "demo":
            return self._execute_futures_open(
                settings, strategy_id, symbol, "short", price, quantity, None, stop_price
            )
        return self._open_simulated_short(
            strategy_id, symbol, price, quantity, stop_price, is_maker
        )

    def close_position(
        self,
        settings,
        position: Position,
        price: float,
        quantity: float | None = None,
        close_position: bool = False,
        usdt_amount: float | None = None,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Fecha (total ou parcial) uma posição aberta, no modo ativo."""
        if settings.execution_mode == "demo":
            return self._execute_futures_close(
                settings, position, price, quantity, close_position
            )
        if position.side == "long":
            return self._close_long_position(
                position, price, quantity, close_position, is_maker
            )
        return self._close_short_position(
            position, price, quantity, usdt_amount, is_maker=is_maker
        )

    def _open_simulated_long(
        self,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        stop_price: float,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Abre long na carteira simulada (sem margem real).

        Bloco movido de ``ExecutionEngine.execute_buy`` sem alteração:
        mesma validação de quantidade, mesma reserva de margem e mesmo
        registro de posição/trade. Dinheiro em Decimal (Lote 9 —
        Decisão 4): preço e stop viram Decimal na entrada; a quantidade
        continua float.
        """
        price_dec = to_money(price)
        stop_dec = to_money(stop_price)
        if quantity is None and usdt_amount is not None:
            quantity = float(to_money(usdt_amount) / price_dec)
        elif quantity is None:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")

        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = to_money(quantity) * price_dec
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

        cost_breakdown = None
        calculator = self._get_cost_calculator(symbol)
        total_cost = ZERO
        fee = ZERO
        spread_cost = ZERO
        slippage_cost = ZERO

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
                gross_value=ZERO,
                buy_fee=fee,
                sell_fee=ZERO,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=price_dec,
                exit_price=ZERO,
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
            entry_price=price_dec,
            avg_entry_price=price_dec,
            current_price=price_dec,
            stop_price=stop_dec,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=ZERO,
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
            price=price_dec,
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


    def _entry_fee_share(self, position: Position, quantity: float) -> Decimal:
        """Parte dos custos de entrada que pertence à quantidade encerrada.

        Usa as taxas reais das ordens de compra gravadas para a posição. Sem
        isso, o P&L realizado da posição ficava maior que o P&L da corretora.
        """
        if quantity <= 0:
            return ZERO
        try:
            entry_trades = [
                trade
                for trade in self.db.get_trades_for_position(position.id)
                if trade.is_entry
            ]
        except Exception:
            entry_trades = []
        entry_costs = sum((_trade_cost(trade) for trade in entry_trades), ZERO)
        # A fração usa a quantidade TOTAL comprada, não a quantidade restante:
        # em fechamentos parciais a taxa de entrada seria cobrada duas vezes.
        entry_quantity = sum((to_money(trade.quantity) for trade in entry_trades), ZERO)
        if entry_quantity <= 0:
            entry_quantity = to_money(position.quantity)
        if entry_quantity <= 0 or entry_costs <= 0:
            return ZERO
        return entry_costs * min(Decimal(1), to_money(quantity) / entry_quantity)

    def _recalc_unrealized_pnl(self) -> Decimal:
        """P&L não realizado agregado das posições ainda abertas (NF4).

        Após um fechamento parcial, o unrealized guardado na carteira fica
        defasado se for mantido como estava: ele ainda reflete a quantidade
        anterior ao fechamento. Recalcula a partir das posições restantes e
        do preço atual registrado de cada uma. Deve ser chamado depois de
        gravar a posição atualizada no banco.
        """
        open_positions = self.db.get_open_positions()
        return sum(
            (
                self.wallet_manager._unrealized_for(
                    item, item.current_price or item.avg_entry_price
                )
                for item in open_positions
            ),
            ZERO,
        )

    def _build_futures_client(self, settings):
        """Cria o cliente USD-M Futures (Demo ou Testnet)."""
        if self.futures_client_factory is not None:
            return self.futures_client_factory(settings)
        from cryptobot_lab.exchange.futures_client import BinanceFuturesClient

        return BinanceFuturesClient(settings)

    @staticmethod
    def _round_price(price, tick_size) -> Decimal:
        """Arredonda o preço para o tick da Binance, em Decimal.

        Devolve Decimal (o preço é dinheiro); quem envia à Binance
        formata com ``:.8f`` e quem guarda no banco usa o Decimal.
        """
        if to_money(tick_size) <= 0:
            return to_money(price)
        d = Decimal(str(price))
        tick = Decimal(str(tick_size))
        return (d // tick) * tick

    def _get_cost_calculator(self, symbol: str) -> CostCalculator | None:
        if self.cost_calculator_factory:
            return self.cost_calculator_factory(symbol)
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

    @staticmethod
    def _new_client_order_id() -> str:
        """Id único por tentativa de ordem: "nxb" + 32 hex (35 caracteres).

        Válido na Binance (só letras/números, até 36 caracteres). Cada
        tentativa gera um id novo, então um reenvio nunca é confundido com
        a tentativa anterior.
        """
        return "nxb" + uuid.uuid4().hex

    @staticmethod
    def _fill_is_usable(fill: dict) -> bool:
        """True só se a ordem executou alguma coisa.

        Aceita FILLED e PARTIALLY_FILLED com executed_qty > 0. Status
        ausente (respostas antigas) mantém o comportamento legado
        (vale executed_qty > 0). NEW/EXPIRED/CANCELED/REJECTED nunca valem.
        """
        status = str(fill.get("status") or "").upper()
        executed = float(fill.get("executed_qty") or 0)
        if status in ("FILLED", "PARTIALLY_FILLED", ""):
            return executed > 0
        return False

    def _checked_fill(self, fill: dict, label: str) -> tuple[dict | None, str]:
        """Valida o status do fill; parcial registra só o executado.

        Retorna (fill, "") se utilizável, ou (None, mensagem) se a ordem
        não executou nada — nesse caso nenhuma posição é criada.
        """
        status = str(fill.get("status") or "").upper()
        if status == "PARTIALLY_FILLED" and float(fill.get("executed_qty") or 0) > 0:
            self.logger.warning(
                f"Ordem {label} parcialmente executada "
                f"({fill['executed_qty']} executados); o restante continua vivo "
                "na Binance e NÃO foi registrado como executado."
            )
            return fill, ""
        if not self._fill_is_usable(fill):
            return None, (
                f"Ordem {label} não executou (status {status or 'desconhecido'}); "
                "nenhuma posição foi criada."
            )
        return fill, ""

    def _resolve_order_after_error(
        self, client, symbol: str, client_order_id: str, base_asset: str, quote_asset: str
    ) -> dict | None:
        """Após falha/timeout no envio, verifica se a ordem executou na Binance.

        Consulta pela clientOrderId e devolve o fill normalizado se a ordem
        for encontrada, ou None se não for encontrada / não for possível
        consultar. Nunca levanta exceção nem envia outra ordem.
        """
        if not client_order_id:
            return None
        get_order = getattr(client, "get_order", None)
        if get_order is None:
            return None
        try:
            result = get_order(symbol, client_order_id=client_order_id)
        except Exception as exc:
            self.logger.warning(
                f"Falha ao consultar ordem {client_order_id} após erro de envio: {exc}"
            )
            return None
        if not isinstance(result, dict) or not result.get("success"):
            if isinstance(result, dict) and result.get("not_found"):
                self.logger.info(
                    f"Ordem {client_order_id} não encontrada na Binance após erro "
                    "de envio: não executou."
                )
            else:
                message = result.get("message") if isinstance(result, dict) else result
                self.logger.warning(
                    f"Não foi possível consultar a ordem {client_order_id} após "
                    f"erro de envio: {message}"
                )
            return None
        try:
            return client.parse_order_fill(result["order"], base_asset, quote_asset)
        except Exception as exc:
            self.logger.warning(
                f"Falha ao interpretar a ordem {client_order_id} consultada: {exc}"
            )
            return None

    def _place_and_resolve_fill(
        self, client, place_call, symbol: str, base_asset: str, quote_asset: str, label: str
    ) -> tuple[dict | None, str]:
        """Envia uma ordem com clientOrderId único e devolve (fill, erro).

        ``place_call`` recebe o clientOrderId gerado e retorna o dict do
        cliente. Se o envio falhar (timeout/rede), tenta resolver pela
        clientOrderId antes de desistir: ordem executada vira sucesso com a
        quantidade executada; ordem encontrada como NEW não gera segunda
        ordem — o chamador só recebe a falha.
        """
        client_order_id = self._new_client_order_id()
        try:
            placed = place_call(client_order_id)
        except Exception as exc:
            placed = {"success": False, "message": str(exc)}
        if placed.get("success"):
            fill = client.parse_order_fill(
                placed["order"], base_asset, quote_asset
            )
            fill["client_order_id"] = client_order_id
            return self._checked_fill(fill, label)
        fill = self._resolve_order_after_error(
            client, symbol, client_order_id, base_asset, quote_asset
        )
        if fill is None:
            return None, placed.get("message", f"Falha ao enviar ordem ({label}).")
        fill["client_order_id"] = client_order_id
        if self._fill_is_usable(fill):
            self.logger.warning(
                f"Ordem {label} {client_order_id} executou apesar do erro no "
                f"envio; recuperada via consulta (status {fill.get('status')}, "
                f"executado {fill.get('executed_qty')}). Nenhuma segunda ordem "
                "foi enviada."
            )
            return self._checked_fill(fill, label)
        return None, (
            f"Ordem {label} encontrada na Binance com status "
            f"{fill.get('status') or 'desconhecido'} e nada executado; nenhuma "
            "segunda ordem foi enviada."
        )

    @staticmethod
    def _new_stop_client_algo_id() -> str:
        """Id único por tentativa de stop: "nxbs" + 32 hex (36 caracteres).

        Válido como clientAlgoId na Binance (só letras/números, até 36
        caracteres). A mesma tentativa reusa o mesmo id em todas as
        retentativas; uma nova tentativa de stop gera um id novo.
        """
        return "nxbs" + uuid.uuid4().hex

    def _find_created_stop(
        self, client, symbol: str, client_algo_id: str
    ) -> dict | None:
        """Procura nos stops abertos o stop com este clientAlgoId (N1).

        Devolve o stop encontrado ou None. Nunca levanta exceção nem
        envia ordem: qualquer falha na consulta vira log e a retentativa
        segue (o pior caso é o comportamento antigo, de criar outro).
        """
        get_open = getattr(client, "get_open_algo_orders", None)
        if get_open is None:
            return None
        try:
            result = get_open(symbol)
        except Exception as exc:
            self.logger.warning(
                f"Falha ao consultar stops abertos antes de retentar: {exc}"
            )
            return None
        if not isinstance(result, dict) or not result.get("success"):
            return None
        for order in result.get("orders") or []:
            if str(order.get("clientAlgoId") or "") == client_algo_id:
                return order
        return None

    def _place_stop_market_with_retry(
        self, client, symbol: str, side: str, stop_price: float, attempts: int = 2
    ) -> dict:
        """Envia STOP_MARKET com uma retentativa (NF9) e sem duplicar (N1).

        Toda a tentativa usa o mesmo clientAlgoId. Se o envio falhar,
        antes de retentar o motor consulta os stops abertos: se o stop
        já foi criado (resposta perdida no envio), reutiliza o existente
        em vez de criar outro stop closePosition para a mesma posição.
        """
        client_algo_id = self._new_stop_client_algo_id()
        last: dict = {"success": False, "message": "stop não enviado"}
        for attempt in range(attempts):
            try:
                result = client.place_stop_market(
                    symbol, side, stop_price, client_algo_id=client_algo_id
                )
            except Exception as exc:
                result = {"success": False, "message": str(exc)}
            if result.get("success"):
                return result
            last = result
            if attempt + 1 < attempts:
                reused = self._find_created_stop(client, symbol, client_algo_id)
                if reused is not None:
                    self.logger.warning(
                        "Stop %s já estava criado na Binance (resposta "
                        "perdida no envio); reutilizado em vez de criar "
                        "outro.",
                        reused.get("algoId") or reused.get("orderId") or "?",
                    )
                    return {"success": True, "order": reused, "reused": True}
                self.logger.warning(
                    f"Envio do stop falhou ({result.get('message')}); retentando "
                    "uma vez."
                )
        return last

    def _cancel_own_futures_stop(self, client, position: Position) -> tuple[bool, str]:
        """Cancela SÓ o stop da própria posição (NF1), com uma retentativa.

        Retorna (True, "") se não havia stop registrado ou se o cancelamento
        foi confirmado; (False, mensagem) caso contrário. Nunca cancela os
        stops de outras posições no mesmo símbolo.
        """
        if not position.exchange_stop_id:
            return True, ""
        last: dict = {"success": False, "message": "cancelamento não enviado"}
        for _attempt in range(2):
            try:
                result = client.cancel_algo_order(
                    position.symbol, position.exchange_stop_id
                )
            except Exception as exc:
                result = {"success": False, "message": str(exc)}
            if result.get("success"):
                return True, ""
            last = result
        return False, str(last.get("message", ""))

    def _replace_futures_stop(
        self, settings, position: Position, new_stop: float
    ) -> tuple[bool, str, float, str]:
        """Cria o novo STOP_MARKET antes de cancelar o antigo, sem ficar sem proteção."""
        try:
            client = self._build_futures_client(settings)
            if not client.is_configured():
                return False, "Chaves da API Futures não configuradas.", new_stop, ""
            filters = client.get_symbol_filters(position.symbol)
            if filters.get("success"):
                new_stop = self._round_price(new_stop, filters["data"]["tick_size"])
            stop_side = "SELL" if position.side == "long" else "BUY"
            # Mesmo helper da abertura/fechamento: clientAlgoId único por
            # tentativa e reuso do stop já criado se a resposta se perder
            # (N1), para o trailing não criar um segundo stop.
            created = self._place_stop_market_with_retry(
                client, position.symbol, stop_side, new_stop
            )
            if not created.get("success"):
                return False, created.get("message", "Falha ao criar novo stop."), new_stop, ""
            order = created.get("order", {})
            new_stop_id = str(order.get("algoId") or order.get("orderId") or "")
            if position.exchange_stop_id:
                # NF10: o cancelamento do stop antigo é retentado uma vez;
                # se persistir, o trailing NÃO é dado como aplicado — tenta
                # desfazer o stop novo para voltar ao estado anterior.
                cancelled, cancel_error = self._cancel_own_futures_stop(
                    client, position
                )
                if not cancelled:
                    rollback_ok = False
                    if new_stop_id:
                        try:
                            rollback = client.cancel_algo_order(
                                position.symbol, new_stop_id
                            )
                            rollback_ok = bool(rollback.get("success"))
                        except Exception:
                            rollback_ok = False
                    if rollback_ok:
                        self.logger.error(
                            f"Trailing stop NÃO aplicado: o stop antigo "
                            f"{position.exchange_stop_id} não pôde ser cancelado "
                            f"({cancel_error}); o novo stop {new_stop_id} foi "
                            "desfeito e o stop antigo continua valendo."
                        )
                        return (
                            False,
                            "O stop antigo não pôde ser cancelado; o trailing "
                            "não foi aplicado.",
                            new_stop,
                            "",
                        )
                    self.logger.error(
                        f"Trailing stop NÃO aplicado com segurança: o stop antigo "
                        f"{position.exchange_stop_id} não pôde ser cancelado "
                        f"({cancel_error}) e o novo stop {new_stop_id} também não "
                        "pôde ser desfeito; dois stops closePosition podem "
                        "coexistir. Verifique manualmente na Binance."
                    )
                    return (
                        False,
                        "O stop antigo não pôde ser cancelado; o trailing não "
                        "foi aplicado com segurança.",
                        new_stop,
                        new_stop_id,
                    )
            return True, "", new_stop, new_stop_id
        except Exception as exc:
            return False, str(exc), new_stop, ""

    def _record_unprotected_futures_position(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        side: str,
        fill: dict,
        remaining_qty: float,
        stop_price: float,
        reserved_margin: float,
        label: str,
    ) -> ExecutionResult:
        """Registra localmente uma posição Futures viva na Binance, sem stop (NF3).

        Usado quando o fechamento de segurança após falha de stop não foi
        confirmado: a posição segue aberta (protegida só pelo stop local)
        para o próximo ciclo tentar de novo. Ajusta a margem reservada ao
        restante aberto. O P&L/taxas da parte eventualmente fechada não são
        contabilizados aqui — ficam sinalizados no log crítico.
        """
        if remaining_qty <= 0:
            self.wallet_manager.release_margin(reserved_margin, ZERO)
            return ExecutionResult(
                False,
                "O stop não foi aceito e o fechamento de segurança não foi "
                "confirmado como FILLED; nenhuma posição local foi registrada. "
                "Verifique a posição manualmente na Binance Futures.",
            )
        executed = float(fill.get("executed_qty") or 0)
        fee_share = (
            to_money(fill["fee_quote"]) * (to_money(remaining_qty) / to_money(executed)) if executed > 0 else ZERO
        )
        remaining_margin = to_money(remaining_qty) * to_money(fill["avg_price"]) + fee_share
        excess = to_money(reserved_margin) - remaining_margin
        if excess > 0:
            self.wallet_manager.release_margin(excess, ZERO)
        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side=side,
            quantity=remaining_qty,
            entry_price=to_money(fill["avg_price"]),
            avg_entry_price=to_money(fill["avg_price"]),
            current_price=to_money(fill["avg_price"]),
            stop_price=to_money(stop_price),
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=ZERO,
            fees_paid=fee_share,
            exchange_stop_id="",
        )
        try:
            position_id = self.db.create_position(position)
            position = Position(**{**position.__dict__, "id": position_id})
        except Exception as exc:
            self.logger.exception("Posição Futures sem stop executada sem registro local")
            return ExecutionResult(
                False,
                f"{label} executou a ordem {fill['order_id']}, o stop falhou e o "
                f"fechamento de segurança não foi confirmado; o app não gravou a "
                f"posição: {exc}. Feche manualmente na Binance Futures.",
            )
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy" if side == "long" else "sell",
            quantity=remaining_qty,
            price=to_money(fill["avg_price"]),
            fee=fee_share,
            spread_cost=ZERO,
            slippage_cost=ZERO,
            total_cost=fee_share,
            is_entry=True,
            executed_at=now,
            strategy_id=strategy_id,
            cost_breakdown={
                "mode": "futures_demo",
                "order_id": fill["order_id"],
                "client_order_id": fill.get("client_order_id", ""),
                "note": "safety_close_unconfirmed",
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
            },
            exchange_order_id=f"futures:{fill['order_id']}",
        )
        self.db.create_trade(trade)
        return ExecutionResult(
            success=False,
            message=(
                f"O stop não foi aceito e o fechamento de segurança NÃO foi "
                f"confirmado; {remaining_qty} {symbol} seguem abertos na Binance "
                "SEM stop (posição registrada localmente, protegida só pelo stop "
                "local)."
            ),
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
        )

    def _execute_futures_open(
        self,
        settings,
        strategy_id: str,
        symbol: str,
        side: str,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        stop_price: float,
    ) -> ExecutionResult:
        """Abre long ou short no USD-M Futures com STOP_MARKET na corretora.

        Dinheiro em Decimal (Lote 9 — Decisão 4): preço, stop, nocional
        e taxas são Decimal; a quantidade continua float. O fill da
        Binance vira Decimal na entrada, com ``to_money``.
        """
        price_dec = to_money(price)
        stop_dec = to_money(stop_price)
        label = (
            "Binance Futures Demo"
            if settings.binance_environment == "demo"
            else "Binance Futures Testnet"
        )
        if side not in ("long", "short"):
            return ExecutionResult(False, "Direção inválida para posição Futures.")
        if stop_dec <= 0:
            return ExecutionResult(
                False, "Operação recusada: toda entrada precisa de stop loss."
            )
        if side == "long" and stop_dec >= price_dec:
            return ExecutionResult(
                False, "Operação recusada: em uma entrada long, o stop precisa ficar abaixo do preço."
            )
        if side == "short" and stop_dec <= price_dec:
            return ExecutionResult(
                False, "Operação recusada: em uma entrada short, o stop precisa ficar acima do preço."
            )

        try:
            client = self._build_futures_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente {label}: {exc}")
        if not client.is_configured():
            return ExecutionResult(False, "As chaves da API Futures não estão configuradas.")

        if quantity is not None:
            order_qty = quantity
        elif usdt_amount is not None:
            order_qty = float(to_money(usdt_amount) / price_dec)
        else:
            return ExecutionResult(False, "Deve informar quantity ou usdt_amount")

        filters = client.get_symbol_filters(symbol)
        if not filters.get("success"):
            return ExecutionResult(False, filters.get("message", "Falha ao consultar regras do par."))
        rules = filters["data"]
        if rules.get("status") and rules["status"] != "TRADING":
            return ExecutionResult(False, f"O par {symbol} não está habilitado para negociação.")

        order_qty = self._round_qty(order_qty, rules.get("market_step_size", rules["step_size"]))
        if order_qty <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")
        if order_qty < rules.get("market_min_qty", rules["min_qty"]):
            return ExecutionResult(
                False, "A quantidade está abaixo do mínimo negociável no Futures."
            )
        notional = to_money(order_qty) * price_dec
        if rules.get("min_notional") and notional < to_money(rules["min_notional"]):
            return ExecutionResult(
                False,
                f"Ordem abaixo do mínimo de {label}: {notional:.2f} USDT "
                f"< {to_money(rules['min_notional']):.2f}.",
            )

        # NF8: valida e reserva a margem ANTES de enviar a ordem (nocional +
        # taxa estimada). Se a ordem falhar depois, a reserva é devolvida.
        fee_estimate = notional * Decimal("0.001")
        required_margin = notional + fee_estimate
        wallet = self.db.load_wallet()
        if wallet.available_balance < required_margin:
            return ExecutionResult(
                False,
                f"Saldo local insuficiente: {wallet.available_balance:.2f} USDT para "
                f"{required_margin:.2f} USDT (margem + taxa estimada).",
            )
        try:
            self.wallet_manager.reserve_margin(required_margin)
        except ValueError as exc:
            return ExecutionResult(
                False, f"Saldo local insuficiente para reservar margem: {exc}"
            )
        reserved_margin = required_margin

        configured = client.ensure_account_configuration(symbol, leverage=1)
        if not configured.get("success"):
            self.wallet_manager.release_margin(reserved_margin, ZERO)
            return ExecutionResult(False, configured.get("message", "Falha ao configurar a conta Futures."))

        # NF1: nunca cancela todos os stops do símbolo — isso removeria a
        # proteção de outras posições/estratégias. Na abertura não há stop
        # próprio para cancelar; nada é cancelado aqui.
        self.logger.info(
            f"Abertura Futures {symbol}: nenhum stop cancelado (só o stop da "
            "própria posição é cancelado, quando existe)."
        )

        order_side = "BUY" if side == "long" else "SELL"
        stop_side = "SELL" if side == "long" else "BUY"
        fill, error = self._place_and_resolve_fill(
            client,
            lambda coid: client.place_market_order(
                symbol, order_side, order_qty, new_client_order_id=coid
            ),
            symbol,
            rules["base_asset"],
            rules["quote_asset"],
            "abertura Futures",
        )
        if fill is None:
            self.wallet_manager.release_margin(reserved_margin, ZERO)
            return ExecutionResult(False, error)
        avg_price_dec = to_money(fill["avg_price"])
        if avg_price_dec <= 0:
            self.wallet_manager.release_margin(reserved_margin, ZERO)
            return ExecutionResult(
                False, f"{label} executou a ordem, mas sem preço médio válido."
            )
        filled_qty = self._round_qty(
            fill["executed_qty"], rules.get("market_step_size", rules["step_size"])
        )
        if filled_qty <= 0:
            self.wallet_manager.release_margin(reserved_margin, ZERO)
            return ExecutionResult(False, "Quantidade executada inválida.")

        # Ajusta a reserva ao que de fato executou (parcial executa menos).
        actual_margin = to_money(filled_qty) * avg_price_dec + to_money(fill["fee_quote"])
        margin_delta = reserved_margin - actual_margin
        if margin_delta > 0:
            self.wallet_manager.release_margin(margin_delta, ZERO)
        elif margin_delta < 0:
            try:
                self.wallet_manager.reserve_margin(-margin_delta)
            except ValueError as exc:
                self.logger.error(
                    f"Margem real da abertura Futures ({actual_margin:.2f}) excedeu "
                    f"a reserva ({reserved_margin:.2f}): {exc}"
                )
        reserved_margin = actual_margin

        stop_price = self._round_price(stop_dec, rules["tick_size"])
        stop = self._place_stop_market_with_retry(
            client, symbol, stop_side, stop_price
        )
        if not stop.get("success"):
            close_side = "SELL" if side == "long" else "BUY"
            close_client_order_id = self._new_client_order_id()
            try:
                closed = client.place_market_order(
                    symbol,
                    close_side,
                    filled_qty,
                    reduce_only=True,
                    new_client_order_id=close_client_order_id,
                )
            except Exception as exc:
                closed = {"success": False, "message": str(exc)}
            close_fill = None
            if closed.get("success"):
                close_fill = client.parse_order_fill(
                    closed["order"], rules["base_asset"], rules["quote_asset"]
                )
                close_fill["client_order_id"] = close_client_order_id
            else:
                # NF3: o fechamento pode ter executado apesar do erro.
                close_fill = self._resolve_order_after_error(
                    client,
                    symbol,
                    close_client_order_id,
                    rules["base_asset"],
                    rules["quote_asset"],
                )
            close_confirmed = (
                close_fill is not None
                and self._fill_is_usable(close_fill)
                and str(close_fill.get("status") or "").upper() == "FILLED"
                and float(close_fill.get("executed_qty") or 0) >= filled_qty - 1e-9
            )
            if close_confirmed:
                self.wallet_manager.release_margin(reserved_margin, ZERO)
                return ExecutionResult(
                    False,
                    f"O stop não foi aceito ({stop.get('message')}); a posição foi "
                    "fechada por segurança.",
                )
            # NF3: fill do fechamento de segurança NÃO confirmado — a posição
            # (toda ou o restante, se parcial) continua viva na Binance, sem
            # stop. Registra a posição local aberta para o próximo ciclo
            # tentar de novo (stop local + reconciliação), sem marcá-la
            # como fechada.
            executed_close = (
                float(close_fill.get("executed_qty") or 0)
                if close_fill is not None and self._fill_is_usable(close_fill)
                else 0.0
            )
            remaining_qty = self._round_qty(
                max(0.0, filled_qty - executed_close),
                rules.get("market_step_size", rules["step_size"]),
            )
            self.logger.error(
                f"CRÍTICO (NF3): stop da abertura Futures {symbol} recusado e o "
                f"fechamento de segurança NÃO foi confirmado (ordem de fechamento "
                f"{close_client_order_id}, status "
                f"{close_fill.get('status') if close_fill else 'desconhecido'}). "
                f"Restam {remaining_qty} {symbol} abertos na Binance SEM stop. A "
                "posição foi registrada localmente como aberta; feche-a ou "
                "reponha o stop manualmente se o próximo ciclo não resolver."
            )
            return self._record_unprotected_futures_position(
                settings,
                strategy_id,
                symbol,
                side,
                fill,
                remaining_qty,
                stop_price,
                reserved_margin,
                label,
            )

        stop_order = stop.get("order", {})
        stop_id = str(stop_order.get("algoId") or stop_order.get("orderId") or "")
        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side=side,
            quantity=filled_qty,
            entry_price=avg_price_dec,
            avg_entry_price=avg_price_dec,
            current_price=avg_price_dec,
            stop_price=stop_price,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=ZERO,
            fees_paid=to_money(fill["fee_quote"]),
            exchange_stop_id=stop_id,
        )
        try:
            position_id = self.db.create_position(position)
            position = Position(**{**position.__dict__, "id": position_id})
        except Exception as exc:
            self.logger.exception("Ordem Futures executada sem registro local")
            return ExecutionResult(
                False,
                f"{label} executou a ordem {fill['order_id']}, mas o app não gravou a "
                f"posição: {exc}. A posição está protegida pelo stop {stop_id}.",
            )

        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy" if side == "long" else "sell",
            quantity=filled_qty,
            price=avg_price_dec,
            fee=to_money(fill["fee_quote"]),
            spread_cost=ZERO,
            slippage_cost=ZERO,
            total_cost=to_money(fill["fee_quote"]),
            is_entry=True,
            executed_at=now,
            strategy_id=strategy_id,
            cost_breakdown={
                "mode": "futures_demo",
                "order_id": fill["order_id"],
                "client_order_id": fill.get("client_order_id", ""),
                "stop_id": stop_id,
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
            },
            exchange_order_id=f"futures:{fill['order_id']}",
        )
        self.db.create_trade(trade)
        # NF8: a margem já foi reservada antes da ordem (e ajustada ao fill);
        # nada a reservar aqui.

        return ExecutionResult(
            success=True,
            message=(
                f"{'Compra' if side == 'long' else 'Venda'} {label} executada: "
                f"{filled_qty:.8f} {symbol} @ {avg_price_dec:,.2f} "
                f"(ordem {fill['order_id']}, stop {stop_id})"
            ),
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
        )

    def _execute_futures_close(
        self,
        settings,
        position: Position,
        price: float,
        quantity: float | None,
        close_position: bool,
    ) -> ExecutionResult:
        """Fecha long/short no Futures com ordem reduceOnly a mercado."""
        label = (
            "Binance Futures Demo"
            if settings.binance_environment == "demo"
            else "Binance Futures Testnet"
        )
        try:
            client = self._build_futures_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente {label}: {exc}")
        if not client.is_configured():
            return ExecutionResult(False, "As chaves da API Futures não estão configuradas.")

        filters = client.get_symbol_filters(position.symbol)
        if not filters.get("success"):
            return ExecutionResult(False, filters.get("message", "Falha ao consultar regras do par."))
        rules = filters["data"]
        close_qty = (
            position.quantity
            if close_position or quantity is None
            else min(quantity, position.quantity)
        )
        close_qty = self._round_qty(
            close_qty, rules.get("market_step_size", rules["step_size"])
        )
        if close_qty <= 0:
            return ExecutionResult(False, "Quantidade de fechamento inválida.")
        if close_qty < rules.get("market_min_qty", rules["min_qty"]):
            return ExecutionResult(
                False, "A quantidade de fechamento está abaixo do mínimo negociável."
            )

        will_close_all = close_qty >= position.quantity - 1e-9
        if will_close_all:
            # NF1: cancela SÓ o stop desta posição. Se não houver id
            # registrado, nada é cancelado.
            cancelled, cancel_error = self._cancel_own_futures_stop(client, position)
            if not cancelled:
                self.logger.warning(
                    f"Não foi possível cancelar o stop {position.exchange_stop_id} "
                    f"de {position.symbol} antes do fechamento total "
                    f"({cancel_error}); o fechamento continua."
                )
            elif position.exchange_stop_id:
                self.logger.info(
                    f"Stop próprio {position.exchange_stop_id} de {position.symbol} "
                    "cancelado para o fechamento total."
                )
        else:
            # Fechamento parcial: o stop antigo fica até o novo ser colocado,
            # para a posição nunca ficar sem proteção (NF9).
            self.logger.info(
                f"Fechamento parcial de {position.symbol}: o stop antigo só será "
                "cancelado depois que o novo for aceito."
            )

        close_side = "SELL" if position.side == "long" else "BUY"
        fill, error = self._place_and_resolve_fill(
            client,
            lambda coid: client.place_market_order(
                position.symbol,
                close_side,
                close_qty,
                reduce_only=True,
                new_client_order_id=coid,
            ),
            position.symbol,
            rules["base_asset"],
            rules["quote_asset"],
            "fechamento Futures",
        )
        if fill is None:
            return ExecutionResult(False, error)
        avg_price = to_money(fill["avg_price"])
        if avg_price <= 0:
            return ExecutionResult(
                False, f"{label} executou o fechamento, mas sem preço médio válido."
            )

        executed_qty = to_money(fill["executed_qty"])
        gross_pnl = (
            (avg_price - position.avg_entry_price) * executed_qty
            if position.side == "long"
            else (position.avg_entry_price - avg_price) * executed_qty
        )
        net_pnl = (
            gross_pnl
            - to_money(fill["fee_quote"])
            - self._entry_fee_share(position, fill["executed_qty"])
        )
        remaining = position.quantity - fill["executed_qty"]
        if remaining < rules["step_size"] or remaining <= 0:
            remaining = 0.0

        # Se sobrar posição, recoloca a proteção; o stop antigo só é
        # cancelado depois que o novo for aceito.
        stop_id = "" if remaining <= 0 else position.exchange_stop_id
        partial_stop_failed = ""
        if remaining > 0:
            stop_side = "SELL" if position.side == "long" else "BUY"
            stop_price = self._round_price(position.stop_price, rules["tick_size"])
            replaced = self._place_stop_market_with_retry(
                client, position.symbol, stop_side, stop_price
            )
            if replaced.get("success"):
                stop_order = replaced.get("order", {})
                stop_id = str(
                    stop_order.get("algoId") or stop_order.get("orderId") or ""
                )
                cancelled, cancel_error = self._cancel_own_futures_stop(
                    client, position
                )
                if not cancelled:
                    self.logger.error(
                        f"Fechamento parcial de {position.symbol}: o novo stop "
                        f"{stop_id} foi criado, mas o stop antigo "
                        f"{position.exchange_stop_id} não pôde ser cancelado "
                        f"({cancel_error}); dois stops closePosition podem "
                        "coexistir. Verifique manualmente na Binance."
                    )
            else:
                # NF9: o fechamento parcial JÁ executou e precisa ficar
                # registrado, mas NÃO é sucesso: o stop não foi reposto e a
                # posição restante segue protegida só pelo stop antigo (que
                # não foi cancelado) e pelo stop local.
                partial_stop_failed = (
                    f"Fechamento parcial de {position.symbol} executado "
                    f"({fill['executed_qty']} @ {avg_price:,.2f}), mas o stop NÃO "
                    f"foi reposto na Binance ({replaced.get('message')}); a "
                    "posição restante continua protegida pelo stop antigo "
                    f"{position.exchange_stop_id or 'sem id registrado'} e pelo "
                    "stop local."
                )
                self.logger.error(partial_stop_failed)
                stop_id = position.exchange_stop_id
        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")
        updated = Position(
            id=position.id,
            symbol=position.symbol,
            side=position.side,
            quantity=remaining,
            entry_price=position.entry_price,
            avg_entry_price=position.avg_entry_price,
            current_price=avg_price,
            stop_price=position.stop_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=position.realized_pnl + net_pnl,
            fees_paid=position.fees_paid + to_money(fill["fee_quote"]),
            exchange_stop_id=stop_id,
        )
        self.db.update_position(updated)
        # Devolve-se nocional da perna
        # + taxa de entrada da perna, nunca position.fees_paid (C4/NF17).
        released_margin = (
            to_money(position.quantity) * position.avg_entry_price
            + self._entry_fee_share(position, position.quantity)
            if remaining <= 0
            else executed_qty * position.avg_entry_price
            + self._entry_fee_share(position, fill["executed_qty"])
        )
        if remaining <= 0:
            self.wallet_manager.release_margin(released_margin, net_pnl)
        else:
            self.wallet_manager.release_margin(
                released_margin, net_pnl,
                unrealized_pnl=self._recalc_unrealized_pnl(),
            )

        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=position.symbol,
            side="sell" if position.side == "long" else "buy",
            quantity=fill["executed_qty"],
            price=avg_price,
            fee=to_money(fill["fee_quote"]),
            spread_cost=ZERO,
            slippage_cost=ZERO,
            total_cost=to_money(fill["fee_quote"]),
            is_entry=False,
            executed_at=now,
            strategy_id=position.strategy_id,
            cost_breakdown={
                "mode": "futures_demo",
                "order_id": fill["order_id"],
                "client_order_id": fill.get("client_order_id", ""),
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
            },
            exchange_order_id=f"futures:{fill['order_id']}",
        )
        self.db.create_trade(trade)
        if partial_stop_failed:
            return ExecutionResult(
                success=False,
                message=partial_stop_failed,
                position=self.db.get_position(position.id),
                trade=trade,
                wallet=self.db.load_wallet(),
            )
        return ExecutionResult(
            success=True,
            message=(
                f"Fechamento {label}: {fill['executed_qty']:.8f} {position.symbol} @ "
                f"{avg_price:,.2f} | P&L: {net_pnl:.2f} USDT (ordem {fill['order_id']})"
            ),
            position=self.db.get_position(position.id),
            trade=trade,
            wallet=self.db.load_wallet(),
        )

    def _open_simulated_short(
        self,
        strategy_id: str,
        symbol: str,
        price: float,
        quantity: float | None,
        stop_price: float,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Abre short na carteira simulada (sem margem real).

        Dinheiro em Decimal (Lote 9 — Decisão 4): preço e stop viram
        Decimal na entrada; a quantidade continua float.
        """
        price_dec = to_money(price)
        stop_dec = to_money(stop_price)
        if quantity is None:
            return ExecutionResult(False, "Deve informar quantity para abrir short.")
        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = to_money(quantity) * price_dec
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

        calculator = self._get_cost_calculator(symbol)
        total_cost = ZERO
        fee = ZERO
        spread_cost = ZERO
        slippage_cost = ZERO
        cost_breakdown = None
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=False, is_maker=is_maker
            )
            fee = leg["fee"]
            spread_cost = leg["spread_cost"]
            slippage_cost = leg["slippage_cost"]
            total_cost = leg["total_cost"]
            cost_breakdown = CostBreakdown(
                gross_value=ZERO,
                buy_fee=ZERO,
                sell_fee=fee,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=price_dec,
                exit_price=ZERO,
                quantity=quantity,
                side="sell",
                is_maker=is_maker,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )
        self.wallet_manager.reserve_margin(notional + total_cost)

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side="short",
            quantity=quantity,
            entry_price=price_dec,
            avg_entry_price=price_dec,
            current_price=price_dec,
            stop_price=stop_dec,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=ZERO,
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
            price=price_dec,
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
            message=f"Short simulado aberto: {quantity} {symbol} @ {price}",
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
            cost_breakdown=cost_breakdown,
        )

    def _close_long_position(
        self,
        position: Position,
        price: float,
        quantity: float | None,
        close_position: bool,
        is_maker: bool,
    ) -> ExecutionResult:
        price_dec = to_money(price)
        if quantity is None or close_position:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida.")

        cost_breakdown = None
        calculator = self._get_cost_calculator(position.symbol)
        total_cost = ZERO
        fee = ZERO
        spread_cost = ZERO
        slippage_cost = ZERO
        if calculator:
            leg = calculator.calculate_single_leg(
                price=price, quantity=quantity, is_buy=False, is_maker=is_maker
            )
            fee = leg["fee"]
            spread_cost = leg["spread_cost"]
            slippage_cost = leg["slippage_cost"]
            total_cost = leg["total_cost"]
            cost_breakdown = CostBreakdown(
                gross_value=ZERO,
                buy_fee=ZERO,
                sell_fee=fee,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=ZERO,
                exit_price=price_dec,
                quantity=quantity,
                side="sell",
                is_maker=is_maker,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )

        gross_pnl = (price_dec - position.avg_entry_price) * to_money(quantity)
        net_pnl = gross_pnl - total_cost - self._entry_fee_share(position, quantity)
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
                current_price=price_dec,
                stop_price=position.stop_price,
                strategy_id=position.strategy_id,
                status="closed",
                opened_at=position.opened_at,
                closed_at=now,
                realized_pnl=new_realized,
                fees_paid=new_fees,
            )
            self.db.update_position(updated_position)
            # C4: devolve-se nocional + taxa de entrada desta perna e passa-se
            # SÓ o net_pnl da perna. Devolver position.fees_paid (todas as
            # taxas) reembolsaria taxas, e passar new_realized (acumulado)
            # somaria o P&L parcial duas vezes à carteira.
            reserved_margin = (
                to_money(position.quantity) * position.avg_entry_price
                + self._entry_fee_share(position, position.quantity)
            )
            self.wallet_manager.release_margin(reserved_margin, net_pnl)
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
                strategy_id=position.strategy_id,
                status="open",
                opened_at=position.opened_at,
                closed_at="",
                realized_pnl=new_realized,
                fees_paid=new_fees,
            )
            self.db.update_position(updated_position)
            # NF17: a perna devolve nocional + taxa de entrada proporcional;
            # o net_pnl já desconta essa taxa, então devolver só o nocional
            # a descontaria duas vezes do caixa. NF4: recalcula o unrealized
            # das posições restantes (a quantidade mudou).
            released_margin = to_money(quantity) * position.avg_entry_price + self._entry_fee_share(
                position, quantity
            )
            self.wallet_manager.release_margin(
                released_margin, net_pnl,
                unrealized_pnl=self._recalc_unrealized_pnl(),
            )

        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=position.symbol,
            side="sell",
            quantity=quantity,
            price=price_dec,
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

    def _close_short_position(
        self,
        position: Position,
        price: float,
        quantity: float | None,
        usdt_amount: float | None,
        is_maker: bool = False,
    ) -> ExecutionResult:
        """Fecha posição short (total ou parcial).

        Dinheiro em Decimal (Lote 9 — Decisão 4).
        """
        price_dec = to_money(price)
        if quantity is None and usdt_amount is not None:
            quantity = float(to_money(usdt_amount) / price_dec)
        elif quantity is None:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida para fechar short.")

        calculator = self._get_cost_calculator(position.symbol)
        total_cost = ZERO
        fee = ZERO
        spread_cost = ZERO
        slippage_cost = ZERO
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
                gross_value=ZERO,
                buy_fee=fee,
                sell_fee=ZERO,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=price_dec,
                exit_price=ZERO,
                quantity=quantity,
                side="buy",
                is_maker=is_maker,
                commission_used=leg["commission_used"],
                spread_pct_used=leg["spread_pct"],
                slippage_pct_used=0.0,
            )

        gross_pnl = (position.avg_entry_price - price_dec) * to_money(quantity)
        net_pnl = gross_pnl - total_cost - self._entry_fee_share(position, quantity)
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
            current_price=price_dec,
            stop_price=position.stop_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=new_realized,
            fees_paid=new_fees,
        )
        self.db.update_position(updated_position)
        # Devolve-se nocional da perna
        # + taxa de entrada da perna, nunca position.fees_paid (C4/NF17).
        released_margin = (
            to_money(position.quantity) * position.avg_entry_price
            + self._entry_fee_share(position, position.quantity)
            if remaining <= 0
            else to_money(quantity) * position.avg_entry_price
            + self._entry_fee_share(position, quantity)
        )
        if remaining <= 0:
            self.wallet_manager.release_margin(released_margin, net_pnl)
        else:
            self.wallet_manager.release_margin(
                released_margin, net_pnl,
                unrealized_pnl=self._recalc_unrealized_pnl(),
            )
        trade = Trade(
            id=0,
            position_id=position.id,
            symbol=position.symbol,
            side="buy",
            quantity=quantity,
            price=price_dec,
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
