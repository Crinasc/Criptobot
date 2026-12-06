"""Framework de estratégias, sinais e registro de estratégias suportadas.

Regra do projeto: nenhuma entrada sem stop. O stop é gravado na posição e
executado pelo motor a cada ciclo de preço (inclusive entre candles).
"""

import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Optional

from cryptobot_lab.data.database import Database, Position
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle, Indicators
from cryptobot_lab.money import ZERO, to_money

logger = logging.getLogger(__name__)

QTY_STEP = Decimal("0.00001")

# Taxa taker da Binance Futures (0,04% por lado — Lote 9, Decisão 5):
# entra na conta do tamanho, como o Jesse faz. A perda no stop tem
# taxa de entrada e taxa de saída; o tamanho é calculado para caber
# no risco MESMO depois das duas.
TAKER_FEE_RATE = Decimal("0.0004")

# Pausa após o stop (Lote 9 — Decisão 2, ideia do Freqtrade): depois que
# um stop fecha uma posição, nenhuma NOVA entrada acontece nos próximos
# 2 candles de 5 min — nem no mesmo lado, nem no lado contrário. No
# terceiro candle as entradas voltam ao normal. A pausa NÃO trava
# fechamentos (stop, trailing, CLOSE, manual) nem a regra diária, e a
# inversão do CLOSE (fechar na virada e entrar na direção contrária)
# NÃO é uma reentrada após stop e NÃO é travada pela pausa.
STOP_PAUSE_CANDLES = 2


class SignalType(Enum):
    NONE = "none"
    BUY = "buy"
    SELL = "sell"
    CLOSE = "close"
    UPDATE_STOP = "update_stop"


