"""Motor de trading em background - roda junto com a aplicação.

O motor reconcilia a cada ciclo o estado das estratégias no banco de dados:
- Estratégia ativada   -> passa a operar (entradas + gestão) imediatamente.
- Estratégia desativada -> para de abrir novas entradas, mas continua
  gerenciando uma posição que já esteja aberta (stop/trailing) até fechá-la.
"""

import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from cryptobot_lab.data.database import Database, Position, Settings
from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.simulation.cost_calculator import (
    BookTickerInfo,
    CommissionInfo,
    CostCalculator,
    DepthInfo,
)
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import SignalType, StrategyBase, build_strategy

try:
    import fcntl
except ImportError:  # Windows não tem fcntl
    fcntl = None

try:
    import msvcrt
except ImportError:  # Linux/macOS não têm msvcrt
    msvcrt = None


class EngineAlreadyRunningError(RuntimeError):
    """Outro motor já está rodando sobre o mesmo banco (B4.5)."""


def _lock_engine_file(lock_path: Path):
    """Trava exclusiva (não bloqueante) sobre o arquivo de trava.

    Devolve o arquivo aberto — manter aberto enquanto o motor viver; a
    trava é liberada ao fechar. Levanta EngineAlreadyRunningError se
    outro processo (ou este mesmo) já tiver a trava. Funciona no Linux
    (flock) e no Windows (msvcrt).
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = open(lock_path, "a+b")
    try:
        if fcntl is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            # O arquivo precisa ter ao menos 1 byte para travar no Windows.
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"lock")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:  # pragma: no cover - sem mecanismo de trava nesta plataforma
            raise RuntimeError("Trava de arquivo não suportada nesta plataforma.")
    except (BlockingIOError, OSError) as exc:
        lock_file.close()
        raise EngineAlreadyRunningError(
            "Outro motor do CryptoBot Lab já está rodando sobre este banco "
            f"({lock_path.parent}). Feche o outro app/motor antes de abrir "
            "outro — dois motores na mesma base abririam operações "
            "duplicadas."
        ) from exc
    return lock_file


def _unlock_engine_file(lock_file) -> None:
    """Libera a trava do motor e fecha o arquivo (idempotente)."""
    if lock_file is None:
        return
    try:
        if fcntl is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        elif msvcrt is not None:
            try:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        lock_file.close()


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
        poll_interval_seconds: int = 10,  # Verifica preço a cada 10s
        candle_interval_seconds: int = 300,  # 5 minutos
        on_status_change: Optional[Callable[[dict], None]] = None,
    ):
        self.db = database
        self.settings = settings
        self.poll_interval = poll_interval_seconds
        self.candle_interval = candle_interval_seconds
        self.on_status_change = on_status_change

        self.logger = logging.getLogger("cryptobot_lab.core.background_engine")

        # Cliente Binance para dados de mercado (público, não precisa de API key)
        self.market_client = None
        self._market_environment = settings.binance_environment
        self._init_market_client()

        # Engine de execução
        self.engine = ExecutionEngine(
            self.db,
            cost_calculator_factory=self._cost_calculator_for_symbol,
        )

        # Estratégias: uma instância por (estratégia, moeda) — chave
        # "trend_trail@BTCUSDT" (Lote 10 — Multi-moedas). Cada instância
        # tem seus próprios indicadores, posição e pausa pós-stop, então
        # uma moeda nunca interfere na outra.
        self.strategies: dict[str, StrategyBase] = {}
        # Último candle já processado por instância (evita processar 2x)
        self._strategy_last_ts: dict[str, int] = {}

        # Estado
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.last_candle_time = 0  # timestamp (ms) do último candle fechado processado
        self.last_price_update = 0
        self.current_price = 0.0
        self.current_prices: dict[str, float] = {}
        # Último candle processado por símbolo/timeframe (evita processar 2x)
        self._last_candle_time_by_stream: dict[tuple[str, str], int] = {}
        # Última busca de klines por símbolo/timeframe (ms): klines só são
        # buscadas perto do fechamento do candle (Lote 5).
        self._last_kline_fetch_ms: dict[tuple[str, str], int] = {}
        # Cache de custos simulados por símbolo: a comissão muda raramente
        # (TTL 1 h) e o último calculador bom serve de fallback quando a
        # Binance falha, em vez de calcular a operação com custo zero.
        self._cost_cache: dict[str, dict] = {}
        # Posições sem stop são avisadas uma vez no log (nunca devem existir).
        self._missing_stop_warned: set[int] = set()
        # Estratégias do banco sem código correspondente (avisar só uma vez).
        self._unknown_strategies_warned: set[str] = set()

        # Lock para thread safety
        self._lock = threading.RLock()
        # Permite acordar o loop na hora quando uma estratégia muda
        self._wake_event = threading.Event()

        # Trava exclusiva contra dois motores na mesma base (B4.5): o
        # arquivo fica ao lado do banco (engine.lock) e é liberado no
        # stop(). Sem ela, abrir o app duas vezes (ou app + motor avulso)
        # operaria a mesma base em duplicata.
        self._engine_lock_path = database.path.parent / "engine.lock"
        self._engine_lock_file = None
        self._engine_lock_file = _lock_engine_file(self._engine_lock_path)

        try:
            # Carrega o estado inicial (ativa estratégias habilitadas / recupera posições)
            self._sync_strategies()

            # Reconciliação inicial com a Binance, antes das primeiras entradas.
            self._last_reconcile = 0.0
            self._reconcile_on_startup()
        except Exception:
            self._release_engine_lock()
            raise

    def _release_engine_lock(self) -> None:
        """Libera a trava exclusiva do motor, se estiver com ela."""
        lock_file, self._engine_lock_file = self._engine_lock_file, None
        _unlock_engine_file(lock_file)

    def _reconcile_on_startup(self) -> None:
        """Reconciliação com a Binance Futures na inicialização (NF2).

        Fecha localmente posições que a Binance não tem mais e importa
        posições externas. Nunca envia ordens e nunca impede a subida do
        motor: qualquer falha só vira log. O resumo (fechamentos,
        importações, stops atualizados, alertas de saldo) é registrado no
        log; cada correção também fica em app_events.
        """
        try:
            settings = self.db.load_settings()
        except Exception:
            return
        if settings.execution_mode != "demo":
            return
        try:
            summary = self.engine.reconcile_futures_positions()
            self._log_reconcile_summary(summary, "inicial")
        except Exception:
            self.logger.exception(
                "Falha na reconciliação inicial; o motor continua sem ela."
            )
        finally:
            self._last_reconcile = time.time()

    def _log_reconcile_summary(self, summary: dict, when: str) -> None:
        """Registra no log o resumo da reconciliação (sem expor segredos)."""
        if not isinstance(summary, dict):
            return
        closed = len(summary.get("closed_locally") or [])
        imported = len(summary.get("imported_external") or [])
        stops = len(summary.get("stops_updated") or [])
        balance = len(summary.get("balance_alerts") or [])
        alerts = len(summary.get("alerts") or [])
        if summary.get("error") or summary.get("skipped"):
            self.logger.warning(
                "Reconciliação %s (%s): %s",
                when,
                summary.get("product", "?"),
                summary.get("error") or summary.get("reason"),
            )
            return
        self.logger.info(
            "Reconciliação %s (%s): %d fechada(s) localmente, %d importada(s), "
            "%d stop(s) atualizado(s), %d alerta(s) de saldo, %d alerta(s).",
            when,
            summary.get("product", "?"),
            closed,
            imported,
            stops,
            balance,
            alerts,
        )

    def _maybe_reconcile(self) -> None:
        """Reconciliação periódica (a cada 5 min, como o sync de carteira)."""
        if time.time() - self._last_reconcile <= 300:
            return
        self._last_reconcile = time.time()
        try:
            settings = self.settings
            if settings.execution_mode != "demo":
                return
            summary = self.engine.reconcile_futures_positions()
            self._log_reconcile_summary(summary, "periódica")
        except Exception:
            self.logger.exception("Falha na reconciliação periódica.")

    # Comissão da Binance muda raramente: vale reutilizar por 1 h sem
    # perguntar de novo. Livro e profundidade mudam a cada segundo e
    # continuam sendo buscados frescos a cada avaliação de custo.
    _COST_COMMISSION_TTL_SECONDS = 3600

    def _cost_calculator_for_symbol(self, symbol: str) -> CostCalculator | None:
        """Estima custos simulados com comissão e livro Futures atuais.

        Usa o cliente Futures: no Demo vale a chave do Demo validada; no
        Testnet, as chaves Futures próprias validadas. Sem conta validada,
        volta None e a operação simulada é calculada sem custos estimados.

        Cache (Lote 5): a comissão é reutilizada por 1 h; se a Binance
        falhar, volta o último calculador bom em vez de None — calcular
        com custos de segundos atrás é melhor do que calcular com custo
        zero em silêncio.
        """
        try:
            settings = self.db.load_settings()
            if settings.binance_environment == "demo":
                validated = (
                    settings.binance_connected
                    and settings.binance_api_key
                    and settings.binance_api_secret
                    and settings.binance_last_checked_at
                )
            else:
                validated = (
                    settings.futures_connected
                    and settings.futures_api_key
                    and settings.futures_api_secret
                    and settings.futures_last_checked_at
                )
            if not validated:
                return None

            from cryptobot_lab.exchange.futures_client import BinanceFuturesClient

            cached = self._cost_cache.get(symbol) or {}
            cached_calculator = cached.get("calculator")
            commission = cached.get("commission")
            commission_ts = float(cached.get("commission_ts") or 0.0)
            now = time.time()

            client = BinanceFuturesClient(settings, timeout=5)
            if commission is None or now - commission_ts >= self._COST_COMMISSION_TTL_SECONDS:
                commission_result = client.get_account_commission(symbol)
                if commission_result.get("success"):
                    commission = commission_result["data"]
                    commission_ts = now
                elif commission is None:
                    self.logger.warning(
                        "Custos simulados indisponíveis para %s; a operação será "
                        "calculada sem custos estimados.",
                        symbol,
                    )
                    return cached_calculator
                else:
                    self.logger.warning(
                        "Comissão indisponível para %s; usando a última comissão "
                        "conhecida.",
                        symbol,
                    )

            book_result = client.get_book_ticker(symbol)
            if not book_result.get("success"):
                if cached_calculator is not None:
                    self.logger.warning(
                        "Livro indisponível para %s; usando custos da última "
                        "leitura.",
                        symbol,
                    )
                else:
                    self.logger.warning(
                        "Custos simulados indisponíveis para %s; a operação será "
                        "calculada sem custos estimados.",
                        symbol,
                    )
                return cached_calculator

            book = book_result["data"]
            depth_result = client.get_depth(symbol)
            depth = None
            if depth_result.get("success"):
                raw_depth = depth_result["data"]
                depth = DepthInfo(
                    symbol=symbol,
                    bids=raw_depth["bids"],
                    asks=raw_depth["asks"],
                    estimate_avg_price=raw_depth["estimate_avg_price"],
                )

            calculator = CostCalculator(
                commission=CommissionInfo(
                    symbol=symbol,
                    maker_commission=commission["maker_commission"],
                    taker_commission=commission["taker_commission"],
                    buyer_commission=commission["buyer_commission"],
                    seller_commission=commission["seller_commission"],
                    discount_enabled_account=commission["discount_enabled_account"],
                    discount_enabled_symbol=commission["discount_enabled_symbol"],
                    discount_asset=commission["discount_asset"],
                    discount_rate=commission["discount_rate"],
                ),
                book_ticker=BookTickerInfo(
                    symbol=symbol,
                    bid_price=book["bid_price"],
                    bid_qty=book["bid_qty"],
                    ask_price=book["ask_price"],
                    ask_qty=book["ask_qty"],
                    spread=book["spread"],
                    spread_pct=book["spread_pct"],
                    mid_price=book["mid_price"],
                ),
                depth=depth,
            )
            self._cost_cache[symbol] = {
                "commission": commission,
                "commission_ts": commission_ts,
                "calculator": calculator,
            }
            return calculator
        except Exception:
            self.logger.exception(
                "Falha ao carregar custos simulados para %s; custos não serão estimados.",
                symbol,
            )
            return self._cost_cache.get(symbol, {}).get("calculator")

    def _init_market_client(self):
        """Inicializa cliente público no ambiente ativo (USD-M Futures)."""
        try:
            # Cliente sem autenticação para dados públicos
            from binance.client import Client

            environment_kwargs = (
                {"demo": True} if self.settings.binance_environment == "demo"
                else {"testnet": True}
            )
            self.market_client = Client(
                None,
                None,
                {"timeout": 15},
                ping=False,
                **environment_kwargs,
            )
            self._market_environment = self.settings.binance_environment
            # python-binance usa requests internamente; garantimos timeout padrão.
            if hasattr(self.market_client, "session"):
                self.market_client.session.request = self._wrap_requests_timeout(
                    self.market_client.session.request, 15
                )
        except Exception as e:
            self.logger.warning(f"Falha ao criar cliente de mercado público: {e}")
            self.market_client = None

    def _fetch_klines(self, symbol: str, timeframe: str, limit: int):
        """Busca candles no USD-M Futures."""
        return self.market_client.futures_klines(
            symbol=symbol, interval=timeframe, limit=limit
        )

    def _fetch_ticker(self, symbol: str):
        return self.market_client.futures_symbol_ticker(symbol=symbol)

    @staticmethod
    def _wrap_requests_timeout(original, timeout: int):
        def wrapped(method, url, **kwargs):
            kwargs.setdefault("timeout", timeout)
            return original(method, url, **kwargs)

        return wrapped

    @staticmethod
    def _strategy_key(strategy_id: str, symbol: str) -> str:
        """Chave de uma instância no motor: uma por (estratégia, moeda)."""
        return f"{strategy_id}@{symbol}"

    # ==================== SINCRONIZAÇÃO COM O BANCO ====================
    def _sync_strategies(self):
        """
        Reconcilia as instâncias do motor com o banco (Lote 10 — Multi-moedas).

        Uma instância por (estratégia, moeda) da lista configurada:

        - Ativada e robô ligado: cria (se preciso) e libera novas entradas.
        - Ativada e robô desligado: mantém indicadores quentes, sem entradas.
        - Desativada com posição aberta: mantém gestão, bloqueia novas entradas.
        - Desativada sem posição: remove do motor.
        - Moeda retirada da lista com posição aberta: continua sendo
          gerenciada (stop/trailing) até fechar, sem novas entradas.
        """
        with self._lock:
            try:
                settings = self.db.load_settings()
                bot_enabled = settings.bot_enabled
                configured_symbols = list(settings.symbols or ["BTCUSDT"])
                if (
                    settings.binance_environment != self._market_environment
                ):
                    self.settings = settings
                    self._init_market_client()
                else:
                    self.settings = settings
            except Exception:
                self.logger.exception(
                    "Falha ao ler o controle global; novas entradas bloqueadas."
                )
                bot_enabled = False
                configured_symbols = ["BTCUSDT"]

            try:
                configs = {config.id: config for config in self.db.load_strategies()}
            except Exception:
                self.logger.exception(
                    "Falha ao ler estratégias; novas entradas bloqueadas."
                )
                for strategy in self.strategies.values():
                    strategy.entries_enabled = False
                return

            # Posições abertas por (estratégia, moeda): moeda com posição
            # aberta continua sendo gerenciada mesmo fora da lista ou com
            # a estratégia desativada — o stop/trailing não pode parar.
            open_by_key: dict[str, Position] = {}
            try:
                for position in self.db.get_open_positions():
                    open_by_key[
                        self._strategy_key(position.strategy_id, position.symbol)
                    ] = position
            except Exception:
                self.logger.exception(
                    "Falha ao ler posições abertas; novas entradas bloqueadas."
                )
                open_by_key = {}

            wanted_keys: set[str] = set()
            for strategy_id, config in configs.items():
                open_symbols = sorted(
                    position.symbol
                    for position in open_by_key.values()
                    if position.strategy_id == strategy_id
                )
                if config.enabled:
                    # Moedas da lista + moedas com posição aberta (ex.:
                    # moeda retirada da lista com posição ainda aberta).
                    run_symbols = list(
                        dict.fromkeys(configured_symbols + open_symbols)
                    )
                else:
                    run_symbols = open_symbols
                for symbol in run_symbols:
                    key = self._strategy_key(strategy_id, symbol)
                    wanted_keys.add(key)
                    existing = self.strategies.get(key)
                    # Nova entrada só na moeda da lista, com estratégia
                    # ativada e robô ligado. Moeda fora da lista (só
                    # gestão de posição aberta) nunca abre entrada nova.
                    allow_entries = (
                        config.enabled
                        and bot_enabled
                        and symbol in configured_symbols
                    )
                    if existing is None:
                        existing = self._create_strategy(
                            config, entries_enabled=allow_entries, symbol=symbol
                        )
                        if existing is None:
                            continue
                        self.strategies[key] = existing
                    existing.entries_enabled = allow_entries
                    if not config.enabled or symbol not in configured_symbols:
                        # Gestão de posição aberta sem novas entradas:
                        # recarrega a posição só se mudou; evita resetar
                        # o trailing stop a cada ciclo de sincronização.
                        open_position = open_by_key.get(key)
                        if open_position is not None and (
                            existing.position is None
                            or existing.position.id != open_position.id
                        ):
                            existing.load_state()
                        self.logger.debug(
                            f"Estratégia {strategy_id} ({symbol}) sem novas "
                            "entradas: gerenciando posição aberta."
                        )

            # Remove instâncias que não existem mais (estratégia excluída,
            # moeda retirada da lista sem posição aberta, ...).
            for key in list(self.strategies):
                if key not in wanted_keys:
                    self.strategies.pop(key, None)
                    self._strategy_last_ts.pop(key, None)
                    self.logger.info(
                        f"Instância {key} removida do motor."
                    )

    def _create_strategy(self, config, entries_enabled: bool = True, symbol: str | None = None):
        """Cria uma instância da estratégia para uma moeda, aquece os indicadores e avalia o último candle."""
        strategy = self._build_strategy(config, symbol=symbol)
        if strategy is None:
            if config.id not in self._unknown_strategies_warned:
                self._unknown_strategies_warned.add(config.id)
                self.logger.warning(
                    f"Estratégia {config.id} existe no banco, mas não tem código "
                    "correspondente. Posições abertas dela continuam protegidas pelo stop."
                )
            return None
        strategy.entries_enabled = entries_enabled

        last_closed = self._warm_up(strategy)
        if last_closed is not None:
            try:
                signal = strategy.on_candle_closed(last_closed)
                key = self._strategy_key(strategy.strategy_id, strategy.symbol)
                self._strategy_last_ts[key] = last_closed.timestamp
                if signal.type != SignalType.NONE:
                    self.logger.info(
                        f"[{strategy.strategy_id} {strategy.symbol}] Sinal inicial: {signal.type.value} "
                        f"@ {signal.price} - {signal.reason}"
                    )
                    # A avaliação inicial também pode decidir uma entrada:
                    # ela é executada pelo motor, como no loop principal.
                    self._execute_signal(strategy, signal)
            except Exception as e:
                self.logger.exception(
                    f"Erro ao avaliar o último candle para {strategy.strategy_id} {strategy.symbol}: {e}"
                )

        return strategy

    def _build_strategy(self, config, symbol: str | None = None):
        try:
            return build_strategy(config.id, self.db, self.engine, symbol=symbol)
        except Exception as exc:
            self.logger.warning(f"Falha ao carregar estratégia {config.id}: {exc}")
            return None

    def _warm_up(self, strategy) -> Optional[Candle]:
        """
        Alimenta os indicadores com candles históricos para que a estratégia
        possa operar imediatamente (sem esperar ~50 candles de aquecimento).

        Retorna o último candle FECHADO (que ainda não entrou no warm-up),
        para ser avaliado em seguida por on_candle_closed.
        """
        if not self.market_client or not strategy.config:
            return None

        try:
            klines = self._fetch_klines(
                symbol=strategy.symbol,
                timeframe=strategy.config.timeframe or "5m",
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
            f"[{strategy.strategy_id} {strategy.symbol}] Warm-up com {len(warm)} candles; "
            f"indicadores prontos={strategy.indicators.is_ready()}."
        )
        self._warm_up_higher_timeframe(strategy)
        return self._candle_from_kline(closed[-1])

    def _warm_up_higher_timeframe(self, strategy) -> None:
        """Aquece o filtro de direção do timeframe superior (ex.: 15m)."""
        higher = getattr(strategy, "higher_timeframe", "")
        if not higher or not self.market_client or not strategy.config:
            return
        try:
            klines = self._fetch_klines(
                symbol=strategy.symbol,
                timeframe=higher,
                limit=250,
            )
        except Exception as e:
            self.logger.warning(
                f"Falha ao buscar histórico {higher} para {strategy.strategy_id} {strategy.symbol}: {e}"
            )
            return
        if len(klines) < 2:
            return
        closed = klines[:-1]
        for kline in closed:
            strategy.on_higher_timeframe_candle(self._candle_from_kline(kline))
        strategy._htf_last_ts = int(closed[-1][0])
        self.logger.info(
            f"[{strategy.strategy_id} {strategy.symbol}] Warm-up {higher} com {len(closed)} candles; "
            f"direção={getattr(strategy, '_htf_trend', '') or 'indefinida'}."
        )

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
        if self.running:
            self.logger.info("Parando background engine...")
            self.running = False
            self._wake_event.set()  # acorda o loop imediatamente

            if self.thread and self.thread.is_alive():
                self.thread.join(timeout=10)

            self.logger.info("Background engine parado")
            self._notify_status()
        # A trava é liberada mesmo sem o motor ter rodado (ex.: criado
        # e descartado sem start), para não bloquear o próximo motor.
        self._release_engine_lock()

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

                # 1b. Reconciliação periódica com a Binance (a cada 5 min).
                self._maybe_reconcile()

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
    def _tracked_symbols(self) -> list[str]:
        """Símbolos que precisam de preço: estratégias carregadas e posições abertas."""
        symbols = {strategy.symbol for strategy in self.strategies.values()}
        symbols.update(
            position.symbol
            for position in self.db.get_open_positions()
        )
        return sorted(symbols) or ["BTCUSDT"]

    def _update_current_price(self):
        """Atualiza o preço de cada símbolo acompanhado via API pública."""
        if not self.market_client:
            return

        prices: dict[str, float] = {}
        for symbol in self._tracked_symbols():
            try:
                ticker = self._fetch_ticker(symbol)
                prices[symbol] = float(ticker["price"])
            except Exception as e:
                self.logger.warning(f"Falha ao atualizar preço de {symbol}: {e}")

        if not prices:
            return

        with self._lock:
            self.current_prices.update(prices)
            self.current_price = prices.get("BTCUSDT") or next(iter(prices.values()))
            self.last_price_update = time.time()

            # Atualiza preço nas posições abertas (inclusive de estratégias desativadas).
            for position in self._open_positions():
                price = prices.get(position.symbol)
                if price is None:
                    continue
                self.engine.update_position_price(
                    position.strategy_id, price, symbol=position.symbol
                )

            # Stop é a última linha de defesa: roda a cada polling de preço,
            # inclusive entre candles.
            self._enforce_protective_stops(prices)

    def _open_positions(self) -> list[Position]:
        try:
            return self.db.get_open_positions()
        except Exception as exc:
            self.logger.warning(f"Falha ao ler posições abertas: {exc}")
            return []

    def _enforce_protective_stops(self, prices: dict[str, float]) -> None:
        """Fecha no mercado qualquer posição cujo stop já foi atingido."""
        for position in self._open_positions():
            if position.stop_price <= 0:
                if position.id not in self._missing_stop_warned:
                    self._missing_stop_warned.add(position.id)
                    self.logger.error(
                        f"Posição #{position.id} ({position.strategy_id}) está sem stop. "
                        "Ela não será aberta novamente nesse estado; feche manualmente."
                    )
                continue
            price = prices.get(position.symbol)
            if price is None:
                continue
            hit = (
                price <= position.stop_price
                if position.side == "long"
                else price >= position.stop_price
            )
            if hit:
                self._close_at_stop(position, price, "stop em tempo real")

    def _enforce_candle_stops(self, candle: Candle, symbol: str) -> None:
        """Executa stops tocados dentro do candle, mesmo que o polling não veja.

        O preço de execução é o stop; se o candle abrir além dele (gap), usa a
        abertura, que é o preço realista de uma ordem stop-market.
        """
        for position in self._open_positions():
            if position.symbol != symbol or position.stop_price <= 0:
                continue
            # Não aplica retroativamente um stop que a própria estratégia acabou
            # de mover com base neste candle (caso de warm-up no restart).
            strategy_key = self._strategy_key(position.strategy_id, position.symbol)
            if (
                strategy_key in self.strategies
                and candle.timestamp
                <= self._strategy_last_ts.get(strategy_key, 0)
            ):
                continue
            hit = (
                candle.low <= position.stop_price
                if position.side == "long"
                else candle.high >= position.stop_price
            )
            if not hit:
                continue
            fill = position.stop_price
            if position.side == "long" and candle.open < fill:
                fill = candle.open
            elif position.side == "short" and candle.open > fill:
                fill = candle.open
            self._close_at_stop(position, fill, "stop no candle", candle.timestamp)

    def _close_at_stop(
        self,
        position: Position,
        price: float,
        reason: str,
        candle_timestamp: int = 0,
    ) -> None:
        try:
            if position.side == "long":
                result = self.engine.execute_sell(
                    position.strategy_id,
                    position.symbol,
                    price,
                    close_position=True,
                )
            else:
                result = self.engine.execute_buy(
                    position.strategy_id,
                    position.symbol,
                    price,
                    quantity=position.quantity,
                )
        except Exception as exc:
            self.logger.exception(f"Falha ao executar stop da posição #{position.id}: {exc}")
            return

        if result.success:
            self.logger.info(
                f"Posição #{position.id} encerrada ({reason}) @ {price}: {result.message}"
            )
            self._missing_stop_warned.discard(position.id)
            strategy = self.strategies.get(
                self._strategy_key(position.strategy_id, position.symbol)
            )
            if strategy is not None:
                strategy.position = None
                # Lote 9 — Decisão 2: avisar o stop é o que marca a saída
                # (``_last_exit_ts`` + pausa de 2 candles) e grava a hora
                # do stop no banco. Sem isso, um stop de posição com
                # menos de 1 candle de vida passava despercebido e o robô
                # reentrava no mesmo candle (bug de 02/12).
                strategy.notify_stop_out(position.side, candle_timestamp)
        else:
            self.logger.error(
                f"Stop da posição #{position.id} não executou: {result.message}"
            )

    def _fetch_closed_candle(
        self, symbol: str = "BTCUSDT", timeframe: str = "5m"
    ) -> Optional[Candle]:
        """Busca o último candle já fechado do símbolo/timeframe."""
        if not self.market_client:
            return None

        try:
            klines = self._fetch_klines(
                symbol=symbol,
                timeframe=timeframe,
                limit=2,
            )
            if len(klines) >= 2:
                # O penúltimo é o candle fechado (o último ainda está formando)
                return self._candle_from_kline(klines[-2])
        except Exception as e:
            self.logger.warning(f"Falha ao buscar candle de {symbol} {timeframe}: {e}")

        return None

    @staticmethod
    def _timeframe_minutes(timeframe: str) -> int:
        value = (timeframe or "5m").strip().lower()
        try:
            if value.endswith("m"):
                return int(value[:-1])
            if value.endswith("h"):
                return int(value[:-1]) * 60
            if value.endswith("d"):
                return int(value[:-1]) * 1440
        except ValueError:
            pass
        return 5

    # Janela após o fechamento do candle em que ainda vale buscar klines
    # (cobre relógio local levemente adiantado e falha isolada de rede).
    _KLINE_FETCH_GRACE_MS = 120_000

    def _should_fetch_candle_stream(
        self, symbol: str, timeframe: str, now_ms: int
    ) -> bool:
        """True quando vale a pena buscar klines deste stream agora.

        Antes, cada ciclo de 10 s buscava klines de todos os streams
        (~12 chamadas/min), quase sempre devolvendo o mesmo candle já
        processado. Agora só se busca quando um candle novo pode ter
        fechado: logo após o fechamento, ou se faz mais de um timeframe
        inteiro sem buscar (rede de segurança para pausa da VM ou falha
        de rede na janela). Só os indicadores usam o candle fechado; a
        checagem de preço a cada 10 s e a de stop não mudam.
        """
        key = (symbol, timeframe)
        tf_ms = self._timeframe_minutes(timeframe) * 60_000
        if tf_ms <= 0:
            return True
        last_fetch = self._last_kline_fetch_ms.get(key, 0)
        if now_ms - last_fetch >= tf_ms:
            return True
        last_close_ms = (now_ms // tf_ms) * tf_ms
        if now_ms - last_close_ms > self._KLINE_FETCH_GRACE_MS:
            return False
        # O último candle fechado (pelo relógio) ainda não foi processado?
        last_closed_open_ms = last_close_ms - tf_ms
        return last_closed_open_ms > self._last_candle_time_by_stream.get(key, 0)

    def _check_and_process_candle(self):
        """Verifica se há candle fechado novo em cada símbolo/timeframe ativo."""
        streams = set()
        for strategy in self.strategies.values():
            streams.add((strategy.symbol, strategy.timeframe))
            higher = getattr(strategy, "higher_timeframe", "")
            if higher:
                streams.add((strategy.symbol, higher))
        # Timeframes maiores primeiro: o 15m define a direção antes do 5m.
        ordered = sorted(
            streams,
            key=lambda item: (-self._timeframe_minutes(item[1]), item[0], item[1]),
        )
        now_ms = int(time.time() * 1000)
        for symbol, timeframe in ordered:
            if not self._should_fetch_candle_stream(symbol, timeframe, now_ms):
                continue
            candle = self._fetch_closed_candle(symbol, timeframe)
            if candle is None:
                continue
            self._last_kline_fetch_ms[(symbol, timeframe)] = now_ms
            key = (symbol, timeframe)
            if candle.timestamp <= self._last_candle_time_by_stream.get(key, 0):
                continue

            self._last_candle_time_by_stream[key] = candle.timestamp
            self.last_candle_time = max(self.last_candle_time, candle.timestamp)
            self._process_candle(candle, symbol, timeframe)

    def _process_candle(
        self, candle: Candle, symbol: str = "BTCUSDT", timeframe: str = "5m"
    ):
        """Processa candle fechado: stops primeiro, depois as estratégias do par."""
        self.logger.debug(
            f"Processando candle {symbol} {timeframe}: {candle.close} @ "
            f"{datetime.fromtimestamp(candle.timestamp / 1000)}"
        )

        with self._lock:
            self._enforce_candle_stops(candle, symbol)

            # Atualiza primeiro o filtro de direção do timeframe superior.
            for strategy in list(self.strategies.values()):
                higher = getattr(strategy, "higher_timeframe", "")
                if strategy.symbol != symbol or higher != timeframe:
                    continue
                if candle.timestamp <= getattr(strategy, "_htf_last_ts", 0):
                    continue
                try:
                    strategy.on_higher_timeframe_candle(candle)
                    strategy._htf_last_ts = candle.timestamp
                except Exception as e:
                    self.logger.exception(
                        f"Erro ao atualizar filtro {higher} da estratégia "
                        f"{strategy.strategy_id}: {e}"
                    )

            for key, strategy in list(self.strategies.items()):
                if strategy.symbol != symbol or strategy.timeframe != timeframe:
                    continue
                # Já processou este candle (ex.: avaliação inicial ao ativar)?
                if candle.timestamp <= self._strategy_last_ts.get(key, 0):
                    continue
                try:
                    signal = strategy.on_candle_closed(candle)
                    self._strategy_last_ts[key] = candle.timestamp
                    if signal.type != SignalType.NONE:
                        self.logger.info(
                            f"[{strategy.strategy_id} {strategy.symbol}] Sinal: {signal.type.value} "
                            f"@ {signal.price} - {signal.reason}"
                        )
                    # Lote 8: a estratégia só decide; quem executa é o motor.
                    self._execute_signal(strategy, signal)
                except Exception as e:
                    self.logger.exception(
                        f"Erro ao processar candle na estratégia "
                        f"{strategy.strategy_id} {strategy.symbol}: {e}"
                    )

    def _execute_signal(self, strategy, signal) -> None:
        """Executa a decisão da estratégia (Lote 8).

        A estratégia só decide; o motor orquestra: o porteiro autoriza
        ou trava a entrada e o executor envia e confere. Sinais
        NONE/UPDATE_STOP não executam nada. Quando a entrada é
        confirmada, a estratégia é avisada (``confirm_entry``) para
        voltar a saber que tem posição aberta.
        """
        if signal.type not in (SignalType.BUY, SignalType.SELL, SignalType.CLOSE):
            return
        try:
            result = self.engine.execute_decision(
                strategy.strategy_id, strategy.symbol, signal
            )
        except Exception as exc:
            self.logger.exception(
                f"[{strategy.strategy_id}] Falha ao executar decisão "
                f"{signal.type.value}: {exc}"
            )
            return
        if result.success:
            if result.position is not None:
                strategy.confirm_entry(result.position)
            self.logger.info(
                f"[{strategy.strategy_id}] Decisão executada: "
                f"{signal.type.value} @ {signal.price} - {result.message}"
            )
        else:
            self.logger.warning(
                f"[{strategy.strategy_id}] Decisão não executada: {result.message}"
            )

    def _update_trailing_stops(self):
        """Atualiza trailing stops em tempo real para posições abertas."""
        if not self.current_prices:
            return

        with self._lock:
            for strategy in list(self.strategies.values()):
                if not strategy.position:
                    continue
                price = self.current_prices.get(strategy.symbol)
                if price is None:
                    continue
                try:
                    signal = strategy.on_price_update(price)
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
                strategies_status[sid] = strategy.get_status()

            return {
                "running": self.running,
                "current_price": self.current_price,
                "current_prices": dict(self.current_prices),
                "last_price_update": self.last_price_update,
                "last_candle_time": self.last_candle_time,
                "strategies": strategies_status,
                "wallet": self.db.load_wallet().__dict__,
            }

    # ==================== CONTROLE EXTERNO ====================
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


def run_background_engine(db_path: str, poll_interval: int = 10):
    """
    Função principal para rodar o engine como processo standalone.

    Uso: python -m cryptobot_lab.core.background_engine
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

    if not settings.effective_futures_api_key:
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
    poll_interval = int(_sys.argv[1]) if len(_sys.argv) > 1 else 10

    run_background_engine(str(db_path), poll_interval)
