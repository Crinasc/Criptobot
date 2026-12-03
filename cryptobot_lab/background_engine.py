"""Motor de trading em background - roda junto com a aplicação.

O motor reconcilia a cada ciclo o estado das estratégias no banco de dados:
- Estratégia ativada   -> passa a operar (entradas + gestão) imediatamente.
- Estratégia desativada -> para de abrir novas entradas, mas continua
  gerenciando uma posição que já esteja aberta (stop/trailing) até fechá-la.
"""

import logging
import signal
import sys
import threading
import time
from datetime import datetime
from typing import Callable, Optional

from cryptobot_lab.database import Database, Settings
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.indicators import Candle
from cryptobot_lab.strategy import EMATrendStrategy, SignalType


class BackgroundEngine:
    """
    Motor de trading que roda em background (thread separada).

    Responsabilidades:
    - Polling de dados de mercado (candles 5m)
    - Execução de estratégias ativas
    - Gerenciamento de stops em tempo real
    - Persistência de estado
    - Recuperação após reinicialização
    - Reconexão controlada
    - Reação imediata à ativação/desativação de estratégias
    """

    def __init__(
        self,
        database: Database,
        settings: Settings,
        poll_interval_seconds: int = 30,  # Verifica preço a cada 30s
        candle_interval_seconds: int = 300,  # 5 minutos
        on_status_change: Optional[Callable[[dict], None]] = None,
    ):
        self.db = database
        self.settings = settings
        self.poll_interval = poll_interval_seconds
        self.candle_interval = candle_interval_seconds
        self.on_status_change = on_status_change

        self.logger = logging.getLogger("cryptobot_lab.background_engine")

        # Cliente Binance para dados de mercado (público, não precisa de API key)
        self.market_client = None
        self._init_market_client()

        # Engine de execução
        self.engine = ExecutionEngine(self.db)

        # Estratégias
        self.strategies: dict[str, EMATrendStrategy] = {}
        # Último candle já processado por estratégia (evita processar 2x)
        self._strategy_last_ts: dict[str, int] = {}

        # Estado
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.last_candle_time = 0  # timestamp (ms) do último candle fechado processado
        self.last_price_update = 0
        self.current_price = 0.0
        # Última vez que a carteira local foi espelhada da conta Demo.
        self._last_wallet_sync = 0.0

        # Lock para thread safety
        self._lock = threading.RLock()
        # Permite acordar o loop na hora quando uma estratégia muda
        self._wake_event = threading.Event()

        # Carrega o estado inicial (ativa estratégias habilitadas / recupera posições)
        self._sync_strategies()

    def _init_market_client(self):
        """Inicializa cliente para dados de mercado público."""
        try:
            # Cliente sem autenticação para dados públicos
            from binance.client import Client

            requests_params = {"timeout": 15}
            self.market_client = Client(None, None, {"timeout": 15})
            # python-binance usa requests internamente; garantimos timeout padrão.
            if hasattr(self.market_client, "session"):
                self.market_client.session.request = self._wrap_requests_timeout(
                    self.market_client.session.request, 15
                )
        except Exception as e:
            self.logger.warning(f"Falha ao criar cliente de mercado público: {e}")
            self.market_client = None

    @staticmethod
    def _wrap_requests_timeout(original, timeout: int):
        def wrapped(method, url, **kwargs):
            kwargs.setdefault("timeout", timeout)
            return original(method, url, **kwargs)

        return wrapped

    # ==================== SINCRONIZAÇÃO COM O BANCO ====================
    def _sync_strategies(self):
        """
        Reconcilia as estratégias do motor com o banco.

        - Ativada: cria (se preciso) e libera novas entradas.
        - Desativada com posição aberta: mantém gestão, bloqueia novas entradas.
        - Desativada sem posição: remove do motor.
        """
        with self._lock:
            configs = {config.id: config for config in self.db.load_strategies()}

            for strategy_id, config in configs.items():
                existing = self.strategies.get(strategy_id)

                if config.enabled:
                    if existing is None:
                        existing = self._create_strategy(config)
                        if existing is None:
                            continue
                        self.strategies[strategy_id] = existing
                    existing.entries_enabled = True
                    continue

                # Estratégia desativada.
                open_position = self.db.get_open_position(strategy_id)
                if open_position is None:
                    if existing is not None:
                        self.strategies.pop(strategy_id, None)
                        self._strategy_last_ts.pop(strategy_id, None)
                        self.logger.info(
                            f"Estratégia {strategy_id} desativada e sem posição: removida do motor."
                        )
                    continue

                # Posição aberta: continua protegida, mas sem novas entradas.
                if existing is None:
                    existing = self._create_strategy(config)
                    if existing is None:
                        continue
                    self.strategies[strategy_id] = existing
                existing.entries_enabled = False
                # Recarrega a posição só se mudou; evita resetar o trailing
                # stop a cada ciclo de sincronização.
                if existing.position is None or existing.position.id != open_position.id:
                    existing.load_state()
                self.logger.debug(
                    f"Estratégia {strategy_id} desativada: gerenciando posição aberta sem novas entradas."
                )

            # Remove estratégias que não existem mais na configuração.
            for strategy_id in list(self.strategies):
                if strategy_id not in configs:
                    self.strategies.pop(strategy_id, None)
                    self._strategy_last_ts.pop(strategy_id, None)

    def _create_strategy(self, config):
        """Cria uma estratégia, aquece os indicadores e avalia o último candle."""
        strategy = self._build_strategy(config)
        if strategy is None:
            self.logger.warning(f"Estratégia desconhecida: {config.id}")
            return None
        strategy.entries_enabled = config.enabled

        last_closed = self._warm_up(strategy)
        if last_closed is not None:
            try:
                signal = strategy.on_candle_closed(last_closed)
                self._strategy_last_ts[strategy.strategy_id] = last_closed.timestamp
                if signal.type != SignalType.NONE:
                    self.logger.info(
                        f"[{strategy.strategy_id}] Sinal inicial: {signal.type.value} "
                        f"@ {signal.price} - {signal.reason}"
                    )
            except Exception as e:
                self.logger.exception(
                    f"Erro ao avaliar o último candle para {strategy.strategy_id}: {e}"
                )

        return strategy

    def _build_strategy(self, config):
        if config.id == "ema_trend":
            return EMATrendStrategy(self.db, self.engine)
        try:
            from cryptobot_lab.strategy import (
                EMAShortStrategy,
                ExhaustionReversalStrategy,
            )

            if config.id == "exhaustion_reversal":
                return ExhaustionReversalStrategy(self.db, self.engine)
            if config.id == "ema_short":
                return EMAShortStrategy(self.db, self.engine)
        except Exception as exc:
            self.logger.warning(f"Falha ao carregar estratégia {config.id}: {exc}")
        return None

    def _warm_up(self, strategy: EMATrendStrategy) -> Optional[Candle]:
        """
        Alimenta os indicadores com candles históricos para que a estratégia
        possa operar imediatamente (sem esperar ~50 candles de aquecimento).

        Retorna o último candle FECHADO (que ainda não entrou no warm-up),
        para ser avaliado em seguida por on_candle_closed.
        """
        if not self.market_client or not strategy.config:
            return None

        try:
            klines = self.market_client.get_klines(
                symbol=strategy.config.symbol,
                interval=strategy.config.timeframe or "5m",
                limit=250,
            )
        except Exception as e:
            self.logger.warning(f"Falha ao buscar histórico para warm-up: {e}")
            return None

        if len(klines) < 2:
            return None

        # klines[-1] ainda está formando; fechados = todos menos o último.
        closed = klines[:-1]
        warm = closed[:-1]  # deixa o último fechado para avaliação ao vivo

        for kline in warm:
            try:
                strategy.indicators.update(self._candle_from_kline(kline))
            except Exception as e:
                self.logger.warning(f"Falha ao aquecer indicadores: {e}")
                break

        self.logger.info(
            f"[{strategy.strategy_id}] Warm-up com {len(warm)} candles; "
            f"indicadores prontos={strategy.indicators.is_ready()}."
        )
        return self._candle_from_kline(closed[-1])

    @staticmethod
    def _candle_from_kline(kline) -> Candle:
        return Candle(
            timestamp=int(kline[0]),
            open=float(kline[1]),
            high=float(kline[2]),
            low=float(kline[3]),
            close=float(kline[4]),
            volume=float(kline[5]),
        )

    # ==================== LIFECYCLE ====================
    def start(self):
        """Inicia o motor em background thread."""
        if self.running:
            self.logger.warning("Motor já está rodando")
            return

        self.running = True
        self.thread = threading.Thread(
            target=self._run_loop, daemon=True, name="cryptobot-engine"
        )
        self.thread.start()
        self.logger.info("Background engine iniciado")
        self._notify_status()

    def stop(self):
        """Para o motor graciosamente."""
        if not self.running:
            return

        self.logger.info("Parando background engine...")
        self.running = False
        self._wake_event.set()  # acorda o loop imediatamente

        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=10)

        self.logger.info("Background engine parado")
        self._notify_status()

    def _run_loop(self):
        """Loop principal do motor."""
        self.logger.info("Loop principal iniciado")

        while self.running:
            loop_start = time.time()
            try:
                # 0. Reconcilia com o banco (ativa/desativa estratégias)
                self._sync_strategies()

                # 1. Atualiza preço atual (polling mais frequente)
                self._update_current_price()

                # 2. Verifica se deve processar novo candle (5min)
                self._check_and_process_candle()

                # 3. Atualiza stops em tempo real para posições abertas
                self._update_trailing_stops()

                # 4. Notifica status
                self._notify_status()
            except Exception as e:
                self.logger.exception(f"Erro no loop principal: {e}")
                time.sleep(5)  # Backoff em erro

            elapsed = time.time() - loop_start
            wait_time = max(1, self.poll_interval - elapsed)
            # Dorme, mas acorda na hora se uma estratégia mudar
            self._wake_event.wait(timeout=wait_time)
            self._wake_event.clear()

    # ==================== MERCADO ====================
    def _update_current_price(self):
        """Atualiza preço atual do BTC/USDT via API pública."""
        if not self.market_client:
            return

        try:
            ticker = self.market_client.get_symbol_ticker(symbol="BTCUSDT")
            price = float(ticker["price"])

            # No modo Demo, espelha o saldo real da conta a cada ~5 min.
            if time.time() - self._last_wallet_sync > 300:
                if self.engine.sync_wallet_from_demo(price) is not None:
                    self._last_wallet_sync = time.time()

            with self._lock:
                self.current_price = price
                self.last_price_update = time.time()

                # Atualiza preço nas posições abertas (inclusive desativadas)
                for strategy in list(self.strategies.values()):
                    if not strategy.position:
                        continue
                    try:
                        strategy.engine.update_position_price(strategy.strategy_id, price)
                        signal = strategy.on_price_update(price)
                        if signal.type == SignalType.CLOSE:
                            self.logger.info(
                                f"Stop loss atingido em tempo real: {signal.reason}"
                            )
                    except Exception as e:
                        self.logger.warning(f"Falha ao atualizar posição: {e}")

        except Exception as e:
            self.logger.warning(f"Falha ao atualizar preço: {e}")

    def _fetch_closed_candle(self) -> Optional[Candle]:
        """Busca o último candle de 5m já fechado da Binance."""
        if not self.market_client:
            return None

        try:
            klines = self.market_client.get_klines(
                symbol="BTCUSDT",
                interval="5m",
                limit=2,
            )
            if len(klines) >= 2:
                # O penúltimo é o candle fechado (o último ainda está formando)
                return self._candle_from_kline(klines[-2])
        except Exception as e:
            self.logger.warning(f"Falha ao buscar candle: {e}")

        return None

    def _check_and_process_candle(self):
        """Verifica se há um candle fechado novo e processa."""
        candle = self._fetch_closed_candle()
        if candle is None:
            return
        if candle.timestamp <= self.last_candle_time:
            return

        self.last_candle_time = candle.timestamp
        self._process_candle(candle)

    def _process_candle(self, candle: Candle):
        """Processa candle fechado em todas as estratégias do motor."""
        self.logger.debug(
            f"Processando candle: {candle.close} @ "
            f"{datetime.fromtimestamp(candle.timestamp / 1000)}"
        )

        with self._lock:
            for strategy_id, strategy in list(self.strategies.items()):
                # Já processou este candle (ex.: avaliação inicial ao ativar)?
                if candle.timestamp <= self._strategy_last_ts.get(strategy_id, 0):
                    continue
                try:
                    signal = strategy.on_candle_closed(candle)
                    self._strategy_last_ts[strategy_id] = candle.timestamp
                    if signal.type != SignalType.NONE:
                        self.logger.info(
                            f"[{strategy_id}] Sinal: {signal.type.value} "
                            f"@ {signal.price} - {signal.reason}"
                        )
                except Exception as e:
                    self.logger.exception(
                        f"Erro ao processar candle na estratégia {strategy_id}: {e}"
                    )

    def _update_trailing_stops(self):
        """Atualiza trailing stops em tempo real."""
        if not self.current_price:
            return

        with self._lock:
            for strategy in list(self.strategies.values()):
                if strategy.position and strategy.profit_protection_active:
                    try:
                        signal = strategy.on_price_update(self.current_price)
                        if signal.type == SignalType.UPDATE_STOP:
                            self.logger.debug(
                                f"Trailing stop atualizado: {signal.stop_price}"
                            )
                    except Exception as e:
                        self.logger.warning(f"Erro ao atualizar trailing stop: {e}")

    # ==================== STATUS ====================
    def _notify_status(self):
        """Notifica mudança de status via callback."""
        if self.on_status_change:
            try:
                status = self.get_status()
                self.on_status_change(status)
            except Exception as e:
                self.logger.warning(f"Erro ao notificar status: {e}")

    def get_status(self) -> dict:
        """Retorna status atual do motor."""
        with self._lock:
            strategies_status = {}
            for sid, strategy in self.strategies.items():
                status = strategy.get_status()
                status["entries_enabled"] = getattr(strategy, "entries_enabled", True)
                strategies_status[sid] = status

            return {
                "running": self.running,
                "current_price": self.current_price,
                "last_price_update": self.last_price_update,
                "last_candle_time": self.last_candle_time,
                "strategies": strategies_status,
                "wallet": self.db.load_wallet().__dict__,
            }

    # ==================== CONTROLE EXTERNO ====================
    def force_candle_check(self):
        """Força verificação de candle (útil para testes)."""
        self._check_and_process_candle()

    def reload_strategies(self):
        """Relê o banco e aplica ativações/desativações imediatamente."""
        self._sync_strategies()
        # Acorda o loop para ele já atualizar preço/posições
        self._wake_event.set()

    def _setup_signals(self):
        """Configura handlers para sinais de shutdown (somente thread principal)."""
        if threading.current_thread() is not threading.main_thread():
            return

        def signal_handler(signum, frame):
            self.logger.info(f"Sinal {signum} recebido, iniciando shutdown...")
            self.stop()
            sys.exit(0)

        try:
            signal.signal(signal.SIGINT, signal_handler)
            signal.signal(signal.SIGTERM, signal_handler)
        except (ValueError, OSError):
            # Ambiente sem suporte a sinais (ex.: thread/Windows especial)
            pass


