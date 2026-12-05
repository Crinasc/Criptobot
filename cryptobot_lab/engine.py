"""Carteira simulada e motor de execução de operações."""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from cryptobot_lab.cost_calculator import CostCalculator, CostBreakdown
from cryptobot_lab.daily_loss import daily_loss_status
from cryptobot_lab.database import Database, Position, Trade, SimulatedWallet as DBWallet


@dataclass(frozen=True)
class ExecutionResult:
    """Resultado de uma tentativa de execução."""
    success: bool
    message: str
    position: Position | None = None
    trade: Trade | None = None
    wallet: DBWallet | None = None
    cost_breakdown: CostBreakdown | None = None


def _trade_cost(trade: Trade) -> float:
    """Custo total da execução, com compatibilidade para registros antigos."""
    return float(trade.total_cost or trade.fee or 0.0)


def remaining_entry_cost(position: Position, trades: list[Trade]) -> float:
    """Custo de entrada ainda atribuível à quantidade que permanece aberta."""
    entries = [trade for trade in trades if trade.is_entry]
    entry_quantity = sum(float(trade.quantity) for trade in entries)
    if entry_quantity > 0:
        entry_cost = sum(_trade_cost(trade) for trade in entries)
        return entry_cost * min(1.0, max(0.0, position.quantity) / entry_quantity)

    # Compatibilidade com posições legadas que não têm trade de entrada.
    closed_costs = sum(_trade_cost(trade) for trade in trades if not trade.is_entry)
    return max(0.0, float(position.fees_paid) - closed_costs)


