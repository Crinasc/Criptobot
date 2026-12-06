"""Porteiro único de risco (Lote 8).

TODA decisão de entrada passa por aqui antes de chegar ao executor.
Antes, a trava da regra diária e a trava de posição sem stop estavam
espalhadas dentro do motor (``_daily_loss_block`` / ``_unprotected_block``
em ``engine.py``); agora existe um único lugar que decide se uma entrada
pode acontecer — o ``RiskGate``.

A regra diária NÃO mudou: ela continua em ``daily_loss.py`` (limite =
maior entre 2% do patrimônio total e 50% do lucro do dia, dia em UTC;
quando bate, sem novas entradas no dia, posições abertas continuam
protegidas pelo stop). O que mudou é só onde ela é aplicada: aqui, uma
vez, em vez de em cada caminho de entrada do motor.

Estados do porteiro (o estado vale para o dia / instante avaliado):

- ``normal`` — entradas liberadas.
- ``so_reduzir`` — a regra diária bateu (ou há posição sem stop no
  símbolo): sem NOVAS entradas; fechar ou reduzir posição continua
  liberado — fechamentos nunca passam pelo porteiro.
- ``parado`` — o porteiro foi travado manualmente (``halt()``), p.ex.
  numa emergência: sem novas entradas até ``resume()``. A regra diária
  sozinha nunca produz ``parado``; ela só produz ``normal`` ou
  ``so_reduzir``. O stop/trailing de posições abertas nunca passa pelo
  porteiro, então continua funcionando mesmo com o porteiro parado.

Se a checagem da regra diária falhar por erro inesperado (ex.: erro de
leitura do banco), o porteiro registra um aviso e NÃO bloqueia
(fail-open com log, como o motor fazia antes): um erro de leitura não
pode travar a operação.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from cryptobot_lab.core.daily_loss import DailyLossStatus, daily_loss_status
from cryptobot_lab.data.database import Database, Position

logger = logging.getLogger("cryptobot_lab.core.risk")


class RiskState(Enum):
    """Estado do porteiro de risco."""

    NORMAL = "normal"
    REDUCE_ONLY = "so_reduzir"
    HALTED = "parado"


@dataclass(frozen=True)
class RiskDecision:
    """Decisão do porteiro sobre uma (tentativa de) entrada."""

    allowed: bool
    state: RiskState
    reason: str
    daily_status: DailyLossStatus | None = None


class RiskGate:
    """Porteiro único: decide se uma entrada pode seguir para o executor."""

    def __init__(self, database: Database):
        self.db = database
        self._halted_reason = ""

    # ---------- trava manual ----------
    def halt(self, reason: str) -> None:
        """Trava o porteiro (estado ``parado``) até ``resume()``."""
        self._halted_reason = reason or "travado manualmente"
        logger.warning("Porteiro de risco travado: %s", self._halted_reason)

    def resume(self) -> None:
        """Destrava o porteiro (volta a avaliar só a regra diária)."""
        if self._halted_reason:
            logger.info("Porteiro de risco destravado.")
        self._halted_reason = ""

    @property
    def halted(self) -> bool:
        """True quando o porteiro foi travado manualmente."""
        return bool(self._halted_reason)

    # ---------- avaliação ----------
    def evaluate(self, settings=None) -> RiskDecision:
        """Avalia o estado atual do porteiro (regra diária + trava manual)."""
        if self._halted_reason:
            return RiskDecision(
                allowed=False,
                state=RiskState.HALTED,
                reason=(
                    "Porteiro de risco travado: "
                    f"{self._halted_reason}. Novas entradas bloqueadas; "
                    "posições abertas continuam protegidas pelo stop."
                ),
            )
        try:
            status = daily_loss_status(self.db, settings)
        except Exception as exc:  # pragma: no cover - erro de leitura do banco
            logger.warning(
                "Não foi possível verificar o limite de perda do dia: %s", exc
            )
            return RiskDecision(
                allowed=True,
                state=RiskState.NORMAL,
                reason=(
                    "Não foi possível verificar o limite de perda do dia; "
                    "entrada liberada (falha na checagem, com log)."
                ),
            )
        if not status.hit:
            return RiskDecision(
                allowed=True,
                state=RiskState.NORMAL,
                reason="Regra diária ok: perda do dia dentro do limite.",
                daily_status=status,
            )
        return RiskDecision(
            allowed=False,
            state=RiskState.REDUCE_ONLY,
            reason=(
                "Limite de perda do dia atingido: perda de "
                f"{status.loss_today:.2f} USDT no dia (limite de "
                f"{status.limit:.2f} USDT). Novas entradas bloqueadas até o "
                "fim do dia (UTC); posições abertas continuam protegidas "
                "pelo stop."
            ),
            daily_status=status,
        )

    def _unprotected_open_position(self, symbol: str) -> Position | None:
        """Posição aberta do símbolo sem stop (stop_price <= 0), se houver.

        Vale para qualquer estratégia, inclusive posição externa
        importada (strategy_id="binance").
        """
        for item in self.db.get_open_positions():
            if item.symbol == symbol and item.stop_price <= 0:
                return item
        return None

    def authorize_entry(self, *, symbol: str, settings=None) -> RiskDecision:
        """Decide se uma NOVA entrada no símbolo pode seguir.

        Aplica a regra diária e, para o símbolo, a trava de posição sem
        stop (S2.6): enquanto houver posição aberta no símbolo sem stop,
        nenhuma entrada nova no símbolo é aceita.
        """
        decision = self.evaluate(settings)
        if not decision.allowed:
            return decision
        unprotected = self._unprotected_open_position(symbol)
        if unprotected is None:
            return decision
        return RiskDecision(
            allowed=False,
            state=RiskState.REDUCE_ONLY,
            reason=(
                f"Entrada bloqueada: existe uma posição aberta em {symbol} "
                f"SEM STOP (#{unprotected.id}, estratégia "
                f"'{unprotected.strategy_id}'). Feche a posição na Binance "
                "ou crie um stop para ela por lá; novas entradas em "
                f"{symbol} só voltam depois que a posição estiver protegida."
            ),
            daily_status=decision.daily_status,
        )

    def authorize_close(self) -> RiskDecision:
        """Fechamentos (total ou parcial) nunca passam pela trava.

        Existe para deixar explícito no código: reduzir ou fechar uma
        posição aberta é sempre permitido, em qualquer estado.
        """
        return RiskDecision(
            allowed=True,
            state=RiskState.NORMAL,
            reason="Fechamentos nunca são bloqueados pelo porteiro.",
        )