def run_background_engine(db_path: str, poll_interval: int = 30):
    """
    Função principal para rodar o engine como processo standalone.

    Uso: python -m cryptobot_lab.background_engine
    """
    from pathlib import Path

    from cryptobot_lab.logging_setup import configure_logging
    from cryptobot_lab.paths import data_directory

    # Setup logging
    log_dir = data_directory() / "logs"
    logger = configure_logging(log_dir)

    # Carrega configurações
    db = Database(Path(db_path))
    db.initialize()
    settings = db.load_settings()

    if not settings.binance_api_key:
        logger.error("Nenhuma chave API configurada. Configure na UI primeiro.")
        return

    # Cria e inicia engine
    engine = BackgroundEngine(db, settings, poll_interval_seconds=poll_interval)
    engine._setup_signals()

    logger.info("=== CryptoBot Lab Background Engine ===")
    logger.info(f"Ambiente: {settings.binance_environment}")
    logger.info(f"Poll interval: {poll_interval}s")

    engine.start()

    # Mantém processo vivo
    try:
        while engine.running:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Interrupção do usuário")
    finally:
        engine.stop()
        logger.info("Engine finalizado")


if __name__ == "__main__":
    import sys as _sys

    from cryptobot_lab.paths import data_directory

    db_path = data_directory() / "cryptobot.sqlite3"
    poll_interval = int(_sys.argv[1]) if len(_sys.argv) > 1 else 30

    run_background_engine(str(db_path), poll_interval)
