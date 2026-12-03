"""Motor de trading em background - roda independentemente do dashboard."""

import json
import logging
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from cryptobot_lab.binance_client import BinanceClient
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
        self._load_strategies()
        
        # Estado
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.last_candle_time = 0
        self.last_price_update = 0
        self.current_price = 0.0
        
        # Lock para thread safety
        self._lock = threading.RLock()
        
        # Setup signal handlers para shutdown gracioso
        self._setup_signals()
    
    def _init_market_client(self):
        """Inicializa cliente para dados de mercado público."""
        try:
            # Cliente sem autenticação para dados públicos
            from binance.client import Client
            self.market_client = Client(None, None, {"timeout": 20})
        except Exception as e:
            self.logger.warning(f"Falha ao criar cliente de mercado público: {e}")
            self.market_client = None
    
    def _load_strategies(self):
        """Carrega estratégias ativas do banco."""
        strategies = self.db.load_strategies()
        for config in strategies:
            if config.enabled:
                if config.id == "ema_trend":
                    strategy = EMATrendStrategy(self.db, self.engine)
                    self.strategies[config.id] = strategy
                    self.logger.info(f"Estratégia carregada: {config.name} ({config.id})")
    
    def _setup_signals(self):
        """Configura handlers para sinais de shutdown."""
        def signal_handler(signum, frame):
            self.logger.info(f"Sinal {signum} recebido, iniciando shutdown...")
            self.stop()
            sys.exit(0)
        
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
    
    def start(self):
        """Inicia o motor em background thread."""
        if self.running:
            self.logger.warning("Motor já está rodando")
            return
        
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.logger.info("Background engine iniciado")
        self._notify_status()
    
    def stop(self):
        """Para o motor graciosamente."""
        if not self.running:
            return
        
        self.logger.info("Parando background engine...")
        self.running = False
        
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=10)
        
        self.logger.info("Background engine parado")
        self._notify_status()
    
    def _run_loop(self):
        """Loop principal do motor."""
        self.logger.info("Loop principal iniciado")
        
        while self.running:
            try:
                loop_start = time.time()
                
                # 1. Atualiza preço atual (polling mais frequente)
                self._update_current_price()
                
                # 2. Verifica se deve processar novo candle (5min)
                self._check_and_process_candle()
                
                # 3. Atualiza stops em tempo real para posições abertas
                self._update_trailing_stops()
                
                # 4. Notifica status
                self._notify_status()
                
                # Sleep até próximo ciclo
                elapsed = time.time() - loop_start
                sleep_time = max(1, self.poll_interval - elapsed)
                time.sleep(sleep_time)
                
            except Exception as e:
                self.logger.exception(f"Erro no loop principal: {e}")
                time.sleep(5)  # Backoff em erro
    
    def _update_current_price(self):
        """Atualiza preço atual do BTC/USDT via API pública."""
        if not self.market_client:
            return
        
        try:
            ticker = self.market_client.get_symbol_ticker(symbol="BTCUSDT")
            price = float(ticker["price"])
            
            with self._lock:
                self.current_price = price
                self.last_price_update = time.time()
            
            # Atualiza preço nas posições abertas
            for strategy in self.strategies.values():
                if strategy.position:
                    strategy.engine.update_position_price(strategy.strategy_id, price)
                    # Verifica stop loss em tempo real
                    signal = strategy.on_price_update(price)
                    if signal.type == SignalType.CLOSE:
                        self.logger.info(f"Stop loss atingido em tempo real: {signal.reason}")
                        
        except Exception as e:
            self.logger.warning(f"Falha ao atualizar preço: {e}")
    
    def _check_and_process_candle(self):
        """Verifica se fechou um novo candle de 5min e processa."""
        now = time.time()
        
        # Alinha ao intervalo de 5 minutos (300s)
        current_candle_start = int(now / self.candle_interval) * self.candle_interval
        
        if current_candle_start > self.last_candle_time:
            # Novo candle fechado
            self.last_candle_time = current_candle_start
            
            # Busca dados do candle fechado
            candle = self._fetch_closed_candle(current_candle_start)
            if candle:
                self._process_candle(candle)
    
    def _fetch_closed_candle(self, candle_start_time: int) -> Optional[Candle]:
        """Busca candle fechado da Binance."""
        if not self.market_client:
            return None
        
        try:
            # Busca klines - limit=1 para o candle específico
            klines = self.market_client.get_klines(
                symbol="BTCUSDT",
                interval="5m",
                limit=2,  # Pega 2 para garantir que temos o fechado
            )
            
            if len(klines) >= 2:
                # O penúltimo é o candle fechado (último ainda está formando)
                k = klines[-2]
                return Candle(
                    timestamp=k[0],  # open time
                    open=float(k[1]),
                    high=float(k[2]),
                    low=float(k[3]),
                    close=float(k[4]),
                    volume=float(k[5]),
                )
        except Exception as e:
            self.logger.warning(f"Falha ao buscar candle: {e}")
        
        return None
    
    def _process_candle(self, candle: Candle):
        """Processa candle fechado em todas as estratégias ativas."""
        self.logger.debug(f"Processando candle: {candle.close} @ {datetime.fromtimestamp(candle.timestamp/1000)}")
        
        for strategy_id, strategy in self.strategies.items():
            try:
                if strategy.config.enabled:
                    signal = strategy.on_candle_closed(candle)
                    if signal.type != SignalType.NONE:
                        self.logger.info(f"[{strategy_id}] Sinal: {signal.type.value} @ {signal.price} - {signal.reason}")
            except Exception as e:
                self.logger.exception(f"Erro ao processar candle na estratégia {strategy_id}: {e}")
    
    def _update_trailing_stops(self):
        """Atualiza trailing stops em tempo real."""
        if not self.current_price:
            return
        
        for strategy in self.strategies.values():
            if strategy.position and strategy.profit_protection_active:
                try:
                    signal = strategy.on_price_update(self.current_price)
                    if signal.type == SignalType.UPDATE_STOP:
                        self.logger.debug(f"Trailing stop atualizado: {signal.stop_price}")
                except Exception as e:
                    self.logger.warning(f"Erro ao atualizar trailing stop: {e}")
    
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
                "last_price_update": self.last_price_update,
                "last_candle_time": self.last_candle_time,
                "strategies": strategies_status,
                "wallet": self.db.load_wallet().__dict__,
            }
    
    def force_candle_check(self):
        """Força verificação de candle (útil para testes)."""
        self._check_and_process_candle()
    
    def reload_strategies(self):
        """Recarrega estratégias do banco (após mudança na UI)."""
        with self._lock:
            self.strategies.clear()
            self._load_strategies()


def run_background_engine(db_path: str, poll_interval: int = 30):
    """
    Função principal para rodar o engine como processo standalone.
    
    Uso: python -m cryptobot_lab.background_engine
    """
    from cryptobot_lab.paths import data_directory
    from cryptobot_lab.logging_setup import configure_logging
    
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
    import sys
    from cryptobot_lab.paths import data_directory
    
    db_path = data_directory() / "cryptobot.sqlite3"
    poll_interval = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    
    run_background_engine(str(db_path), poll_interval)