"""Motor de trading: orquestra decidir, autorizar e executar.

O motor já não envia ordens nem decide sozinho (Lote 8):

- a estratégia DECIDE (sinal de compra/venda/segurar);
- o porteiro (``core/risk.py``) AUTORIZA ou trava a entrada;
- o executor (``core/execution.py``) ENVIA a ordem, confere a execução
  e registra o que executou de verdade.

O motor orquestra esse caminho (``execute_decision`` / ``execute_buy`` /
``execute_sell``), cuida da carteira simulada
(``SimulatedWalletManager``), da reconciliação com a Binance e do
trailing stop. A carteira simulada ainda vive aqui — extraí-la é
trabalho de outro lote.
"""

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from cryptobot_lab.core.execution import ExecutionResult, OrderExecutor, _trade_cost
from cryptobot_lab.core.risk import RiskGate, RiskState
from cryptobot_lab.data.database import Database, Position, Trade, SimulatedWallet as DBWallet
from cryptobot_lab.money import MONEY_EPSILON, ZERO, to_money
from cryptobot_lab.simulation.cost_calculator import CostBreakdown, CostCalculator

# ExecutionResult e _trade_cost vivem em core/execution.py; este módulo
# os reexporta para quem já importava daqui (testes, telas).
__all__ = ["ExecutionResult", "SimulatedWalletManager", "ExecutionEngine", "remaining_entry_cost"]



def remaining_entry_cost(position: Position, trades: list[Trade]) -> Decimal:
    """Custo de entrada ainda atribuível à quantidade que permanece aberta.

    Devolve Decimal (Lote 9 — Decisão 4); a proporção usa a quantidade
    (float) convertida para Decimal, para a conta não passar por float.
    """
    entries = [trade for trade in trades if trade.is_entry]
    entry_quantity = sum((to_money(trade.quantity) for trade in entries), ZERO)
    if entry_quantity > 0:
        entry_cost = sum((_trade_cost(trade) for trade in entries), ZERO)
        return entry_cost * min(
            Decimal(1),
            max(ZERO, to_money(position.quantity)) / entry_quantity,
        )

    # Compatibilidade com posições legadas que não têm trade de entrada.
    closed_costs = sum((_trade_cost(trade) for trade in trades if not trade.is_entry), ZERO)
    return max(ZERO, to_money(position.fees_paid) - closed_costs)

class SimulatedWalletManager:
    """Gerencia a carteira simulada (saldo, posições, P&L)."""

    def __init__(self, database: Database):
        self.db = database
        self.logger = logging.getLogger("cryptobot_lab.core.engine")

    def get_wallet(self) -> DBWallet:
        return self.db.load_wallet()

    def set_initial_capital(self, capital) -> DBWallet:
        """Define capital inicial e reseta carteira."""
        capital = to_money(capital)
        if capital <= 0:
            raise ValueError("Capital inicial deve ser positivo.")
        return self.db.reset_wallet(capital)

    def _unrealized_for(self, position: Position, mark) -> Decimal:
        """P&L flutuante líquido, descontando só custos da parte ainda aberta."""
        if position.quantity <= 0:
            return ZERO
        mark_dec = to_money(mark)
        if position.side == "long":
            pnl = (mark_dec - position.avg_entry_price) * to_money(position.quantity)
        else:
            pnl = (position.avg_entry_price - mark_dec) * to_money(position.quantity)
        trades = self.db.get_trades_for_position(position.id)
        return pnl - remaining_entry_cost(position, trades)

    def can_open_position(self, required_margin) -> tuple[bool, str]:
        """Verifica se há saldo suficiente para abrir posição."""
        wallet = self.db.load_wallet()
        required_margin = to_money(required_margin)
        if wallet.available_balance < required_margin:
            return False, f"Saldo insuficiente: {wallet.available_balance:.2f} USDT disponível, {required_margin:.2f} USDT necessário."
        return True, ""

    def reserve_margin(self, margin) -> DBWallet:
        """Reserva margem para nova posição (move de disponível para investido)."""
        margin = to_money(margin)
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
        margin,
        realized_pnl=ZERO,
        unrealized_pnl=None,
    ) -> DBWallet:
        """Devolve a margem desta saída e soma só o P&L deste fechamento.

        `realized_pnl` é o resultado líquido desta perna (preço, taxa de
        entrada proporcional e taxa de saída). Não é o acumulado da posição.
        """
        margin = to_money(margin)
        realized_pnl = to_money(realized_pnl)
        wallet = self.db.load_wallet()
        available = wallet.available_balance + margin + realized_pnl
        if margin > wallet.invested_capital + MONEY_EPSILON:
            # NF19: o clamp abaixo descartaria o excedente em silêncio.
            # Devolver mais margem do que foi investido indica erro de
            # contabilidade no fechamento; registra antes de clampar.
            self.logger.warning(
                "Margem a devolver (%.2f) excede o investido (%.2f); "
                "o excedente será descartado pelo clamp.",
                margin,
                wallet.invested_capital,
            )
        invested = max(ZERO, wallet.invested_capital - margin)
        if invested <= Decimal("0.00000001"):
            invested = ZERO
        if unrealized_pnl is None:
            unrealized_pnl = ZERO if invested == 0 else wallet.unrealized_pnl
        else:
            unrealized_pnl = to_money(unrealized_pnl)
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

    def update_unrealized_pnl(self, unrealized) -> DBWallet:
        """Atualiza P&L não realizado."""
        unrealized = to_money(unrealized)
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
        self.db.save_wallet(updated, record_event=False)
        return updated