class SimulatedWalletManager:
    """Gerencia a carteira simulada (saldo, posições, P&L)."""

    def __init__(self, database: Database):
        self.db = database
        self.logger = logging.getLogger("cryptobot_lab.engine")

    def get_wallet(self) -> DBWallet:
        return self.db.load_wallet()

    def set_initial_capital(self, capital: float) -> DBWallet:
        """Define capital inicial e reseta carteira."""
        if capital <= 0:
            raise ValueError("Capital inicial deve ser positivo.")
        return self.db.reset_wallet(capital)

    def _unrealized_for(self, position: Position, mark: float) -> float:
        """P&L flutuante líquido, descontando só custos da parte ainda aberta."""
        if position.quantity <= 0:
            return 0.0
        if position.side == "long":
            pnl = (mark - position.avg_entry_price) * position.quantity
        else:
            pnl = (position.avg_entry_price - mark) * position.quantity
        trades = self.db.get_trades_for_position(position.id)
        return pnl - remaining_entry_cost(position, trades)

    def update_equity(self, current_prices: dict[str, float] | float) -> DBWallet:
        """Atualiza patrimônio total com base nas posições abertas."""
        wallet = self.db.load_wallet()
        positions = [p for p in self.db.get_all_positions() if p.status == "open"]

        unrealized = sum(
            self._unrealized_for(
                position,
                (
                    current_prices.get(position.symbol, position.current_price)
                    if isinstance(current_prices, dict)
                    else (
                        current_prices
                        if position.symbol == "BTCUSDT"
                        else position.current_price
                    )
                ),
            )
            for position in positions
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
        if margin > wallet.invested_capital + 1e-6:
            # NF19: o clamp abaixo descartaria o excedente em silêncio.
            # Devolver mais margem do que foi investido indica erro de
            # contabilidade no fechamento; registra antes de clampar.
            self.logger.warning(
                "Margem a devolver (%.2f) excede o investido (%.2f); "
                "o excedente será descartado pelo clamp.",
                margin,
                wallet.invested_capital,
            )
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
        self.db.save_wallet(updated, record_event=False)
        return updated


class ExecutionEngine:
    """Motor de execução simulada e de ordens na Binance Demo/Testnet."""

    def __init__(
        self,
        database: Database,
        cost_calculator_factory: Callable[[str], CostCalculator | None] | None = None,
        demo_client_factory: Callable[[Any], Any] | None = None,
        futures_client_factory: Callable[[Any], Any] | None = None,
    ):
        self.db = database
        self.wallet_manager = SimulatedWalletManager(database)
        self.cost_calculator_factory = cost_calculator_factory
        self.demo_client_factory = demo_client_factory
        self.futures_client_factory = futures_client_factory
        self.logger = logging.getLogger("cryptobot_lab.engine")

    @staticmethod
    def _environment_label(settings) -> str:
        return (
            "Binance Demo"
            if settings.binance_environment == "demo"
            else "Binance Testnet"
        )

    def _daily_loss_block(self, settings) -> ExecutionResult | None:
        """Bloqueio de NOVAS entradas quando o limite de perda do dia bateu.

        Retorna o ExecutionResult de falha (mensagem em pt-BR) ou None
        quando a entrada pode seguir. Só os caminhos de abertura chamam
        este método: fechamentos por stop/trailing/manual nunca passam por
        aqui. Se a checagem falhar por erro inesperado, registra warning e
        NÃO bloqueia (fail-open com log), para um erro de leitura não travar
        a operação.
        """
        try:
            status = daily_loss_status(self.db, settings)
        except Exception as exc:  # pragma: no cover - erro de leitura do banco
            self.logger.warning(
                "Não foi possível verificar o limite de perda do dia: %s", exc
            )
            return None
        if not status.hit:
            return None
        message = (
            "Limite de perda do dia atingido: perda de "
            f"{status.loss_today:.2f} USDT no dia (limite de {status.limit:.2f} USDT). "
            "Novas entradas bloqueadas até o fim do dia (UTC); posições abertas "
            "continuam protegidas pelo stop."
        )
        self.logger.warning("Nova entrada bloqueada: %s", message)
        return ExecutionResult(False, message)

    def _entry_fee_share(self, position: Position, quantity: float) -> float:
        """Parte dos custos de entrada que pertence à quantidade encerrada.

        Usa as taxas reais das ordens de compra gravadas para a posição. Sem
        isso, o P&L realizado da posição ficava maior que o P&L da corretora.
        """
        if quantity <= 0:
            return 0.0
        try:
            entry_trades = [
                trade
                for trade in self.db.get_trades_for_position(position.id)
                if trade.is_entry
            ]
        except Exception:
            entry_trades = []
        entry_costs = sum(_trade_cost(trade) for trade in entry_trades)
        # A fração usa a quantidade TOTAL comprada, não a quantidade restante:
        # em fechamentos parciais a taxa de entrada seria cobrada duas vezes.
        entry_quantity = sum(trade.quantity for trade in entry_trades)
        if entry_quantity <= 0:
            entry_quantity = position.quantity
        if entry_quantity <= 0 or entry_costs <= 0:
            return 0.0
        return entry_costs * min(1.0, quantity / entry_quantity)

    def _recalc_unrealized_pnl(self) -> float:
        """P&L não realizado agregado das posições ainda abertas (NF4).

        Após um fechamento parcial, o unrealized guardado na carteira fica
        defasado se for mantido como estava: ele ainda reflete a quantidade
        anterior ao fechamento. Recalcula a partir das posições restantes e
        do preço atual registrado de cada uma. Deve ser chamado depois de
        gravar a posição atualizada no banco.
        """
        open_positions = [
            item for item in self.db.get_all_positions() if item.status == "open"
        ]
        return sum(
            self.wallet_manager._unrealized_for(
                item, item.current_price or item.avg_entry_price
            )
            for item in open_positions
        )

    def _build_demo_client(self, settings):
        """Cria o cliente da Binance usado para enviar ordens reais na Demo."""
        if self.demo_client_factory is not None:
            return self.demo_client_factory(settings)
        from cryptobot_lab.binance_client import BinanceClient

        return BinanceClient(settings)

    def _build_futures_client(self, settings):
        """Cria o cliente USD-M Futures (Demo ou Testnet)."""
        if self.futures_client_factory is not None:
            return self.futures_client_factory(settings)
        from cryptobot_lab.futures_client import BinanceFuturesClient

        return BinanceFuturesClient(settings)

    @staticmethod
    def _round_price(price: float, tick_size: float) -> float:
        if tick_size <= 0:
            return price
        d = Decimal(str(price))
        tick = Decimal(str(tick_size))
        return float((d // tick) * tick)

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

    # ---------- idempotência e verificação de ordens (C3) ----------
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

    def _place_stop_market_with_retry(
        self, client, symbol: str, side: str, stop_price: float, attempts: int = 2
    ) -> dict:
        """Envia STOP_MARKET com uma retentativa (NF9)."""
        last: dict = {"success": False, "message": "stop não enviado"}
        for attempt in range(attempts):
            try:
                result = client.place_stop_market(symbol, side, stop_price)
            except Exception as exc:
                result = {"success": False, "message": str(exc)}
            if result.get("success"):
                return result
            last = result
            if attempt + 1 < attempts:
                self.logger.warning(
                    f"Envio do stop falhou ({result.get('message')}); retentando "
                    "uma vez."
                )
        return last

    def sync_wallet_from_demo(
        self,
        current_price: float,
        realized_delta: float = 0.0,
        prices: dict[str, float] | None = None,
    ):
        """
        Espelha o saldo em USDT da conta Demo na carteira local.

        O saldo disponível para novas compras passa a ser o saldo livre do
        ambiente de teste ativo,
        e o capital investido é o custo das posições abertas registradas no app.
        """
        try:
            settings = self.db.load_settings()
        except Exception:
            return None
        if settings.execution_mode != "demo":
            return None
        # O saldo Futures é contabilizado pela margem local; não espelhar o Spot.
        if settings.execution_product == "usdm_futures":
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
                self.db.save_wallet(wallet, record_event=False)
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
            self.db.save_wallet(wallet, record_event=False)
            return wallet
        except Exception as exc:
            self.logger.warning(f"Falha ao sincronizar carteira da Binance: {exc}")
            return None

    # ---------- reconciliação local x Binance (NF2) ----------
    # Posições externas ("Binance como fonte da verdade"):
    # uma posição que existe na Binance sem registro local é IMPORTADA com
    # strategy_id="binance" e cost_breakdown {"source": "binance",
    # "external": True}. Ela é um FATO vindo da corretora, não um plano
    # local: nenhuma estratégia a gerencia (não existe estratégia com id
    # "binance"), ela nunca herda stop nem motivo de entrada de estratégia,
    # e o stop registrado é só o que a Binance já tem aberto (ou 0.0, sem
    # stop, no Spot). O preço de entrada do Futures é o entryPrice real da
    # Binance; no Spot manual ele é ESTIMADO a partir do último fill de
    # compra e marcado como estimado no evento. A carteira local continua
    # sendo a contabilidade (nunca é sobrescrita pela reconciliação); o
    # saldo da Binance é comparado e divergências viram alerta + evento.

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
            "balance_alerts": [],
            "stops_updated": [],
        }
        try:
            settings = self.db.load_settings()
        except Exception:
            return {**summary, "error": "não foi possível ler as settings"}
        if (
            settings.execution_mode != "demo"
            or settings.execution_product != "usdm_futures"
        ):
            return {**summary, "skipped": True, "reason": "modo/produto diferente de Futures Demo"}
        try:
            client = self._build_futures_client(settings)
        except Exception as exc:
            return {**summary, "error": f"falha ao preparar cliente Futures: {exc}"}
        if not client.is_configured():
            return {**summary, "skipped": True, "reason": "cliente Futures não configurado"}

        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        # Símbolos locais + BTCUSDT: sem posição local não há símbolo para
        # varrer, e sem um endpoint de "todas as posições" a reconciliação
        # só consegue descobrir posição externa no símbolo do escopo do
        # MVP (BTC). Símbolos fora disso continuam sem importação.
        symbols = sorted({p.symbol for p in open_positions} | {"BTCUSDT"})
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
                mark_price = float(data.get("markPrice") or 0) or None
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
                    self._reconcile_futures_stops(symbol, local, stop_by_id, summary)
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
    ) -> None:
        """Confere/adota os stops Futures da Binance para as posições locais.

        - Stop local presente entre os stops abertos: confirmado, nada a
          fazer.
        - Uma única posição local e um único stop aberto no símbolo: o
          stop só pode ser dela (One-way + closePosition=true); o id
          local é atualizado para o da Binance e a adoção é registrada.
        - Stop local ausente dos stops abertos: alerta (pode ter disparado
          ou sido cancelado) + alerta de posição desprotegida.
        - Stop aberto sem registro local: só alerta, nunca opera.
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
                updated = Position(
                    **{**position.__dict__, "exchange_stop_id": only_id}
                )
                self.db.update_position(updated)
                effective_stop[position.id] = only_id
                claimed.add(only_id)
                message = (
                    f"Stop Futures {only_id} da Binance adotado para a posição "
                    f"local #{position.id} ({symbol}); id anterior: "
                    f"{old_id or 'sem registro'}."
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
        for algo_id in sorted(
            open_stop_ids - {value for value in effective_stop.values() if value}
        ):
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
            entry_price = float(data.get("entryPrice") or 0) or 0.0
        except (TypeError, ValueError):
            entry_price = 0.0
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
        stop_price = 0.0
        if len(stop_by_id) == 1:
            order = next(iter(stop_by_id.values()))
            stop_id = str(order.get("algoId") or order.get("orderId") or "")
            try:
                stop_price = (
                    float(order.get("triggerPrice") or order.get("stopPrice") or 0.0)
                    or 0.0
                )
            except (TypeError, ValueError):
                stop_price = 0.0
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
        notional = quantity * entry_price
        position = Position(
            id=0,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            avg_entry_price=entry_price,
            current_price=current_price,
            stop_price=stop_price,
            take_profit_price=0.0,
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
            fee=0.0,
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=0.0,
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
            binance_free = float((result.get("data") or {}).get("free", 0.0) or 0.0)
        except (TypeError, ValueError):
            return
        local_available = self.db.load_wallet().available_balance
        threshold = max(0.01 * max(local_available, binance_free), 10.0)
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
        margin = position.quantity * position.avg_entry_price + self._entry_fee_share(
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

    def reconcile_spot_startup(self) -> dict:
        """Reconciliação do Spot na inicialização (NF2).

        A Binance é a fonte da verdade:
        - Saldo em BTC (ou outro ativo) sem posição local: tenta importar
          como posição externa (strategy_id="binance") com o preço de
          entrada ESTIMADO a partir do último fill de compra; sem fill de
          compra, só alerta (o saldo já aparece via snapshot).
        - Ordem aberta na Binance sem registro local: só alerta, nunca
          opera sobre ela. Nunca fecha nada automaticamente.
        - Toda correção/divergência gera um registro em app_events, além
          do log. O resumo inclui as importações (imported_external).
        """
        summary: dict = {
            "product": "spot",
            "checked_symbols": [],
            "alerts": [],
            "imported_external": [],
        }
        try:
            settings = self.db.load_settings()
        except Exception:
            return {**summary, "error": "não foi possível ler as settings"}
        if (
            settings.execution_mode != "demo"
            or settings.execution_product == "usdm_futures"
        ):
            return {**summary, "skipped": True, "reason": "modo/produto diferente de Spot Demo"}
        try:
            client = self._build_demo_client(settings)
        except Exception as exc:
            return {**summary, "error": f"falha ao preparar cliente Demo: {exc}"}
        if not client.is_configured():
            return {**summary, "skipped": True, "reason": "cliente Demo não configurado"}

        open_positions = [
            p for p in self.db.get_all_positions() if p.status == "open"
        ]
        symbols = sorted({p.symbol for p in open_positions} | {"BTCUSDT"})
        get_open_orders = getattr(client, "get_open_orders", None)
        for symbol in symbols:
            summary["checked_symbols"].append(symbol)
            if get_open_orders is not None:
                try:
                    orders = get_open_orders(symbol)
                except Exception as exc:
                    orders = {"success": False, "message": str(exc)}
                if orders.get("success") and orders.get("orders"):
                    message = (
                        f"Divergência Spot {symbol}: há "
                        f"{len(orders['orders'])} ordem(ns) aberta(s) na Binance "
                        "sem gestão local; nenhuma ação automática."
                    )
                    self._reconcile_alert(summary, message)
                elif not orders.get("success"):
                    self.logger.warning(
                        f"Reconciliação Spot {symbol}: não foi possível consultar "
                        f"ordens abertas ({orders.get('message')})"
                    )
            base_asset = symbol[:-4] if symbol.upper().endswith("USDT") else symbol
            try:
                balances = client.get_balances((base_asset,))
            except Exception as exc:
                self.logger.warning(
                    f"Reconciliação Spot {symbol}: falha ao consultar saldo: {exc}"
                )
                continue
            if not balances.get("success"):
                continue
            free_base = float(
                balances["data"].get(base_asset, {}).get("free", 0.0) or 0.0
            )
            local_long = next(
                (
                    p
                    for p in open_positions
                    if p.symbol == symbol and p.side == "long"
                ),
                None,
            )
            if free_base > 0 and local_long is None:
                imported = self._import_external_spot_position(
                    symbol, base_asset, free_base, client, summary
                )
                if not imported:
                    message = (
                        f"Divergência Spot {symbol}: saldo de {free_base} {base_asset} "
                        "na Binance sem posição long local correspondente; nenhuma "
                        "ação automática."
                    )
                    self._reconcile_alert(summary, message)
            elif local_long is not None and free_base <= 0:
                message = (
                    f"Divergência Spot {symbol}: posição long local aberta "
                    f"(#{local_long.id}) mas saldo de {base_asset} zerado na "
                    "Binance; nenhuma ação automática."
                )
                self._reconcile_alert(summary, message)
        return summary

    def _import_external_spot_position(
        self,
        symbol: str,
        base_asset: str,
        free_base: float,
        client,
        summary: dict,
    ) -> bool:
        """Importa saldo Spot sem posição local como posição externa.

        O preço de entrada é ESTIMADO a partir do último fill de compra
        em get_trade_history: o Spot não informa entryPrice da posição, e
        o saldo pode misturar várias compras. Sem nenhum fill de compra,
        NÃO importa — só alerta (o saldo já aparece via snapshot). Fato,
        não plano: strategy_id="binance", sem stop de estratégia
        (stop_price 0.0; o Spot não tem stop na corretora) e sem motivo de
        entrada. Retorna True se importou.
        """
        get_history = getattr(client, "get_trade_history", None)
        if get_history is None:
            return False
        try:
            history = get_history(symbol)
        except Exception as exc:
            self.logger.warning(
                f"Reconciliação Spot {symbol}: falha ao consultar histórico: {exc}"
            )
            return False
        if not history.get("success"):
            return False
        buys = []
        for item in history.get("data") or []:
            if str(item.get("side")) != "buy":
                continue
            price = float(item.get("price") or 0)
            if price <= 0:
                # Formato sem preço médio: estima por quote_qty/quantity.
                quantity = float(item.get("quantity") or 0)
                quote_qty = float(item.get("quote_qty") or 0)
                price = quote_qty / quantity if quantity > 0 else 0.0
            if price > 0:
                buys.append({**item, "price": price})
        if not buys:
            return False
        # get_trade_history devolve os fills ordenados por tempo.
        last_buy = buys[-1]
        entry_price = float(last_buy["price"])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        opened_at = self._order_time(last_buy.get("time")) or now
        position = Position(
            id=0,
            symbol=symbol,
            side="long",
            quantity=free_base,
            entry_price=entry_price,
            avg_entry_price=entry_price,
            current_price=entry_price,
            stop_price=0.0,
            take_profit_price=0.0,
            strategy_id="binance",
            status="open",
            opened_at=opened_at,
            closed_at="",
            realized_pnl=0.0,
            fees_paid=0.0,
            exchange_stop_id="",
        )
        try:
            position_id = self._create_external_position(position)
        except Exception as exc:
            message = (
                f"Reconciliação Spot {symbol}: não foi possível importar a "
                f"posição externa da Binance: {exc}"
            )
            self._reconcile_alert(summary, message)
            return False
        order_id = str(last_buy.get("order_id") or "")
        trade = Trade(
            id=0,
            position_id=position_id,
            symbol=symbol,
            side="buy",
            quantity=free_base,
            price=entry_price,
            fee=0.0,
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=0.0,
            is_entry=True,
            executed_at=opened_at,
            strategy_id="binance",
            cost_breakdown={
                "mode": "demo",
                "source": "binance",
                "external": True,
                "estimated_entry": True,
                "fill_quantity": float(last_buy.get("quantity") or 0.0),
                "order_id": order_id,
            },
            exchange_order_id=f"demo:{order_id}" if order_id else "",
        )
        self.db.create_trade(trade)
        message = (
            f"Posição externa Spot importada da Binance: {free_base} "
            f"{base_asset} ({symbol}) com preço de entrada ESTIMADO "
            f"{entry_price:.2f} USDT (último fill de compra da Binance, "
            f"ordem {order_id or 'desconhecida'}); sem stop de estratégia; "
            "nenhuma ordem enviada."
        )
        self.logger.warning(message)
        summary["imported_external"].append(
            {
                "position_id": position_id,
                "symbol": symbol,
                "side": "long",
                "quantity": free_base,
                "entry_price": entry_price,
                "estimated_entry": True,
                "order_id": order_id,
            }
        )
        self._record_reconcile_event(message)
        return True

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
        """Compra MARKET no ambiente de teste ativo: abre long ou fecha short."""
        environment_label = self._environment_label(settings)
        position = self.db.get_open_position(strategy_id)
        if position and position.side == "short":
            return self._execute_demo_buy_to_close_short(
                settings, position, symbol, price, quantity, usdt_amount
            )
        if position and position.side == "long":
            return ExecutionResult(False, "Já existe posição long aberta para esta estratégia.")
        if stop_price <= 0:
            return ExecutionResult(
                False,
                "Operação recusada: toda entrada precisa de stop loss.",
            )

        try:
            client = self._build_demo_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente {environment_label}: {exc}")
        if not client.is_configured():
            return ExecutionResult(
                False,
                f"Modo de teste ativo, mas as chaves da API para {environment_label} não estão configuradas.",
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
        if rules.get("status") and rules["status"] != "TRADING":
            return ExecutionResult(False, f"O par {symbol} não está habilitado para negociação.")

        balances = client.get_balances((rules["quote_asset"],))
        if not balances.get("success"):
            return ExecutionResult(False, balances.get("message", "Falha ao consultar saldo."))
        free_quote = float(balances["data"].get(rules["quote_asset"], {}).get("free", 0.0))

        # Nunca gasta mais do que o saldo livre (com folga para oscilação do preço).
        quote_amount = round(min(quote_amount, free_quote * 0.999), 8)
        if quote_amount <= 0:
            return ExecutionResult(False, f"Saldo disponível insuficiente na conta {environment_label}.")
        if quote_amount < rules["min_notional"]:
            return ExecutionResult(
                False,
                f"Ordem abaixo do mínimo de {environment_label}: {quote_amount:.2f} {rules['quote_asset']} "
                f"< {rules['min_notional']:.2f}.",
            )

        fill, error = self._place_and_resolve_fill(
            client,
            lambda coid: client.place_market_buy(
                symbol, quote_amount, new_client_order_id=coid
            ),
            symbol,
            rules["base_asset"],
            rules["quote_asset"],
            "compra Spot",
        )
        if fill is None:
            return ExecutionResult(False, error)
        if fill["avg_price"] <= 0:
            return ExecutionResult(
                False, f"{environment_label} executou a ordem, mas sem preço médio válido."
            )
        # Arredonda para o step negociável: a posição precisa ser vendável
        # exatamente pela quantidade registrada.
        market_step = rules.get("market_step_size", rules["step_size"])
        net_qty = self._round_qty(fill["net_base_qty"], market_step)
        if net_qty <= 0:
            return ExecutionResult(False, "Quantidade líquida recebida inválida.")
        if net_qty < rules.get("market_min_qty", rules["min_qty"]):
            return ExecutionResult(
                False,
                "A quantidade líquida comprada ficou abaixo do mínimo negociável para ordens MARKET.",
            )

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
            self.logger.exception("Compra em conta de teste executada sem registro local")
            return ExecutionResult(
                False,
                f"{environment_label} executou a compra (ordem {fill['order_id']}), mas o app não gravou "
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
                "client_order_id": fill.get("client_order_id", ""),
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
                "base_commission": fill["base_commission"],
                "quote_commission": fill["quote_commission"],
            },
            exchange_order_id=f"demo:{fill['order_id']}",
        )
        self.db.create_trade(trade)
        self.sync_wallet_from_demo(avg_price)

        return ExecutionResult(
            success=True,
            message=(
                f"Compra {environment_label} executada: {net_qty:.8f} {symbol} @ {avg_price:,.2f} "
                f"(ordem {fill['order_id']})"
            ),
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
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
        """Fecha short legado local; Spot Demo/Testnet não abre short nativo.

        Auditoria (Binance como fonte da verdade): este é o ÚNICO caminho
        de execução que registra posição/trade sem verificar um fill na
        Binance — e é intencional: o short que ele fecha nunca existiu na
        corretora (é simulado localmente; o Spot Demo não tem short
        nativo), então não há ordem nem fill para confirmar. O trade
        gravado aqui é só a contabilidade local do encerramento, ao preço
        de referência informado. Nenhuma ordem é enviada. Todos os demais
        caminhos (_execute_demo_buy/_execute_demo_sell/_execute_futures_open/
        _execute_futures_close) só registram depois de
        _place_and_resolve_fill confirmar o fill.
        """
        environment_label = self._environment_label(settings)
        if quantity is None and usdt_amount is not None:
            quantity = usdt_amount / price
        elif quantity is None:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida para fechar short.")

        calculator = self._get_cost_calculator(symbol)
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
        # A margem devolvida é nocional da perna + taxa de entrada da perna.
        # O net_pnl já desconta essa taxa de entrada, então devolver também
        # position.fees_paid (todas as taxas) reembolsaria taxas (C4) e
        # passar o realizado acumulado somaria o parcial duas vezes.
        released_margin = (
            position.quantity * position.avg_entry_price
            + self._entry_fee_share(position, position.quantity)
            if remaining <= 0
            else quantity * position.avg_entry_price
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
        # C5: o release_margin acima já somou o net_pnl desta perna ao
        # realizado. O sync só espelha o saldo livre da Binance; passar o
        # realized_delta somaria o mesmo P&L uma segunda vez.
        self.sync_wallet_from_demo(price)
        return ExecutionResult(
            success=True,
            message=f"Short local fechado ({environment_label}): {quantity} {symbol} @ {price:,.2f} | P&L: {net_pnl:.2f} USDT",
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
        """Venda MARKET no ambiente de teste ativo: fecha posição long."""
        environment_label = self._environment_label(settings)
        position = self.db.get_open_position(strategy_id)
        if not position or position.side != "long":
            return ExecutionResult(
                False,
                "Nenhuma posição long aberta para vender. Abrir short não é permitido.",
            )

        try:
            client = self._build_demo_client(settings)
        except Exception as exc:
            return ExecutionResult(False, f"Falha ao preparar cliente {environment_label}: {exc}")
        if not client.is_configured():
            return ExecutionResult(
                False,
                f"Modo de teste ativo, mas as chaves da API para {environment_label} não estão configuradas.",
            )

        filters = client.get_symbol_filters(symbol)
        if not filters.get("success"):
            return ExecutionResult(False, filters.get("message", "Falha ao consultar regras do par."))
        rules = filters["data"]
        if rules.get("status") and rules["status"] != "TRADING":
            return ExecutionResult(False, f"O par {symbol} não está habilitado para negociação.")

        sell_qty = position.quantity if (quantity is None or close_position) else min(
            quantity, position.quantity
        )
        market_step = rules.get("market_step_size", rules["step_size"])
        sell_qty = self._round_qty(sell_qty, market_step)
        if sell_qty <= 0:
            return ExecutionResult(False, "Quantidade de venda inválida após arredondamento.")
        if sell_qty < rules.get("market_min_qty", rules["min_qty"]):
            return ExecutionResult(
                False,
                "A quantidade de venda está abaixo do mínimo negociável para ordens MARKET.",
            )

        fill, error = self._place_and_resolve_fill(
            client,
            lambda coid: client.place_market_sell(
                symbol, sell_qty, new_client_order_id=coid
            ),
            symbol,
            rules["base_asset"],
            rules["quote_asset"],
            "venda Spot",
        )
        if fill is None:
            return ExecutionResult(False, error)
        if fill["avg_price"] <= 0:
            return ExecutionResult(
                False, f"{environment_label} executou a ordem, mas sem preço médio válido."
            )

        avg_price = fill["avg_price"]
        gross_pnl = (avg_price - position.avg_entry_price) * fill["executed_qty"]
        net_pnl = (
            gross_pnl
            - fill["fee_quote"]
            - self._entry_fee_share(position, fill["executed_qty"])
        )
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
                "client_order_id": fill.get("client_order_id", ""),
                "executed_qty": fill["executed_qty"],
                "quote_qty": fill["quote_qty"],
                "base_commission": fill["base_commission"],
                "quote_commission": fill["quote_commission"],
            },
            exchange_order_id=f"demo:{fill['order_id']}",
        )
        self.db.create_trade(trade)
        self.sync_wallet_from_demo(avg_price, realized_delta=net_pnl)

        return ExecutionResult(
            success=True,
            message=(
                f"Venda {environment_label} executada: {fill['executed_qty']:.8f} {symbol} @ "
                f"{avg_price:,.2f} | P&L: {net_pnl:.2f} USDT (ordem {fill['order_id']})"
            ),
            position=self.db.get_position(position.id),
            trade=trade,
            wallet=self.db.load_wallet(),
        )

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
            self.wallet_manager.release_margin(reserved_margin, 0.0)
            return ExecutionResult(
                False,
                "O stop não foi aceito e o fechamento de segurança não foi "
                "confirmado como FILLED; nenhuma posição local foi registrada. "
                "Verifique a posição manualmente na Binance Futures.",
            )
        executed = float(fill.get("executed_qty") or 0)
        fee_share = (
            fill["fee_quote"] * (remaining_qty / executed) if executed > 0 else 0.0
        )
        remaining_margin = remaining_qty * fill["avg_price"] + fee_share
        excess = reserved_margin - remaining_margin
        if excess > 0:
            self.wallet_manager.release_margin(excess, 0.0)
        now = self._order_time(fill.get("transact_time")) or datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")
        position = Position(
            id=0,
            symbol=symbol,
            side=side,
            quantity=remaining_qty,
            entry_price=fill["avg_price"],
            avg_entry_price=fill["avg_price"],
            current_price=fill["avg_price"],
            stop_price=stop_price,
            take_profit_price=0.0,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=0.0,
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
            price=fill["avg_price"],
            fee=fee_share,
            spread_cost=0.0,
            slippage_cost=0.0,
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
        """Abre long ou short no USD-M Futures com STOP_MARKET na corretora."""
        label = (
            "Binance Futures Demo"
            if settings.binance_environment == "demo"
            else "Binance Futures Testnet"
        )
        if side not in ("long", "short"):
            return ExecutionResult(False, "Direção inválida para posição Futures.")
        if stop_price <= 0:
            return ExecutionResult(
                False, "Operação recusada: toda entrada precisa de stop loss."
            )
        if side == "long" and stop_price >= price:
            return ExecutionResult(
                False, "Operação recusada: em uma entrada long, o stop precisa ficar abaixo do preço."
            )
        if side == "short" and stop_price <= price:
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
            order_qty = usdt_amount / price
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
        notional = order_qty * price
        if rules.get("min_notional") and notional < rules["min_notional"]:
            return ExecutionResult(
                False,
                f"Ordem abaixo do mínimo de {label}: {notional:.2f} USDT "
                f"< {rules['min_notional']:.2f}.",
            )

        # NF8: valida e reserva a margem ANTES de enviar a ordem (nocional +
        # taxa estimada). Se a ordem falhar depois, a reserva é devolvida.
        fee_estimate = notional * 0.001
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
            self.wallet_manager.release_margin(reserved_margin, 0.0)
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
            self.wallet_manager.release_margin(reserved_margin, 0.0)
            return ExecutionResult(False, error)
        if fill["avg_price"] <= 0:
            self.wallet_manager.release_margin(reserved_margin, 0.0)
            return ExecutionResult(
                False, f"{label} executou a ordem, mas sem preço médio válido."
            )
        filled_qty = self._round_qty(
            fill["executed_qty"], rules.get("market_step_size", rules["step_size"])
        )
        if filled_qty <= 0:
            self.wallet_manager.release_margin(reserved_margin, 0.0)
            return ExecutionResult(False, "Quantidade executada inválida.")

        # Ajusta a reserva ao que de fato executou (parcial executa menos).
        actual_margin = filled_qty * fill["avg_price"] + fill["fee_quote"]
        margin_delta = reserved_margin - actual_margin
        if margin_delta > 0:
            self.wallet_manager.release_margin(margin_delta, 0.0)
        elif margin_delta < 0:
            try:
                self.wallet_manager.reserve_margin(-margin_delta)
            except ValueError as exc:
                self.logger.error(
                    f"Margem real da abertura Futures ({actual_margin:.2f}) excedeu "
                    f"a reserva ({reserved_margin:.2f}): {exc}"
                )
        reserved_margin = actual_margin

        stop_price = self._round_price(stop_price, rules["tick_size"])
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
                self.wallet_manager.release_margin(reserved_margin, 0.0)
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
            entry_price=fill["avg_price"],
            avg_entry_price=fill["avg_price"],
            current_price=fill["avg_price"],
            stop_price=stop_price,
            take_profit_price=0.0,
            strategy_id=strategy_id,
            status="open",
            opened_at=now,
            closed_at="",
            realized_pnl=0.0,
            fees_paid=fill["fee_quote"],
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
            price=fill["avg_price"],
            fee=fill["fee_quote"],
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=fill["fee_quote"],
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
                f"{filled_qty:.8f} {symbol} @ {fill['avg_price']:,.2f} "
                f"(ordem {fill['order_id']}, stop {stop_id})"
            ),
            position=position,
            trade=trade,
            wallet=self.db.load_wallet(),
        )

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
        if fill["avg_price"] <= 0:
            return ExecutionResult(
                False, f"{label} executou o fechamento, mas sem preço médio válido."
            )

        avg_price = fill["avg_price"]
        gross_pnl = (
            (avg_price - position.avg_entry_price) * fill["executed_qty"]
            if position.side == "long"
            else (position.avg_entry_price - avg_price) * fill["executed_qty"]
        )
        net_pnl = (
            gross_pnl
            - fill["fee_quote"]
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
            take_profit_price=position.take_profit_price,
            strategy_id=position.strategy_id,
            status="closed" if remaining <= 0 else "open",
            opened_at=position.opened_at,
            closed_at=now if remaining <= 0 else "",
            realized_pnl=position.realized_pnl + net_pnl,
            fees_paid=position.fees_paid + fill["fee_quote"],
            exchange_stop_id=stop_id,
        )
        self.db.update_position(updated)
        # Ver _execute_demo_buy_to_close_short: devolve-se nocional da perna
        # + taxa de entrada da perna, nunca position.fees_paid (C4/NF17).
        released_margin = (
            position.quantity * position.avg_entry_price
            + self._entry_fee_share(position, position.quantity)
            if remaining <= 0
            else fill["executed_qty"] * position.avg_entry_price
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
            fee=fill["fee_quote"],
            spread_cost=0.0,
            slippage_cost=0.0,
            total_cost=fill["fee_quote"],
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

        - Sem posição aberta: abre LONG.
        - Com posição SHORT aberta: fecha (total ou parcial) o SHORT.
        """
        if price <= 0:
            return ExecutionResult(False, "Preço de referência deve ser positivo.")

        position = self.db.get_open_position(strategy_id)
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
        # Trava do dia: só bloqueia ABERTURA (position is None). Fechar um
        # short aberto nunca passa por aqui.
        if position is None:
            blocked = self._daily_loss_block(settings)
            if blocked is not None:
                return blocked
        if settings.execution_mode == "demo":
            if settings.execution_product == "usdm_futures":
                if position and position.side == "short":
                    return self._execute_futures_close(
                        settings,
                        position,
                        price,
                        quantity,
                        close_position=quantity is None,
                    )
                return self._execute_futures_open(
                    settings,
                    strategy_id,
                    symbol,
                    "long",
                    price,
                    quantity,
                    usdt_amount,
                    stop_price,
                )
            return self._execute_demo_buy(
                settings, strategy_id, symbol, price, quantity, usdt_amount, stop_price
            )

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
        calculator = self._get_cost_calculator(symbol)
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

        calculator = self._get_cost_calculator(position.symbol)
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
        # Ver _execute_demo_buy_to_close_short: devolve-se nocional da perna
        # + taxa de entrada da perna, nunca position.fees_paid (C4/NF17).
        released_margin = (
            position.quantity * position.avg_entry_price
            + self._entry_fee_share(position, position.quantity)
            if remaining <= 0
            else quantity * position.avg_entry_price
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
        Executa uma venda simulada ou envia uma venda à conta de teste ativa.

        - Com posição LONG aberta: fecha (total ou parcial) o LONG.
        - Sem posição aberta: recusa (o app não abre shorts).
        """
        settings = self.db.load_settings()
        if settings.execution_mode == "demo":
            if settings.execution_product == "usdm_futures":
                position = self.db.get_open_position(strategy_id)
                if position and position.side == "long":
                    return self._execute_futures_close(
                        settings,
                        position,
                        price,
                        quantity,
                        close_position,
                    )
                if position and position.side == "short":
                    return ExecutionResult(False, "Já existe posição short aberta para esta estratégia.")
                # Trava do dia: só bloqueia a ABERTURA de short. Fechar um
                # long aberto (acima) nunca passa por aqui.
                blocked = self._daily_loss_block(settings)
                if blocked is not None:
                    return blocked
                return self._execute_futures_open(
                    settings,
                    strategy_id,
                    symbol,
                    "short",
                    price,
                    quantity,
                    None,
                    stop_price,
                )
            return self._execute_demo_sell(
                settings, strategy_id, symbol, price, quantity, close_position, stop_price
            )

        position = self.db.get_open_position(strategy_id)
        if position and position.side == "long":
            return self._close_long_position(position, price, quantity, close_position, is_maker)
        if position and position.side == "short":
            return ExecutionResult(False, "Já existe posição short aberta para esta estratégia.")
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
        # Trava do dia: só bloqueia a ABERTURA de short. Fechar um long
        # aberto (acima) nunca passa por aqui.
        blocked = self._daily_loss_block(settings)
        if blocked is not None:
            return blocked
        return self._open_simulated_short(
            strategy_id, symbol, price, quantity, stop_price, is_maker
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
        """Abre short na carteira simulada (sem margem real)."""
        if quantity is None:
            return ExecutionResult(False, "Deve informar quantity para abrir short.")
        quantity = self._round_qty(quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida após arredondamento.")

        notional = quantity * price
        can_open, msg = self.wallet_manager.can_open_position(notional)
        if not can_open:
            return ExecutionResult(False, msg)

        calculator = self._get_cost_calculator(symbol)
        total_cost = 0.0
        fee = 0.0
        spread_cost = 0.0
        slippage_cost = 0.0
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
                gross_value=0.0,
                buy_fee=0.0,
                sell_fee=fee,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                total_costs=total_cost,
                net_profit=-total_cost,
                entry_price=price,
                exit_price=0.0,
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
        if quantity is None or close_position:
            quantity = position.quantity
        quantity = min(self._round_qty(quantity), position.quantity)
        if quantity <= 0:
            return ExecutionResult(False, "Quantidade inválida.")

        cost_breakdown = None
        calculator = self._get_cost_calculator(position.symbol)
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
            # C4: devolve-se nocional + taxa de entrada desta perna e passa-se
            # SÓ o net_pnl da perna. Devolver position.fees_paid (todas as
            # taxas) reembolsaria taxas, e passar new_realized (acumulado)
            # somaria o P&L parcial duas vezes à carteira.
            reserved_margin = (
                position.quantity * position.avg_entry_price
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
                take_profit_price=position.take_profit_price,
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
            released_margin = quantity * position.avg_entry_price + self._entry_fee_share(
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


    def update_position_price(self, strategy_id: str, current_price: float) -> Position | None:
        """Atualiza preço atual da posição e P&L não realizado."""
        position = self.db.get_open_position(strategy_id)
        if not position:
            return None
        
        updated = Position(
            **{**position.__dict__, "current_price": current_price}
        )
        self.db.update_position(updated)
        
        # A carteira armazena o agregado de todas as posições, não apenas a
        # última que recebeu atualização de preço.
        open_positions = [
            item for item in self.db.get_all_positions() if item.status == "open"
        ]
        unrealized = sum(
            self.wallet_manager._unrealized_for(
                item, item.current_price or item.avg_entry_price
            )
            for item in open_positions
        )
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
            created = client.place_stop_market(position.symbol, stop_side, new_stop)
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

    def update_trailing_stop(self, strategy_id: str, new_stop: float) -> Position | None:
        """Atualiza trailing stop (só avança a favor da posição)."""
        position = self.db.get_open_position(strategy_id)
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
        if (
            settings is not None
            and settings.execution_mode == "demo"
            and settings.execution_product == "usdm_futures"
        ):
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