@dataclass
class Signal:
    """Sinal de trading gerado pela estratégia."""

    type: SignalType
    price: float
    quantity: float = 0.0
    stop_price: float = 0.0
    reason: str = ""
    metadata: dict = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class StrategyBase(ABC):
    """Classe base para todas as estratégias."""

    # Timeframe superior usado como filtro de direção (vazio = não usa).
    higher_timeframe = ""

    def __init__(
        self,
        strategy_id: str,
        database: Database,
        engine: ExecutionEngine,
    ):
        self.strategy_id = strategy_id
        self.db = database
        self.engine = engine
        self.config = self.db.get_strategy(strategy_id)
        try:
            self.params = json.loads(self.config.parameters) if self.config else {}
        except (TypeError, ValueError):
            self.params = {}
        if not isinstance(self.params, dict):
            self.params = {}
        # Compatibilidade com o nome antigo do parâmetro de stop.
        if (
            "atr_multiplier_stop" not in self.params
            and "stop_atr_multiplier" in self.params
        ):
            self.params["atr_multiplier_stop"] = self.params["stop_atr_multiplier"]
        self.symbol = (
            (self.config.symbol if self.config else "")
            or self.params.get("symbol")
            or "BTCUSDT"
        )
        self.timeframe = (self.config.timeframe if self.config else "") or "5m"
        self.position: Optional[Position] = None
        self.entries_enabled = True
        # Evita reentrar no mesmo candle em que uma posição acabou de ser fechada.
        self._last_exit_ts = 0
        self._had_position = False
        # Último stop executado, usado para confirmar uma reversão próxima.
        self._stop_out_ts = 0
        self._stop_out_side = ""
        # Pausa pós-stop (Lote 9 — Decisão 2): candle de 5m em que o último
        # stop fechou uma posição (timestamp de abertura do candle, em ms).
        # Enquanto a pausa vale, nenhuma NOVA entrada acontece (ver
        # ``_stop_pause_blocked``). 0 = nenhum stop registrado.
        self._last_stop_exit_ts = 0
        # Quantas entradas a pausa já bloqueou (só contagem, para o log e
        # o backtest: quantas operações a pausa evitou).
        self._pause_blocks = 0
        # Quantas entradas o filtro de volume já bloqueou (Lote 11): só
        # contagem, para o log e o backtest — quantos rompimentos sem
        # volume o filtro barrou.
        self._volume_blocks = 0
        # Quantas entradas o teto de 20% já cortou (Lote 9 — Decisão 5):
        # só contagem, para o log e o backtest — quantas vezes o tamanho
        # calculado pelo risco passou do teto e entrou com 20%.
        self._cap_blocks = 0
        # Último candle do timeframe superior já processado.
        self._htf_last_ts = 0

    # ---------- parâmetros ----------
    def _num(self, name: str, default: float) -> float:
        try:
            return float(self.params.get(name, default))
        except (TypeError, ValueError):
            return float(default)

    def _int(self, name: str, default: int) -> int:
        return int(round(self._num(name, default)))

    # ---------- estado ----------
    def load_state(self) -> None:
        """Carrega a posição aberta do banco."""
        self.position = self.db.get_open_position(self.strategy_id)
        # Pausa pós-stop (Lote 9 — Decisão 2): a hora do último stop fica
        # gravada no banco (``last_stop_exit_ms``), então a pausa sobrevive
        # a reiniciar o app. Como o que fica gravado é o candle do stop
        # (e não uma contagem regressiva), uma pausa antiga já nasce
        # vencida sozinha — reiniciar 10 min depois de um stop não trava
        # nada. Sem a coluna (banco muito antigo), a pausa recomeça do
        # zero e só vale em memória.
        try:
            settings = self.db.load_settings()
            last_stop = int(getattr(settings, "last_stop_exit_ms", 0) or 0)
        except Exception:
            last_stop = 0
        if last_stop:
            self._last_stop_exit_ts = last_stop
            self._last_exit_ts = last_stop

    def _sync_position(self, candle: Candle) -> Optional[Position]:
        """Relê a posição e registra o candle em que ela foi encerrada."""
        was_open = self.position is not None or self._had_position
        current = self.db.get_open_position(self.strategy_id)
        if was_open and current is None:
            self._last_exit_ts = candle.timestamp
        self.position = current
        self._had_position = current is not None
        return current

    def notify_stop_out(self, side: str, timestamp: int = 0) -> None:
        """Registra que o stop encerrou a posição, habilitando reversão confirmada.

        Lote 9 — Decisão 2 (causa raiz do bug de 02/12): o stop também
        marca AGORA a saída — ``_last_exit_ts`` e a pausa de 2 candles.
        Antes, ``_close_at_stop`` (no motor de fundo) só avisava o lado
        do stop: se a posição tinha vivido menos de 1 candle, ninguém
        tinha marcado que houve posição (``_had_position``) e a saída
        passava despercebida — o robô entrava de novo no mesmo candle
        em que acabara de tomar o stop. Agora a saída por stop fica
        registrada aqui, no momento em que acontece, e não depende de
        um candle fechar com a posição aberta.

        ``timestamp`` é o candle de 5m em que o stop bateu (o motor de
        fundo passa o candle quando o stop é no candle, e 0 quando é o
        stop em tempo real entre candles — aí vale o candle que está se
        formando agora). A pausa trava a entrada no candle do stop e no
        seguinte, e libera no terceiro (ver ``_stop_pause_blocked``).
        A hora do stop também é gravada no banco, então a pausa
        sobrevive a reiniciar o app.
        """
        now_ms = int(time.time() * 1000)
        self._stop_out_side = side
        self._stop_out_ts = timestamp or now_ms
        stop_candle_ts = timestamp or self._candle_open_ts(now_ms)
        self._last_exit_ts = stop_candle_ts
        self._last_stop_exit_ts = stop_candle_ts
        self._had_position = False
        self.position = None
        try:
            self.db.record_last_stop_exit(stop_candle_ts)
        except Exception as exc:  # a pausa continua valendo em memória
            logger.warning(
                "Não foi possível gravar a hora do último stop no banco "
                "(a pausa pós-stop vale só em memória até reiniciar): %s",
                exc,
            )
        logger.info(
            "Stop executado (%s): pausa de %d candles — sem novas entradas "
            "neste candle nem no próximo.",
            side,
            STOP_PAUSE_CANDLES,
        )

    def confirm_entry(self, position: Position) -> None:
        """Registra que a decisão de entrada foi executada pelo motor.

        O motor (``BackgroundEngine``) chama este método quando o
        executor confirma a entrada (Lote 8): a estratégia volta a saber
        que tem posição aberta e limpa o registro de stop anterior, como
        fazia quando executava a ordem ela mesma. Quando o resultado é
        um fechamento (Lote 9: CLOSE sem inversão), a posição recebida
        está fechada e a estratégia passa a não ter posição.

        Lote 9 — Decisão 2 (causa raiz do bug de 02/12): a entrada
        marca ``_had_position``. Antes, nada marcava que houve posição
        entre a entrada e o primeiro candle fechado com ela aberta — se
        o stop batesse antes disso, a saída não era registrada e o robô
        reentrava no mesmo candle. Com a marca, qualquer saída depois
        da entrada é detectada, mesmo que a posição viva menos de 1
        candle. No fechamento a marca é mantida de propósito: é ela que
        deixa ``_sync_position`` registrar o candle da saída no próximo
        candle fechado.
        """
        if position.status == "closed":
            self.position = None
        else:
            self.position = position
            self._had_position = True
        self._stop_out_side = ""

    # ---------- risco ----------
    def _trading_equity(self) -> Decimal:
        """Patrimônio para dimensionar a posição (Decimal, não float).

        O dimensionamento é conta de DINHEIRO (patrimônio, risco, taxas),
        então é feito em Decimal do começo ao fim (Lote 9 — Decisão 4):
        a carteira já guarda Decimal, e nada aqui passa por float. Só a
        quantidade final (BTC) volta a ser float, porque quantidade não
        é dinheiro — e o arredondamento do passo continua em Decimal.
        """
        wallet = self.db.load_wallet()
        return max(ZERO, wallet.available_balance + wallet.invested_capital)

    def _sizing_breakdown(
        self, entry_price: float, stop_price: float, side: str = "long"
    ) -> dict:
        """Conta do tamanho, passo a passo, tudo em Decimal.

        Fórmula (Lote 9 — Decisão 5, ideia do Jesse):

            valor em risco = patrimônio × risco por operação (2%)
            taxa por unidade = 0,04% × (preço de entrada + preço do stop)
            qtd. pelo risco = valor em risco ÷ (distância até o stop + taxa)
            qtd. pelo teto = patrimônio × 20% ÷ preço de entrada
            qtd. pelo caixa = saldo livre ÷ preço de entrada
            quantidade = menor das três

        A taxa entra no denominador: se o stop bater, a perda é
        ``quantidade × distância + taxas de entrada e saída`` — com a
        taxa na conta, essa perda fica dentro do risco planejado, e não
        um pouco acima dele. A taxa de saída usa o preço do stop (o
        preço de saída se o stop bater), que é o pior caso.

        Devolve {} quando o stop é inválido (zero, ausente ou do lado
        errado): sem stop conhecido não há conta — a entrada não
        acontece (ver ``_sized_quantity``). Os valores devolvidos são
        Decimal, exceto ``capped`` (bool).
        """
        if entry_price <= 0 or stop_price <= 0:
            return {}
        if side == "long" and stop_price >= entry_price:
            return {}
        if side == "short" and stop_price <= entry_price:
            return {}
        entry = to_money(entry_price)
        stop = to_money(stop_price)
        stop_distance = abs(entry - stop)
        if stop_distance <= 0:
            return {}

        wallet = self.db.load_wallet()
        equity = self._trading_equity()
        available = max(ZERO, wallet.available_balance)
        risk_pct = Decimal(str(self._num("risk_per_trade_pct", 2.0)))
        max_pct = Decimal(str(self._num("max_position_pct", 20.0)))

        risk_amount = equity * risk_pct / Decimal(100)
        fee_per_unit = TAKER_FEE_RATE * (entry + stop)
        qty_by_risk = (
            risk_amount / (stop_distance + fee_per_unit)
            if risk_amount > 0
            else ZERO
        )
        qty_by_cap = equity * max_pct / Decimal(100) / entry
        qty_by_cash = available / entry
        quantity = min(qty_by_risk, qty_by_cap, qty_by_cash)
        return {
            "equity": equity,
            "risk_amount": risk_amount,
            "stop_distance": stop_distance,
            "fee_per_unit": fee_per_unit,
            "qty_by_risk": qty_by_risk,
            "qty_by_cap": qty_by_cap,
            "qty_by_cash": qty_by_cash,
            "quantity": quantity,
            # True quando o teto de 20% é quem manda no tamanho.
            "capped": qty_by_cap <= qty_by_risk and qty_by_cap <= qty_by_cash,
        }

    def _sized_quantity(
        self, entry_price: float, stop_price: float, side: str = "long"
    ) -> float:
        """Quantidade da entrada pelo risco, com teto de 20% (Lote 9 — Decisão 5).

        O tamanho não é mais fixo: sai da conta de ``_sizing_breakdown``
        (risco de 2% do patrimônio ÷ distância até o stop, com a taxa
        incluída), limitado pelo teto de 20% do patrimônio e pelo saldo
        livre. A quantidade é arredondada para baixo no passo da
        Binance (0,00001 BTC).

        Casos de borda (decididos e documentados no PR):
        - Distância do stop muito pequena: o tamanho pelo risco explode,
          mas o teto de 20% corta — a entrada sai com 20%, nunca mais.
        - Distância do stop muito grande: o tamanho fica minúsculo, e a
          entrada acontece mesmo assim, com o tamanho pequeno — o risco
          continua limitado a 2%. Só não entra quando o tamanho
          arredonda para zero (menor que 1 passo de 0,00001 BTC).
        - Stop desconhecido ou inválido (zero, ausente, do lado errado):
          não há conta possível — devolve 0 e a entrada não acontece.
          No fluxo normal isso não ocorre (toda entrada calcula o stop
          por ATR antes de dimensionar); o zero é a trava de segurança.
        """
        breakdown = self._sizing_breakdown(entry_price, stop_price, side)
        if not breakdown:
            return 0.0
        quantity = breakdown["quantity"]
        if quantity <= 0:
            return 0.0
        step = QTY_STEP
        sized = (quantity // step) * step
        if sized <= 0:
            return 0.0
        if breakdown["capped"]:
            self._cap_blocks += 1
        return float(sized)

    def _entry_gate(self) -> bool:
        """Trava global de 1 posição por símbolo."""
        return not self.db.has_open_position_for_symbol(
            self.symbol, exclude_strategy_id=self.strategy_id
        )

    def _can_enter(self, candle_ts: int = 0) -> bool:
        if not self.entries_enabled or not self._entry_gate():
            return False
        if candle_ts and candle_ts <= self._last_exit_ts:
            return False
        if self._stop_pause_blocked(candle_ts):
            return False
        return True

    def _timeframe_ms(self) -> int:
        """Duração de um candle do timeframe da estratégia, em ms."""
        value = (self.timeframe or "5m").strip().lower()
        try:
            if value.endswith("m"):
                return int(value[:-1]) * 60_000
            if value.endswith("h"):
                return int(value[:-1]) * 3_600_000
            if value.endswith("d"):
                return int(value[:-1]) * 86_400_000
        except ValueError:
            pass
        return 5 * 60_000

    def _candle_open_ts(self, timestamp_ms: int) -> int:
        """Abertura do candle que contém ``timestamp_ms`` (arredonda para baixo)."""
        tf_ms = self._timeframe_ms()
        if tf_ms <= 0:
            return timestamp_ms
        return (timestamp_ms // tf_ms) * tf_ms

    def _stop_pause_blocked(self, candle_ts: int = 0) -> bool:
        """True quando a pausa pós-stop trava novas entradas neste candle.

        A pausa vale para o candle do stop e para o seguinte, e libera no
        terceiro: entrada liberada só quando ``candle_ts`` chega a 2
        candles de 5 min depois do candle do stop. Sem stop registrado,
        ou sem timestamp de candle, nunca trava. Só saídas por stop
        marcam a pausa (``notify_stop_out``) — fechar por CLOSE, por
        trailing ou manualmente não cria pausa nenhuma.
        """
        if not self._last_stop_exit_ts or not candle_ts:
            return False
        tf_ms = self._timeframe_ms()
        return candle_ts < self._last_stop_exit_ts + STOP_PAUSE_CANDLES * tf_ms

    # ---------- interface ----------
    @abstractmethod
    def on_candle_closed(self, candle: Candle) -> Signal:
        """Processa candle fechado e retorna sinal."""

    @abstractmethod
    def on_price_update(self, price: float) -> Signal:
        """Processa atualização de preço."""

    def on_higher_timeframe_candle(self, candle: Candle) -> None:
        """Recebe candle fechado do timeframe superior (filtro de direção)."""
        return None

    def get_status(self) -> dict:
        return {
            "strategy_id": self.strategy_id,
            "symbol": self.symbol,
            "enabled": bool(self.config.enabled) if self.config else False,
            "entries_enabled": self.entries_enabled,
            "has_position": self.position is not None,
            "stop_price": self.position.stop_price if self.position else 0.0,
        }

    # ---------- apoio ----------
    def _trail_stop(
        self, close: float, atr: Optional[float], multiplier: float
    ) -> bool:
        """Sobe o stop por ATR, sem colocá-lo no preço atual ou acima dele."""
        if (
            self.position is None
            or not atr
            or atr <= 0
            or multiplier <= 0
            or close <= 0
        ):
            return False
        new_stop = close - atr * multiplier
        if self.position.stop_price < new_stop < close:
            updated = self.engine.update_trailing_stop(self.strategy_id, new_stop)
            if updated is not None:
                self.position = updated
                # O stop gravado é Decimal (Lote 9 — Decisão 4) e o
                # new_stop é float: comparar Decimal com float dá falso
                # para dízimas (Decimal("1.1") != 1.1), então compara
                # Decimal com Decimal, com a mesma conversão do banco.
                return updated.stop_price == to_money(new_stop)
        return False

    def _trail_stop_short(
        self, close: float, atr: Optional[float], multiplier: float
    ) -> bool:
        """Desce o stop de um short por ATR, sem colocá-lo no preço atual ou abaixo."""
        if (
            self.position is None
            or not atr
            or atr <= 0
            or multiplier <= 0
            or close <= 0
        ):
            return False
        new_stop = close + atr * multiplier
        if self.position.stop_price > new_stop > close:
            updated = self.engine.update_trailing_stop(self.strategy_id, new_stop)
            if updated is not None:
                self.position = updated
                # Ver _trail_stop: o stop gravado é Decimal e o new_stop
                # é float — a comparação tem que ser Decimal com Decimal.
                return updated.stop_price == to_money(new_stop)
        return False



class TrendTrailStrategy(StrategyBase):
    """Trend following 5m com trailing ATR e reversão confirmada após stop.

    Entrada normal: tendência (EMA + ADX/DI) alinhada a um rompimento Donchian.
    Reversão: depois de um stop, aceita a direção oposta se a tendência virar e
    o candle confirmar, dentro de uma janela de poucos candles.
    Saída por virada (Lote 9): com posição aberta, se o 15m e o 5m virarem
    para o lado contrário e o candle de 5m confirmar, emite CLOSE — fecha
    a posição (com lucro ou prejuízo) e inverte se a entrada permitir.
    Pausa pós-stop (Lote 9 — Decisão 2): depois que um stop fecha uma
    posição, nenhuma nova entrada acontece no candle do stop nem no
    seguinte (só no terceiro); a inversão do CLOSE não é travada pela
    pausa, porque não é uma reentrada após stop.
    Filtro de volume (Lote 11): a entrada por rompimento só vale se o
    volume do candle for maior que 1,5x a média dos 20 candles
    anteriores de 5 min (rompimento com volume = mais gente entrando
    junto = movimento mais confiável). A reversão pós-stop e o CLOSE
    (com sua inversão) não passam pelo filtro — ver ``_volume_confirmed``.
    """

    def __init__(
        self,
        database: Database,
        engine: ExecutionEngine,
        strategy_id: str = "trend_trail",
    ):
        super().__init__(strategy_id, database, engine)
        self.higher_timeframe = str(self.params.get("higher_timeframe") or "15m")
        self.indicators = Indicators(
            ema_fast_period=self._int("ema_fast", 21),
            ema_slow_period=self._int("ema_slow", 55),
            atr_period=self._int("atr_period", 14),
            adx_period=self._int("adx_period", 14),
            donchian_period=self._int("donchian_period", 20),
            # O histórico tem que acompanhar a janela do filtro de
            # volume (janela + o candle atual): com a janela padrão
            # (20) nada muda (piso de 75 candles); com janela 75 ou
            # 100 o robô passa a guardar 76 ou 101 candles. Antes, o
            # histórico parado em 75 fazia a janela 75+ nunca achar
            # candles suficientes e bloquear TODOS os rompimentos, sem
            # avisar (achado Codex P2 no PR #18). Ao mudar a janela na
            # tela, o motor reinicia e a nova estratégia já nasce com
            # o histórico do tamanho certo.
            min_history=self._int("volume_window", 20) + 1,
        )
        # Indicadores do timeframe superior: só direção, sem gatilho de entrada.
        self.htf_indicators = Indicators(
            ema_fast_period=self._int("htf_ema_fast", 21),
            ema_slow_period=self._int("htf_ema_slow", 55),
            adx_period=self._int("htf_adx_period", 14),
        )
        self._htf_trend = ""
        # Timestamp (ms) do candle do timeframe superior que definiu a
        # direção atual (NF5). Sem ele a direção valeria para sempre se o
        # feed de 15m falhasse — usa-se o relógio do candle, não o de
        # parede, para não misturar bases de tempo.
        self._htf_trend_ts = 0
        self.load_state()

    def _htf_direction(self) -> str:
        adx = self.htf_indicators.adx
        adx_value = adx.get_last() if adx is not None else None
        ema_fast = (
            self.htf_indicators.ema_fast.get_last()
            if self.htf_indicators.ema_fast
            else None
        )
        ema_slow = (
            self.htf_indicators.ema_slow.get_last()
            if self.htf_indicators.ema_slow
            else None
        )
        if (
            adx is None
            or adx_value is None
            or adx.plus_di is None
            or adx.minus_di is None
            or ema_fast is None
            or ema_slow is None
        ):
            return ""
        threshold = self._num("htf_adx_threshold", 20.0)
        if adx_value < threshold:
            return ""
        if ema_fast > ema_slow and adx.plus_di > adx.minus_di:
            return "long"
        if ema_fast < ema_slow and adx.minus_di > adx.plus_di:
            return "short"
        return ""

    def on_higher_timeframe_candle(self, candle: Candle) -> None:
        self.htf_indicators.update(candle)
        if self.htf_indicators.is_ready():
            self._htf_trend = self._htf_direction()
            self._htf_trend_ts = candle.timestamp

    def _htf_timeframe_ms(self) -> int:
        """Duração de um candle do timeframe superior, em milissegundos."""
        value = (self.higher_timeframe or "15m").strip().lower()
        try:
            if value.endswith("m"):
                return int(value[:-1]) * 60_000
            if value.endswith("h"):
                return int(value[:-1]) * 3_600_000
            if value.endswith("d"):
                return int(value[:-1]) * 86_400_000
        except ValueError:
            pass
        return 15 * 60_000

    def _expire_stale_htf_trend(self, now_ts: int) -> None:
        """Zera a direção do 15m após 2 candles sem atualização (NF5).

        Sem candle novo do timeframe superior, a direção antiga não vale
        mais: é zerada com log de aviso e as entradas ficam bloqueadas
        (a entrada exige direção "long"/"short"). A direção só volta com
        um candle novo do 15m.
        """
        if not self._htf_trend or not self._htf_trend_ts:
            return
        ttl_ms = 2 * self._htf_timeframe_ms()
        if now_ts - self._htf_trend_ts < ttl_ms:
            return
        logger.warning(
            "Direção do %s (%s) expirada: %d min sem candle novo; "
            "novas entradas bloqueadas até o próximo candle de %s.",
            self.higher_timeframe,
            self._htf_trend,
            (now_ts - self._htf_trend_ts) // 60_000,
            self.higher_timeframe,
        )
        self._htf_trend = ""

    def _trend(self) -> tuple[bool, bool]:
        adx = self.indicators.adx
        adx_value = adx.get_last() if adx is not None else None
        if adx is None or adx_value is None or adx.plus_di is None or adx.minus_di is None:
            return False, False
        ema_fast = self.indicators.ema_fast.get_last() if self.indicators.ema_fast else None
        ema_slow = self.indicators.ema_slow.get_last() if self.indicators.ema_slow else None
        if ema_fast is None or ema_slow is None:
            return False, False
        threshold = self._num("adx_threshold", 20.0)
        strong = adx_value >= threshold
        long_trend = strong and ema_fast > ema_slow and adx.plus_di > adx.minus_di
        short_trend = strong and ema_fast < ema_slow and adx.minus_di > adx.plus_di
        return long_trend, short_trend

    def _confirmation_candle(self, candle: Candle, side: str) -> bool:
        """Candle de confirmação da direção ``side`` no 5m.

        É o mesmo critério que a reversão pós-stop já usava: o candle
        fecha a favor da direção nova (acima da abertura e acima da EMA
        rápida, para long; abaixo das duas, para short). A virada só
        vale com o candle fechado — um pavio no meio do candle não
        confirma nada.
        """
        ema_fast = self.indicators.ema_fast.get_last() if self.indicators.ema_fast else None
        if ema_fast is None:
            return False
        if side == "long":
            return candle.close > candle.open and candle.close > ema_fast
        return candle.close < candle.open and candle.close < ema_fast

    def _reversal_confirmed(self, candle: Candle, side: str) -> bool:
        if self._stop_out_side not in ("long", "short") or self._stop_out_side == side:
            return False
        window = self._int("reverse_confirm_candles", 3)
        if window <= 0:
            return False
        if self._stop_out_ts and candle.timestamp > self._stop_out_ts:
            elapsed_candles = (candle.timestamp - self._stop_out_ts) / 300_000
            if elapsed_candles > window:
                self._stop_out_side = ""
                return False
        return self._confirmation_candle(candle, side)

    def _close_on_reversal(self, candle: Candle) -> str:
        """Devolve o lado da inversão quando a virada é confirmada.

        Critério do CLOSE (Lote 9 — Decisão 1), o mesmo da reversão de
        entrada, sem inventar indicador novo: a direção do 15m virou
        para o lado contrário ao da posição aberta, a tendência do 5m
        também virou para esse lado e o candle de 5m que acabou de
        fechar confirma a direção nova (``_confirmation_candle``).
        Sem stop anterior: a posição ainda está aberta, então não há
        janela de reversão pós-stop — a confirmação é a virada dos dois
        timeframes mais o candle de confirmação. Devolve "" quando a
        virada não está confirmada (posição continua, só com trailing).
        """
        if self.position is None:
            return ""
        reverse_side = "short" if self.position.side == "long" else "long"
        if self._htf_trend != reverse_side:
            return ""
        long_trend, short_trend = self._trend()
        if reverse_side == "long" and not long_trend:
            return ""
        if reverse_side == "short" and not short_trend:
            return ""
        if not self._confirmation_candle(candle, reverse_side):
            return ""
        return reverse_side

    def _enter(self, candle: Candle, side: str, atr: float, reason: str) -> Signal:
        multiplier = self._num("atr_multiplier_stop", 2.0)
        stop = (
            candle.close - atr * multiplier
            if side == "long"
            else candle.close + atr * multiplier
        )
        qty = self._sized_quantity(candle.close, stop, side=side)
        if qty <= 0:
            return Signal(SignalType.NONE, candle.close, reason="tamanho zero")
        # Lote 8: a estratégia só DECIDE (compra/venda com quantidade e
        # stop). Quem executa é o motor: o porteiro autoriza ou trava e o
        # executor envia e confere. Nada é enviado daqui.
        signal_type = SignalType.BUY if side == "long" else SignalType.SELL
        return Signal(signal_type, candle.close, qty, stop, reason)

    def _breakout_side(self, candle: Candle, vals: dict) -> str:
        """Devolve "long", "short" ou "" conforme o rompimento Donchian.

        É a metade "rompimento" da entrada: a direção do 15m manda, a
        tendência do 5m confirma e o fechamento rompe o teto/piso
        Donchian anterior. Fica separada da reversão pós-stop para o
        filtro de volume (Lote 11) poder valer só aqui: a reversão já
        tem confirmação dupla e janela curta, e o CLOSE (com sua
        inversão) é outro caminho — nenhum dos dois é rompimento.
        """
        long_trend, short_trend = self._trend()
        upper = vals.get("donchian_prev_upper")
        lower = vals.get("donchian_prev_lower")
        breakout_long = upper is not None and candle.close > upper
        breakout_short = lower is not None and candle.close < lower
        if self._htf_trend == "long" and long_trend and breakout_long:
            return "long"
        if self._htf_trend == "short" and short_trend and breakout_short:
            return "short"
        return ""

    def _previous_volume_average(self, window: int) -> Optional[float]:
        """Média do volume dos ``window`` candles anteriores de 5 min.

        O candle atual (que acabou de entrar em ``indicators.candles``
        no ``update``) NÃO entra na média: o rompimento é comparado com
        o passado recente, não com ele mesmo. Devolve None quando ainda
        não há candles anteriores suficientes — só acontece antes do
        aquecimento, quando nenhuma entrada é avaliada.
        """
        if window <= 0:
            return None
        previous = [
            c.volume for c in list(self.indicators.candles)[-window - 1 : -1]
        ]
        if len(previous) < window:
            return None
        return sum(previous) / len(previous)

    def _volume_confirmed(self, candle: Candle) -> bool:
        """True quando o volume do candle confirma o rompimento (Lote 11).

        A entrada por rompimento só vale se o volume do candle for maior
        que ``volume_multiplier`` (padrão 1,5x) vezes o volume médio dos
        ``volume_window`` (padrão 20) candles anteriores de 5 min. A
        ideia, em linguagem simples: rompimento com volume alto é mais
        gente entrando junto na mesma direção — o movimento tem mais
        chance de continuar; rompimento com volume baixo pode ser só
        barulho, e o robô fica de fora.

        Decidido neste lote (e testado):
        - Vale SÓ para a entrada por rompimento. A reversão pós-stop
          NÃO passa pelo filtro: ela já exige a virada dos dois
          timeframes mais o candle de confirmação, a janela é de só 3
          candles, e é o coração do "virar a mão" — o filtro ali
          misturaria duas mudanças num só backtest.
        - O CLOSE também NÃO passa: fechar nunca precisa de permissão,
          e a inversão que acompanha o CLOSE é uma entrada de reversão
          (não de rompimento) — ela nasce no ramo de posição aberta e
          nem chega aqui.
        - Trailing, stop, regra diária e pausa não são tocados: o filtro
          só decide se a entrada por rompimento acontece ou não.
        - Sem base de comparação (poucos candles anteriores) ou com
          média zero, o filtro trava: sem régua, não há como confirmar.
          Na prática isso só acontece antes do aquecimento — a entrada
          já exige os indicadores prontos (55 candles de EMA lenta) e
          o histórico guardado acompanha a janela configurada
          (``min_history`` na construção dos indicadores), então a
          janela pedida na tela sempre está cheia quando o filtro é
          consultado.
        - Multiplicador ou janela zerados desligam o filtro (é o jeito
          de desligar sem apagar a configuração).
        """
        multiplier = self._num("volume_multiplier", 1.5)
        window = self._int("volume_window", 20)
        if multiplier <= 0 or window <= 0:
            return True
        average = self._previous_volume_average(window)
        if average is None or average <= 0:
            return False
        return candle.volume > multiplier * average

    def _entry_side(self, candle: Candle, vals: dict) -> str:
        """Devolve "long", "short" ou "" conforme o sinal de entrada.

        É a mesma condição que ``on_candle_closed`` já usava (15m manda
        na direção; 5m confirma com rompimento Donchian ou reversão
        pós-stop), só reunida num lugar para a pausa pós-stop poder
        contar quantas entradas ela bloqueou sem duplicar a condição.
        O filtro de volume (Lote 11) NÃO vive aqui: ele é aplicado
        depois, em ``on_candle_closed``, só sobre o rompimento — assim
        a contagem da pausa e a reversão pós-stop continuam iguais.
        """
        side = self._breakout_side(candle, vals)
        if side:
            return side
        long_trend, short_trend = self._trend()
        if (
            self._htf_trend == "long"
            and long_trend
            and self._reversal_confirmed(candle, "long")
        ):
            return "long"
        if (
            self._htf_trend == "short"
            and short_trend
            and self._reversal_confirmed(candle, "short")
        ):
            return "short"
        return ""

    def on_candle_closed(self, candle: Candle) -> Signal:
        # A direção do 15m expira antes de qualquer decisão de entrada.
        self._expire_stale_htf_trend(candle.timestamp)
        vals = self.indicators.update(candle)
        if not self.indicators.is_ready():
            return Signal(SignalType.NONE, candle.close)

        self._sync_position(candle)
        atr = vals.get("atr") or 0.0
        if self.position:
            # CLOSE (Lote 9 — Decisão 1): virada confirmada fecha a
            # posição, com lucro ou com prejuízo (a tese da operação
            # morreu: segurar esperando o stop sairia mais caro). A
            # entrada da inversão vai junto no sinal, em metadata, para
            # o motor executar depois de fechar — e ela passa pelo
            # porteiro normalmente, podendo ser travada pela regra do
            # dia. Sem inversão viável (ex.: tamanho zero), fecha só.
            reverse_side = self._close_on_reversal(candle)
            if reverse_side:
                reverse = self._enter(
                    candle,
                    reverse_side,
                    atr,
                    "virada confirmada: fechando e invertendo para "
                    + ("compra" if reverse_side == "long" else "venda"),
                )
                metadata: dict = {
                    "reverse_side": reverse_side,
                    "reverse_reason": (
                        "virada confirmada no 15m e no 5m com candle de "
                        "confirmação"
                    ),
                }
                if reverse.type is not SignalType.NONE and self._entry_gate():
                    metadata["reverse_quantity"] = reverse.quantity
                    metadata["reverse_stop_price"] = reverse.stop_price
                return Signal(
                    SignalType.CLOSE,
                    candle.close,
                    reason=(
                        "virada confirmada: 15m e 5m viraram para "
                        + ("baixa" if reverse_side == "short" else "alta")
                        + " — fechando a posição"
                    ),
                    metadata=metadata,
                )
            if self.position.side == "long":
                self._trail_stop(
                    candle.close,
                    atr,
                    self._num("trailing_atr_multiplier", 1.5),
                )
            else:
                self._trail_stop_short(
                    candle.close,
                    atr,
                    self._num("trailing_atr_multiplier", 1.5),
                )
            return Signal(SignalType.NONE, candle.close, reason="posicao aberta")

        if not self._can_enter(candle.timestamp) or atr <= 0:
            # Pausa pós-stop (Lote 9 — Decisão 2): quando a trava que
            # barrou a entrada é a pausa, avalia se haveria entrada
            # neste candle só para contar e registrar — a decisão de
            # travar continua sendo a de ``_can_enter``. A pausa não
            # trava o CLOSE nem fechamentos: aqui só há entradas novas
            # (sem posição aberta), e a inversão do CLOSE nem passa por
            # aqui — ela nasce no ramo de posição aberta, acima.
            if atr > 0 and self._stop_pause_blocked(candle.timestamp):
                side = self._entry_side(candle, vals)
                if side:
                    self._pause_blocks += 1
                    logger.info(
                        "Pausa após stop: entrada %s bloqueada no candle "
                        "%s (pausa nº %d).",
                        side,
                        candle.timestamp,
                        self._pause_blocks,
                    )
                    return Signal(
                        SignalType.NONE,
                        candle.close,
                        reason=(
                            "pausa de 2 candles após o stop: sem novas "
                            "entradas neste candle"
                        ),
                    )
            return Signal(SignalType.NONE, candle.close)

        # O 15 min manda na direção; o 5 min só pode operar a favor dele.
        side = self._entry_side(candle, vals)
        if not side:
            return Signal(SignalType.NONE, candle.close)
        # Lote 11 — filtro de volume: a entrada por rompimento só vale
        # com volume acima de 1,5x a média dos 20 candles anteriores.
        # A reversão pós-stop não passa por aqui (``_breakout_side``
        # devolve "" para ela), e o CLOSE nem chega aqui — ele nasce no
        # ramo de posição aberta, acima. O filtro só barra a entrada;
        # nada mais muda.
        if self._breakout_side(candle, vals) == side and not self._volume_confirmed(
            candle
        ):
            self._volume_blocks += 1
            average = self._previous_volume_average(
                self._int("volume_window", 20)
            )
            logger.info(
                "Filtro de volume: rompimento %s bloqueado no candle %s "
                "(volume %.2f, média dos anteriores %.2f, mínimo %.2f) "
                "(bloqueio nº %d).",
                side,
                candle.timestamp,
                candle.volume,
                average if average is not None else 0.0,
                self._num("volume_multiplier", 1.5)
                * (average if average is not None else 0.0),
                self._volume_blocks,
            )
            return Signal(
                SignalType.NONE,
                candle.close,
                reason=(
                    "rompimento sem volume: o volume do candle não passou "
                    "de 1,5x a média dos 20 anteriores"
                ),
            )
        return self._enter(
            candle,
            side,
            atr,
            "tendencia 15m de alta confirmada no 5m"
            if side == "long"
            else "tendencia 15m de baixa confirmada no 5m",
        )

    def on_price_update(self, price: float) -> Signal:
        self.position = self.db.get_open_position(self.strategy_id)
        if self.position is None:
            return Signal(SignalType.NONE, price)
        atr = self.indicators.atr.get_last() if self.indicators.atr else None
        multiplier = self._num("trailing_atr_multiplier", 1.5)
        updated = (
            self._trail_stop(price, atr, multiplier)
            if self.position.side == "long"
            else self._trail_stop_short(price, atr, multiplier)
        )
        if updated:
            return Signal(
                SignalType.UPDATE_STOP,
                price,
                stop_price=self.position.stop_price,
                reason="trailing ATR atualizado pelo preço",
            )
        return Signal(SignalType.NONE, price)


STRATEGY_CLASSES: dict[str, type[StrategyBase]] = {
    # Lote 9 — Decisão 3: só a trend_trail (estratégia do MVP) tem código.
    # As estratégias antigas foram removidas; bancos antigos que ainda
    # têm alguma delas ativa caem para a trend_trail na carga do banco
    # (migração em Database.initialize()).
    "trend_trail": TrendTrailStrategy,
}


def supported_strategy_ids() -> list[str]:
    return sorted(STRATEGY_CLASSES)


def build_strategy(
    strategy_id: str, database: Database, engine: ExecutionEngine
) -> Optional[StrategyBase]:
    """Cria a estratégia pelo id. Retorna None quando o id não tem código."""
    cls = STRATEGY_CLASSES.get(strategy_id)
    if cls is None:
        return None
    return cls(database, engine, strategy_id=strategy_id)