class ExecutionEngine:
    """Motor de execução simulada e de ordens na Binance Demo/Testnet."""

    def __init__(
        self,
        database: Database,
        cost_calculator_factory: Callable[[str], CostCalculator | None] | None = None,
        futures_client_factory: Callable[[Any], Any] | None = None,
    ):
        self.db = database
        self.wallet_manager = SimulatedWalletManager(database)
        self.cost_calculator_factory = cost_calculator_factory
        self.futures_client_factory = futures_client_factory
        self.logger = logging.getLogger("cryptobot_lab.core.engine")
        # Lote 8: o porteiro (risco) e o executor (ordens) são os donos
        # de suas partes; o motor só orquestra e delega.
        self.risk_gate = RiskGate(database)
        self.executor = OrderExecutor(
            database,
            self.wallet_manager,
            cost_calculator_factory=cost_calculator_factory,
            futures_client_factory=futures_client_factory,
        )

    def _gate_entry(self, symbol: str, settings) -> ExecutionResult | None:
        """Passa a entrada pelo porteiro único de risco.

        Retorna o ExecutionResult de falha quando o porteiro trava, ou
        None quando a entrada pode seguir para o executor. Fechamentos
        nunca passam por aqui.
        """
        decision = self.risk_gate.authorize_entry(symbol=symbol, settings=settings)
        if decision.allowed:
            return None
        self.logger.warning("Nova entrada bloqueada: %s", decision.reason)
        return ExecutionResult(False, decision.reason)


    def _daily_loss_block(self, settings) -> ExecutionResult | None:
        """Bloqueio de NOVAS entradas quando o limite de perda do dia bateu.

        Compatibilidade (Lote 8): delega ao porteiro único de risco
        (``RiskGate``), que avalia a regra diária de ``daily_loss.py``.
        Só os caminhos de abertura chamavam este método: fechamentos por
        stop/trailing/manual nunca passam por aqui.
        """
        decision = self.risk_gate.evaluate(settings)
        if (
            decision.state is RiskState.REDUCE_ONLY
            and decision.daily_status is not None
            and decision.daily_status.hit
        ):
            self.logger.warning("Nova entrada bloqueada: %s", decision.reason)
            return ExecutionResult(False, decision.reason)
        return None


    def _unprotected_open_position(self, symbol: str) -> Position | None:
        """Posição aberta do símbolo sem stop (stop_price <= 0), se houver.

        Compatibilidade (Lote 8): delega ao porteiro único de risco.
        """
        return self.risk_gate._unprotected_open_position(symbol)


    def _unprotected_block(self, symbol: str) -> ExecutionResult | None:
        """Bloqueio de NOVAS entradas com posição aberta SEM STOP (S2.6).

        Compatibilidade (Lote 8): delega ao porteiro único de risco. Só
        os caminhos de abertura chamavam este método: fechar uma posição
        nunca passa por aqui. (O porteiro também avalia a regra diária;
        aqui só interessa a trava de posição sem stop, por isso o filtro
        pela mensagem — a regra diária tem método próprio.)
        """
        decision = self.risk_gate.authorize_entry(symbol=symbol)
        if decision.allowed or "SEM STOP" not in decision.reason:
            return None
        self.logger.warning("Nova entrada bloqueada: %s", decision.reason)
        return ExecutionResult(False, decision.reason)


    # ---------- delegações ao executor (Lote 8) ----------
    # Estes métodos vivem em OrderExecutor; o motor mantém
    # delegações finas porque a reconciliação e os testes
    # ainda usam estes nomes.

    def _entry_fee_share(self, position: Position, quantity: float) -> Decimal:
        """Delegação ao executor (Lote 8)."""
        return self.executor._entry_fee_share(position, quantity)

    def _recalc_unrealized_pnl(self) -> Decimal:
        """Delegação ao executor (Lote 8)."""
        return self.executor._recalc_unrealized_pnl()

    def _build_futures_client(self, settings):
        """Delegação ao executor (Lote 8)."""
        return self.executor._build_futures_client(settings)

    @staticmethod
    def _round_price(price, tick_size) -> Decimal:
        """Delegação ao executor (Lote 8)."""
        return OrderExecutor._round_price(price, tick_size)

    def _get_cost_calculator(self, symbol: str) -> CostCalculator | None:
        """Delegação ao executor (Lote 8)."""
        return self.executor._get_cost_calculator(symbol)

    def _round_qty(self, qty: float, step_size: float = 0.00001) -> float:
        """Delegação ao executor (Lote 8)."""
        return self.executor._round_qty(qty, step_size)

    @staticmethod
    def _order_time(timestamp_ms) -> str:
        """Delegação ao executor (Lote 8)."""
        return OrderExecutor._order_time(timestamp_ms)

    @staticmethod
    def _new_client_order_id() -> str:
        """Delegação ao executor (Lote 8)."""
        return OrderExecutor._new_client_order_id()

    @staticmethod
    def _fill_is_usable(fill: dict) -> bool:
        """Delegação ao executor (Lote 8)."""
        return OrderExecutor._fill_is_usable(fill)

    def _checked_fill(self, fill: dict, label: str) -> tuple[dict | None, str]:
        """Delegação ao executor (Lote 8)."""
        return self.executor._checked_fill(fill, label)

    def _resolve_order_after_error(self, client, symbol: str, client_order_id: str, base_asset: str, quote_asset: str) -> dict | None:
        """Delegação ao executor (Lote 8)."""
        return self.executor._resolve_order_after_error(client, symbol, client_order_id, base_asset, quote_asset)

    def _place_and_resolve_fill(self, client, place_call, symbol: str, base_asset: str, quote_asset: str, label: str) -> tuple[dict | None, str]:
        """Delegação ao executor (Lote 8)."""
        return self.executor._place_and_resolve_fill(client, place_call, symbol, base_asset, quote_asset, label)

    @staticmethod
    def _new_stop_client_algo_id() -> str:
        """Delegação ao executor (Lote 8)."""
        return OrderExecutor._new_stop_client_algo_id()

    def _find_created_stop(self, client, symbol: str, client_algo_id: str) -> dict | None:
        """Delegação ao executor (Lote 8)."""
        return self.executor._find_created_stop(client, symbol, client_algo_id)

    def _place_stop_market_with_retry(self, client, symbol: str, side: str, stop_price: float, attempts: int = 2) -> dict:
        """Delegação ao executor (Lote 8)."""
        return self.executor._place_stop_market_with_retry(client, symbol, side, stop_price, attempts)

    def _cancel_own_futures_stop(self, client, position: Position) -> tuple[bool, str]:
        """Delegação ao executor (Lote 8)."""
        return self.executor._cancel_own_futures_stop(client, position)

    def _replace_futures_stop(self, settings, position: Position, new_stop: float) -> tuple[bool, str, float, str]:
        """Delegação ao executor (Lote 8)."""
        return self.executor._replace_futures_stop(settings, position, new_stop)

    def _record_unprotected_futures_position(self, settings, strategy_id: str, symbol: str, side: str, fill: dict, remaining_qty: float, stop_price: float, reserved_margin: float, label: str) -> ExecutionResult:
        """Delegação ao executor (Lote 8)."""
        return self.executor._record_unprotected_futures_position(settings, strategy_id, symbol, side, fill, remaining_qty, stop_price, reserved_margin, label)


    def _record_reconcile_event(self, description: str) -> None:
        """Registra a correção/divergência em app_events (visível no app).

        Usa o Database._event já existente, sem mudar o schema. Uma falha
        ao registrar nunca quebra a reconciliação: só vira warning no log.
        """
        try:
            with self.db.connection() as connection:
                Database._event(connection, "Reconciliação", description)
        except Exception as exc:  # pragma: no cover - falha de escrita
            self.logger.warning(
                "Falha ao registrar evento de reconciliação: %s", exc
            )

    def _reconcile_alert(self, summary: dict, message: str) -> None:
        """Alerta de reconciliação: log + resumo + registro em app_events."""
        self.logger.warning(message)
        summary["alerts"].append(message)
        self._record_reconcile_event(message)

    def _create_external_position(self, position: Position) -> int:
        """Cria a posição externa e preserva o opened_at vindo da Binance.

        Database.create_position ignora o opened_at informado e grava o
        instante atual; o ajuste via update_position devolve o timestamp
        da Binance (updateTime / último fill), que é o fato conhecido.
        """
        position_id = self.db.create_position(position)
        if position.opened_at:
            stored = self.db.get_position(position_id)
            if stored is not None and stored.opened_at != position.opened_at:
                self.db.update_position(
                    Position(**{**stored.__dict__, "opened_at": position.opened_at})
                )
        return position_id

    def reconcile_futures_positions(self) -> dict:
        """Reconcilia posições locais Futures com a Binance (NF2).

        A Binance é a fonte da verdade:
        - Binance sem posição e local aberta: fecha a posição local SEM
          enviar ordem (com o preço de marcação), para não ficar "aberta
          para sempre" depois de um stop disparado ou fechamento manual.
        - Posição na Binance sem registro local: IMPORTA como posição
          externa (strategy_id="binance", entryPrice real da Binance) e
          reserva a margem correspondente.
        - Saldo: compara o saldo livre da Binance com a carteira local;
          divergência acima de 1% ou 10 USDT (o maior) vira alerta +
          evento — a carteira local NUNCA é sobrescrita aqui.
        - Stops: stop aberto na Binance com id diferente do local é
          adotado (vale a Binance); posição sem stop válido na Binance
          vira alerta de posição desprotegida.
        - Divergência de lado/quantidade ou stop órfão: só alerta — NUNCA
          opera automaticamente sobre ela.
        - O P&L realizado da posição fechada pela reconciliação NÃO é
          apurado (o preço exato de saída é desconhecido; só há o mark).
        - Toda correção/divergência gera um registro em app_events, além
          do log. O resumo inclui as novas ações (imported_external,
          balance_alerts, stops_updated).
        """
        summary: dict = {
            "product": "usdm_futures",
            "checked_symbols": [],
            "closed_locally": [],
            "alerts": [],
            "imported_external": [],
            "unprotected_imported": [],
            "balance_alerts": [],
            "stops_updated": [],
            "orphan_stops_cancelled": [],
            "orphan_stops_pending": [],
        }
        try:
            settings = self.db.load_settings()
        except Exception:
            return {**summary, "error": "não foi possível ler as settings"}
        if settings.execution_mode != "demo":
            return {**summary, "skipped": True, "reason": "modo diferente de Futures Demo"}
        try:
            client = self._build_futures_client(settings)
        except Exception as exc:
            return {**summary, "error": f"falha ao preparar cliente Futures: {exc}"}
        if not client.is_configured():
            return {**summary, "skipped": True, "reason": "cliente Futures não configurado"}

        open_positions = self.db.get_open_positions()
        # Símbolos locais + os configurados: sem posição local não há
        # símbolo para varrer, e sem um endpoint de "todas as posições"
        # a reconciliação só consegue descobrir posição externa nos
        # símbolos da lista configurada (Lote 10 — Multi-moedas).
        # Símbolos fora disso continuam sem importação.
        symbols = sorted({p.symbol for p in open_positions} | set(settings.symbols or ["BTCUSDT"]))
        for symbol in symbols:
            summary["checked_symbols"].append(symbol)
            try:
                result = client.get_position(symbol)
            except Exception as exc:
                message = f"Reconciliação Futures {symbol}: falha ao consultar posição: {exc}"
                self._reconcile_alert(summary, message)
                continue
            if not result.get("success"):
                message = (
                    f"Reconciliação Futures {symbol}: não foi possível consultar "
                    f"a posição ({result.get('message')})"
                )
                self._reconcile_alert(summary, message)
                continue
            data = result.get("data") or {}
            try:
                amount = float(data.get("positionAmt", 0) or 0)
            except (TypeError, ValueError):
                amount = 0.0
            try:
                mark_price = to_money(data.get("markPrice") or 0) or None
            except (TypeError, ValueError):
                mark_price = None
            local = [p for p in open_positions if p.symbol == symbol]
            if amount == 0:
                for position in local:
                    self._close_local_position_as_gone(position, mark_price, summary)
                continue
            binance_side = "long" if amount > 0 else "short"
            for position in local:
                if position.side != binance_side:
                    message = (
                        f"Divergência Futures {symbol}: posição local "
                        f"#{position.id} é {position.side} e a Binance tem "
                        f"{binance_side}; nenhuma ordem enviada."
                    )
                    self._reconcile_alert(summary, message)
                elif abs(abs(amount) - position.quantity) > max(
                    1e-9, position.quantity * 0.001
                ):
                    message = (
                        f"Divergência de quantidade Futures {symbol}: local "
                        f"{position.quantity} x Binance {abs(amount)}; nenhuma "
                        "ordem enviada."
                    )
                    self._reconcile_alert(summary, message)
            stops_known = True
            stop_by_id: dict[str, dict] = {}
            try:
                stops = client.get_open_algo_orders(symbol)
            except Exception as exc:
                stops_known = False
                self.logger.warning(
                    f"Reconciliação Futures {symbol}: falha ao consultar stops: {exc}"
                )
                stops = {"success": False}
            if not stops.get("success"):
                if stops_known:
                    stops_known = False
                    self.logger.warning(
                        f"Reconciliação Futures {symbol}: não foi possível consultar "
                        f"os stops abertos ({stops.get('message')})"
                    )
            else:
                for order in stops.get("orders") or []:
                    algo_id = str(order.get("algoId") or order.get("orderId") or "")
                    if algo_id:
                        stop_by_id[algo_id] = order
            if local:
                if stops_known:
                    self._reconcile_futures_stops(
                        symbol, local, stop_by_id, summary, client
                    )
            else:
                claimed_stop = self._import_external_futures_position(
                    symbol, data, mark_price, stop_by_id, summary
                )
                claimed = {claimed_stop} if claimed_stop else set()
                for algo_id in sorted(set(stop_by_id) - claimed):
                    message = (
                        f"Stop Futures {algo_id} aberto na Binance para {symbol} sem "
                        "registro local; nenhuma ação automática."
                    )
                    self._reconcile_alert(summary, message)
        self._reconcile_futures_balance(client, summary)
        return summary

    def _reconcile_futures_stops(
        self,
        symbol: str,
        local: list[Position],
        stop_by_id: dict[str, dict],
        summary: dict,
        client=None,
    ) -> None:
        """Confere/adota os stops Futures da Binance para as posições locais.

        - Stop local presente entre os stops abertos: confirmado, nada a
          fazer.
        - Uma única posição local e um único stop aberto no símbolo: o
          stop só pode ser dela (One-way + closePosition=true); o id
          local é atualizado para o da Binance e a adoção é registrada.
        - Stop local ausente dos stops abertos: alerta (pode ter disparado
          ou sido cancelado) + alerta de posição desprotegida.
        - Stop órfão (S2.3): mais de um stop aberto e um deles é o stop
          local válido — os outros são cancelados (mantém-se o que
          corresponde ao exchange_stop_id local) e o cancelamento fica
          registrado em app_events. Sem stop local válido entre os
          abertos, não dá para saber qual é o órfão: só alerta, nunca
          cancela. Se o cancelamento falhar, o órfão fica pendente
          (summary + evento) e nenhum novo stop é criado para o símbolo
          até resolver — a reconciliação nunca cria stops.
        """
        open_stop_ids = set(stop_by_id)
        effective_stop = {p.id: p.exchange_stop_id for p in local}
        claimed = {
            p.exchange_stop_id
            for p in local
            if p.exchange_stop_id in open_stop_ids
        }
        if len(local) == 1 and len(open_stop_ids) == 1:
            position = local[0]
            only_id = next(iter(open_stop_ids))
            if only_id not in claimed:
                old_id = position.exchange_stop_id
                new_stop_price = position.stop_price
                adopted_price = ZERO
                if new_stop_price <= 0:
                    # Posição sem stop local (ex.: importada sem stop):
                    # adota o trigger do stop da Binance como stop
                    # local, para a posição voltar a ser protegida e as
                    # entradas serem liberadas (S2.6).
                    order = stop_by_id[only_id]
                    try:
                        adopted_price = (
                            to_money(
                                order.get("triggerPrice")
                                or order.get("stopPrice")
                                or 0
                            )
                            or ZERO
                        )
                    except (TypeError, ValueError):
                        adopted_price = ZERO
                    if adopted_price > 0:
                        new_stop_price = adopted_price
                updated = Position(
                    **{
                        **position.__dict__,
                        "exchange_stop_id": only_id,
                        "stop_price": new_stop_price,
                    }
                )
                self.db.update_position(updated)
                effective_stop[position.id] = only_id
                claimed.add(only_id)
                message = (
                    f"Stop Futures {only_id} da Binance adotado para a posição "
                    f"local #{position.id} ({symbol}); id anterior: "
                    f"{old_id or 'sem registro'}."
                    + (
                        f" Stop local adotado @ {new_stop_price:.2f}."
                        if adopted_price > 0
                        else ""
                    )
                )
                self.logger.warning(message)
                summary["stops_updated"].append(
                    {
                        "position_id": position.id,
                        "symbol": symbol,
                        "old_stop_id": old_id,
                        "stop_id": only_id,
                    }
                )
                self._record_reconcile_event(message)
        owned_ids = {
            value for value in effective_stop.values() if value
        } & open_stop_ids
        cancel_algo_order = getattr(client, "cancel_algo_order", None)
        for algo_id in sorted(
            open_stop_ids - {value for value in effective_stop.values() if value}
        ):
            if owned_ids and cancel_algo_order is not None:
                # Tentativa de cancelamento (sucesso ou pendência ficam
                # registrados em summary + app_events); não soma o alerta
                # genérico de "nenhuma ação automática".
                self._cancel_orphan_stop(
                    cancel_algo_order, symbol, algo_id, summary
                )
                continue
            message = (
                f"Stop Futures {algo_id} aberto na Binance para {symbol} sem "
                "registro local; nenhuma ação automática."
            )
            self._reconcile_alert(summary, message)
        for position in local:
            stop_id = effective_stop[position.id]
            if stop_id and stop_id not in open_stop_ids:
                message = (
                    f"Stop local {stop_id} da posição "
                    f"#{position.id} ({symbol}) não está entre os stops "
                    "abertos na Binance; pode ter disparado ou sido cancelado."
                )
                self._reconcile_alert(summary, message)
            if not stop_id or stop_id not in open_stop_ids:
                message = (
                    f"Posição Futures #{position.id} ({symbol} "
                    f"{position.side}) está DESPROTEGIDA: nenhum stop válido "
                    "na Binance; nenhuma ordem enviada."
                )
                self._reconcile_alert(summary, message)

    def _cancel_orphan_stop(
        self, cancel_algo_order, symbol: str, algo_id: str, summary: dict
    ) -> bool:
        """Cancela um stop órfão e registra o resultado (S2.3).

        Retorna True se o cancelamento foi confirmado. Se falhar, o
        órfão fica em ``orphan_stops_pending`` com evento visível: nenhum
        novo stop é criado para o símbolo até resolver, e a próxima
        reconciliação tenta cancelar de novo.
        """
        try:
            result = cancel_algo_order(symbol, algo_id)
        except Exception as exc:
            result = {"success": False, "message": str(exc)}
        if isinstance(result, dict) and result.get("success"):
            message = (
                f"Stop órfão Futures {algo_id} ({symbol}) cancelado na "
                "reconciliação; o stop da posição local foi mantido."
            )
            self.logger.warning(message)
            summary.setdefault("orphan_stops_cancelled", []).append(
                {"symbol": symbol, "stop_id": algo_id}
            )
            self._record_reconcile_event(message)
            return True
        detail = ""
        if isinstance(result, dict) and result.get("message"):
            detail = f" ({result['message']})"
        message = (
            f"Stop órfão Futures {algo_id} ({symbol}) NÃO pôde ser "
            f"cancelado{detail}; nenhum novo stop será criado para o "
            "símbolo até resolver. Verifique manualmente na Binance."
        )
        self.logger.error(message)
        summary.setdefault("orphan_stops_pending", []).append(
            {"symbol": symbol, "stop_id": algo_id}
        )
        self._record_reconcile_event(message)
        return False

    def _import_external_futures_position(
        self,
        symbol: str,
        data: dict,
        mark_price: float | None,
        stop_by_id: dict[str, dict],
        summary: dict,
    ) -> str:
        """Importa posição Futures que só existe na Binance.

        Fato, não plano: strategy_id="binance", lado/quantidade/preço de
        entrada vindos de get_position (entryPrice real; updateTime vira o
        opened_at — é a última atualização da posição na Binance, pois a
        abertura exata não vem na resposta). O stop é o trigger do único
        stop aberto no símbolo, se houver exatamente um; com vários stops
        sem vínculo claro, nenhum é adotado. A margem correspondente
        (nocional + taxa estimada 0, sem taxa conhecida) é reservada; se o
        saldo local não cobre, a posição fica importada mesmo assim e só
        registra o alerta. Retorna o id do stop adotado ("" se nenhum).
        """
        try:
            amount = float(data.get("positionAmt", 0) or 0)
        except (TypeError, ValueError):
            return ""
        quantity = abs(amount)
        if quantity <= 0:
            return ""
        side = "long" if amount > 0 else "short"
        try:
            entry_price = to_money(data.get("entryPrice") or 0) or ZERO
        except (TypeError, ValueError):
            entry_price = ZERO
        entry_estimated = False
        if entry_price <= 0:
            # A Binance sempre informa entryPrice para posição aberta; sem
            # ele, usa o mark como estimativa e marca como estimado.
            entry_price = mark_price or 0.0
            entry_estimated = True
        if entry_price <= 0:
            message = (
                f"Reconciliação Futures {symbol}: posição de {quantity} na "
                "Binance sem preço de entrada nem mark; importação adiada."
            )
            self._reconcile_alert(summary, message)
            return ""
        stop_id = ""
        stop_price = ZERO
        if len(stop_by_id) == 1:
            order = next(iter(stop_by_id.values()))
            stop_id = str(order.get("algoId") or order.get("orderId") or "")
            try:
                stop_price = (
                    to_money(order.get("triggerPrice") or order.get("stopPrice") or 0)
                    or ZERO
                )
            except (TypeError, ValueError):
                stop_price = ZERO
        elif stop_by_id:
            message = (
                f"Reconciliação Futures {symbol}: {len(stop_by_id)} stops "
                "abertos na Binance sem vínculo claro com a posição externa; "
                "nenhum stop adotado."
            )
            self._reconcile_alert(summary, message)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        opened_at = self._order_time(data.get("updateTime")) or now
        current_price = mark_price or entry_price
        notional = to_money(quantity) * entry_price
        position = Position(
            id=0,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            avg_entry_price=entry_price,
            current_price=current_price,
            stop_price=stop_price,
            strategy_id="binance",
            status="open",
            opened_at=opened_at,
            closed_at="",
            realized_pnl=0.0,
            fees_paid=0.0,
            exchange_stop_id=stop_id,
        )
        try:
            position_id = self._create_external_position(position)
        except Exception as exc:
            message = (
                f"Reconciliação Futures {symbol}: não foi possível importar a "
                f"posição externa da Binance: {exc}"
            )
            self._reconcile_alert(summary, message)
            return ""
        position = Position(**{**position.__dict__, "id": position_id})
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy" if side == "long" else "sell",
            quantity=quantity,
            price=entry_price,
            fee=ZERO,
            spread_cost=ZERO,
            slippage_cost=ZERO,
            total_cost=ZERO,
            is_entry=True,
            executed_at=opened_at,
            strategy_id="binance",
            cost_breakdown={
                "mode": "futures_demo",
                "source": "binance",
                "external": True,
                "entry_price_source": (
                    "mark_price_estimate" if entry_estimated else "binance"
                ),
                "stop_id": stop_id,
            },
            exchange_order_id="",
        )
        self.db.create_trade(trade)
        margin_note = ""
        try:
            self.wallet_manager.reserve_margin(notional)
        except ValueError as exc:
            margin_note = (
                f" Margem de {notional:.2f} USDT NÃO pôde ser reservada "
                f"localmente ({exc})."
            )
            self.logger.warning(
                f"Reconciliação Futures {symbol}: {margin_note.strip()}"
            )
        message = (
            f"Posição externa Futures importada da Binance: {side} {quantity} "
            f"{symbol} @ {entry_price:.2f} USDT"
            + (
                " (preço de entrada ESTIMADO a partir do mark)"
                if entry_estimated
                else ""
            )
            + (
                f", stop {stop_id} @ {stop_price:.2f}"
                if stop_id
                else ", sem stop na Binance"
            )
            + f"; margem reservada {notional:.2f} USDT.{margin_note} "
            "Nenhuma ordem enviada."
        )
        # S2.6 — decisão: NÃO criar stop automático para a posição
        # importada. O motor não tem ATR nem preço de referência neste
        # ponto para calcular o stop do robô (2x ATR), e inventar uma
        # distância fixa seria um parâmetro novo de estratégia — fora
        # deste lote — que poderia fechar a posição manual do usuário no
        # primeiro repique. Em vez disso a posição fica marcada como
        # desprotegida (stop 0.0, visível como SEM STOP na tela), o fato
        # é registrado com destaque (log de erro + evento) e as novas
        # entradas no símbolo ficam bloqueadas até o usuário resolver
        # (fechar a posição na Binance ou criar um stop para ela por lá).
        unprotected = not stop_id
        if unprotected:
            message += (
                f" ATENÇÃO: posição SEM STOP — novas entradas em {symbol} "
                "estão BLOQUEADAS até você fechar esta posição na Binance "
                "ou criar um stop para ela por lá; a próxima reconciliação "
                "libera as entradas."
            )
            self.logger.error(message)
        else:
            self.logger.warning(message)
        summary["imported_external"].append(
            {
                "position_id": position_id,
                "symbol": symbol,
                "side": side,
                "quantity": quantity,
                "entry_price": entry_price,
                "estimated_entry": entry_estimated,
                "stop_id": stop_id,
                "stop_price": stop_price,
                "margin_reserved": notional,
            }
        )
        if unprotected:
            summary["unprotected_imported"].append(
                {
                    "position_id": position_id,
                    "symbol": symbol,
                    "side": side,
                    "quantity": quantity,
                    "entry_price": entry_price,
                }
            )
        self._record_reconcile_event(message)
        return stop_id

    def _reconcile_futures_balance(self, client, summary: dict) -> None:
        """Compara o saldo livre Futures da Binance com a carteira local.

        Divergência acima de 1% (do maior dos dois saldos) ou 10 USDT, o
        que for maior, vira alerta + evento. A carteira local NÃO é
        sobrescrita: ela é a contabilidade; o saldo da Binance é a verdade
        exibida. Clientes sem get_free_balance (fakes antigos) pulam a
        checagem em silêncio.
        """
        get_free_balance = getattr(client, "get_free_balance", None)
        if get_free_balance is None:
            return
        try:
            result = get_free_balance("USDT")
        except Exception as exc:
            self.logger.warning(
                f"Reconciliação Futures: falha ao consultar saldo livre: {exc}"
            )
            return
        if not result.get("success"):
            self.logger.warning(
                "Reconciliação Futures: não foi possível consultar o saldo "
                f"livre ({result.get('message')})"
            )
            return
        try:
            binance_free = to_money((result.get("data") or {}).get("free", 0) or 0)
        except (TypeError, ValueError):
            return
        local_available = self.db.load_wallet().available_balance
        threshold = max(Decimal("0.01") * max(local_available, binance_free), Decimal("10"))
        difference = abs(binance_free - local_available)
        if difference <= threshold:
            return
        message = (
            f"Divergência de saldo Futures: Binance livre {binance_free:.2f} "
            f"USDT x carteira local disponível {local_available:.2f} USDT "
            f"(diferença {difference:.2f} USDT, tolerância {threshold:.2f} "
            "USDT). A carteira local NÃO foi alterada; o saldo da Binance "
            "é a verdade exibida."
        )
        self.logger.warning(message)
        summary["balance_alerts"].append(
            {
                "binance_free": binance_free,
                "local_available": local_available,
                "difference": difference,
                "threshold": threshold,
            }
        )
        self._record_reconcile_event(message)

    def _close_local_position_as_gone(
        self, position: Position, mark_price: float | None, summary: dict
    ) -> None:
        """Fecha localmente uma posição que a Binance não tem mais (NF2)."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        mark = mark_price or position.current_price
        updated = Position(
            **{
                **position.__dict__,
                "quantity": 0.0,
                "current_price": mark,
                "status": "closed",
                "closed_at": now,
            }
        )
        self.db.update_position(updated)
        # Devolve a margem reservada na abertura com a MESMA fórmula dos
        # fechamentos (C4): nocional da quantidade restante + taxa de
        # entrada proporcional a ela. Nunca position.fees_paid: ele inclui
        # taxas de saída de fechamentos parciais, e devolvê-las reembolsaria
        # taxas. O realizado fica inalterado porque o preço exato de saída
        # é desconhecido.
        margin = to_money(position.quantity) * position.avg_entry_price + self._entry_fee_share(
            position, position.quantity
        )
        try:
            self.wallet_manager.release_margin(margin, 0.0)
        except Exception as exc:
            self.logger.warning(
                f"Reconciliação {position.symbol}: falha ao devolver margem da "
                f"posição #{position.id}: {exc}"
            )
        message = (
            f"Posição local #{position.id} ({position.symbol} {position.side}) "
            "fechada pela reconciliação: a Binance não tem mais posição "
            f"(mark {mark}); nenhuma ordem enviada; P&L realizado não apurado."
        )
        self.logger.warning(message)
        summary["closed_locally"].append(
            {
                "position_id": position.id,
                "symbol": position.symbol,
                "mark_price": mark,
                "margin_released": margin,
            }
        )
        self._record_reconcile_event(message)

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
        Executa uma compra simulada ou envia uma compra à conta de teste ativa.

        - Sem posição aberta: abre LONG (passa pelo porteiro de risco).
        - Com posição SHORT aberta: fecha (total ou parcial) o SHORT
          (fechamento nunca passa pelo porteiro).

        Orquestração (Lote 8): valida, consulta o porteiro e delega o
        envio ao executor. Não envia ordem diretamente.
        """
        if price <= 0:
            return ExecutionResult(False, "Preço de referência deve ser positivo.")

        # Lote 10 — Multi-moedas: a posição é por (estratégia, moeda) —
        # um long aberto em BTC não impede um long em ETH.
        position = self.db.get_open_position(strategy_id, symbol)
        if position and position.side == "long":
            return ExecutionResult(False, "Já existe posição long aberta para esta estratégia.")
        if position is None and stop_price <= 0:
            return ExecutionResult(
                False,
                "Operação recusada: toda entrada precisa de stop loss.",
            )
        if position is None and stop_price >= price:
            return ExecutionResult(
                False,
                "Operação recusada: em uma entrada long, o stop precisa ficar abaixo do preço.",
            )

        settings = self.db.load_settings()
        # Trava do porteiro: só bloqueia ABERTURA (position is None).
        # Fechar um short aberto nunca passa por aqui.
        if position is None:
            blocked = self._gate_entry(symbol, settings)
            if blocked is not None:
                return blocked
        if position and position.side == "short":
            return self.executor.close_position(
                settings,
                position,
                price,
                quantity=quantity,
                close_position=quantity is None,
                usdt_amount=usdt_amount,
                is_maker=is_maker,
            )
        return self.executor.open_long(
            settings,
            strategy_id,
            symbol,
            price,
            quantity=quantity,
            usdt_amount=usdt_amount,
            stop_price=stop_price,
            is_maker=is_maker,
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
        Executa uma venda simulada ou envia uma venda à conta Futures de teste.

        - Com posição LONG aberta: fecha (total ou parcial) o LONG
          (fechamento nunca passa pelo porteiro).
        - Sem posição aberta: abre SHORT (passa pelo porteiro de risco).

        Orquestração (Lote 8): valida, consulta o porteiro e delega o
        envio ao executor. Não envia ordem diretamente.
        """
        settings = self.db.load_settings()
        # Lote 10 — Multi-moedas: a posição é por (estratégia, moeda).
        position = self.db.get_open_position(strategy_id, symbol)
        if position and position.side == "long":
            return self.executor.close_position(
                settings,
                position,
                price,
                quantity=quantity,
                close_position=close_position,
                is_maker=is_maker,
            )
        if position and position.side == "short":
            return ExecutionResult(False, "Já existe posição short aberta para esta estratégia.")
        if settings.execution_mode != "demo":
            if stop_price <= 0:
                return ExecutionResult(
                    False,
                    "Operação recusada: toda entrada precisa de stop loss.",
                )
            if stop_price <= price:
                return ExecutionResult(
                    False,
                    "Operação recusada: em uma entrada short, o stop precisa ficar acima do preço.",
                )
        # Trava do porteiro: só bloqueia a ABERTURA de short. Fechar um
        # long aberto (acima) nunca passa por aqui.
        blocked = self._gate_entry(symbol, settings)
        if blocked is not None:
            return blocked
        return self.executor.open_short(
            settings,
            strategy_id,
            symbol,
            price,
            quantity=quantity,
            stop_price=stop_price,
            is_maker=is_maker,
        )

    def execute_decision(self, strategy_id: str, symbol: str, signal) -> ExecutionResult:
        """Executa a decisão de uma estratégia (o motor orquestra — Lote 8).

        A estratégia só decide (``Signal`` com tipo, preço, quantidade e
        stop); quem executa é o motor: a entrada passa pelo porteiro de
        risco e vai ao executor; o fechamento vai direto ao executor.
        Sinais NONE/UPDATE_STOP não executam nada. O CLOSE (Lote 9)
        fecha a posição pelo executor e, quando o sinal traz a entrada
        da inversão, abre a posição contrária — essa nova entrada passa
        pelo porteiro normalmente e pode ser travada pela regra do dia.
        """
        # Import local: strategy.py importa este módulo (ExecutionEngine).
        from cryptobot_lab.core.strategy import SignalType

        if signal.type is SignalType.BUY:
            return self.execute_buy(
                strategy_id,
                symbol,
                signal.price,
                signal.quantity or None,
                stop_price=signal.stop_price,
            )
        if signal.type is SignalType.SELL:
            return self.execute_sell(
                strategy_id,
                symbol,
                signal.price,
                signal.quantity or None,
                stop_price=signal.stop_price,
            )
        if signal.type is SignalType.CLOSE:
            # Fechar é redução: o porteiro sempre libera
            # (``authorize_close``); a regra do dia nunca trava um
            # fechamento. Só a NOVA entrada da inversão, abaixo, passa
            # pelo porteiro normalmente e pode ser travada.
            self.risk_gate.authorize_close()
            # Lote 10 — Multi-moedas: fecha a posição DESTA moeda.
            position = self.db.get_open_position(strategy_id, symbol)
            if position is None:
                return ExecutionResult(False, "Sem posição aberta para fechar.")
            if position.side == "long":
                close_result = self.execute_sell(
                    strategy_id, symbol, signal.price, close_position=True
                )
            else:
                close_result = self.execute_buy(
                    strategy_id, symbol, signal.price, quantity=position.quantity
                )
            if not close_result.success:
                return close_result
            # Inversão (Lote 9): a estratégia decidiu a virada e mandou
            # a entrada contrária junto no sinal. Sem ela, fecha só.
            metadata = signal.metadata or {}
            reverse_side = metadata.get("reverse_side")
            reverse_qty = metadata.get("reverse_quantity") or 0.0
            reverse_stop = metadata.get("reverse_stop_price") or 0.0
            if reverse_side not in ("long", "short") or reverse_qty <= 0:
                return close_result
            if reverse_side == "long":
                entry_result = self.execute_buy(
                    strategy_id,
                    symbol,
                    signal.price,
                    reverse_qty,
                    stop_price=reverse_stop,
                )
            else:
                entry_result = self.execute_sell(
                    strategy_id,
                    symbol,
                    signal.price,
                    reverse_qty,
                    stop_price=reverse_stop,
                )
            if entry_result.success:
                return ExecutionResult(
                    True,
                    f"{close_result.message} | Inversão: {entry_result.message}",
                    position=entry_result.position,
                    trade=entry_result.trade,
                    wallet=entry_result.wallet,
                    cost_breakdown=entry_result.cost_breakdown,
                )
            return ExecutionResult(
                True,
                f"{close_result.message} | Inversão travada: {entry_result.message}",
                position=close_result.position,
                trade=close_result.trade,
                wallet=close_result.wallet,
                cost_breakdown=close_result.cost_breakdown,
            )
        return ExecutionResult(False, "Sinal sem execução (NONE/UPDATE_STOP).")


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

    def update_position_price(self, strategy_id: str, current_price: float, symbol: str | None = None) -> Position | None:
        """Atualiza preço atual da posição e P&L não realizado.

        ``symbol`` (Lote 10 — Multi-moedas) limita a busca à posição
        desta moeda; sem ele, vale a posição aberta da estratégia
        (comportamento antigo, de quando só havia BTC).

        Só escreve no banco quando o preço mudou: com o preço igual ao
        já gravado, a posição e o P&L não realizado guardados já são
        exatamente os que seriam escritos — pular a escrita não perde
        nada, nem numa queda (o valor no banco já é o valor novo).
        """
        position = self.db.get_open_position(strategy_id, symbol)
        if not position:
            return None
        if float(position.current_price) == float(current_price):
            return position

        updated = Position(
            **{**position.__dict__, "current_price": current_price}
        )
        self.db.update_position(updated)

        # A carteira armazena o agregado de todas as posições, não apenas a
        # última que recebeu atualização de preço.
        open_positions = self.db.get_open_positions()
        unrealized = sum(
            self.wallet_manager._unrealized_for(
                item, item.current_price or item.avg_entry_price
            )
            for item in open_positions
        )
        self.wallet_manager.update_unrealized_pnl(unrealized)

        return updated

    def update_trailing_stop(self, strategy_id: str, new_stop: float, symbol: str | None = None) -> Position | None:
        """Atualiza trailing stop (só avança a favor da posição).

        ``symbol`` (Lote 10 — Multi-moedas) limita a busca à posição
        desta moeda; sem ele, vale a posição aberta da estratégia
        (comportamento antigo, de quando só havia BTC).
        """
        position = self.db.get_open_position(strategy_id, symbol)
        if not position:
            return None

        if position.side == "long":
            if new_stop <= position.stop_price:
                return position
        elif new_stop >= position.stop_price:
            return position

        new_stop_id = position.exchange_stop_id
        try:
            settings = self.db.load_settings()
        except Exception:
            settings = None
        if settings is not None and settings.execution_mode == "demo":
            ok, error, new_stop, new_stop_id = self._replace_futures_stop(
                settings, position, new_stop
            )
            if not ok:
                self.logger.error(
                    f"Trailing stop não sincronizado na Futures: {error}. "
                    "O stop local continua valendo."
                )
                return position

        updated = Position(
            **{
                **position.__dict__,
                "stop_price": new_stop,
                "exchange_stop_id": new_stop_id,
            }
        )
        self.db.update_position(updated)
        return updated
