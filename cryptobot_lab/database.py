"""Persistência SQLite local para configurações da integração Binance USD-M Futures Demo."""

import json
import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_connected: bool = False
    binance_last_checked_at: str = ""
    binance_environment: str = "demo"
    # Legado do Spot (sem uso desde a remoção do Spot): as chaves Testnet
    # Spot não servem para o Futures Testnet, que tem chaves próprias
    # (futures_api_key/secret). Os campos ficam no banco para não quebrar
    # bancos antigos, mas nada mais os lê ou escreve.
    binance_testnet_api_key: str = ""
    binance_testnet_api_secret: str = ""
    binance_testnet_connected: bool = False
    binance_testnet_last_checked_at: str = ""
    # "simulated": opera só na carteira local. "demo": envia ordens MARKET
    # para o ambiente de teste ativo (Binance Demo ou Testnet).
    execution_mode: str = "simulated"
    # Bot mestre ligado/desligado
    bot_enabled: bool = False
    binance_can_trade: bool = False
    binance_testnet_can_trade: bool = False
    execution_product: str = "usdm_futures"
    futures_api_key: str = ""
    futures_api_secret: str = ""
    futures_connected: bool = False
    futures_can_trade: bool = False
    futures_last_checked_at: str = ""
    # Regra de perda máxima do dia: limite = max(daily_loss_pct% do
    # patrimônio, daily_loss_profit_share_pct% do lucro já realizado no dia).
    daily_loss_pct: float = 2.0
    daily_loss_profit_share_pct: float = 50.0

    @property
    def effective_futures_api_key(self) -> str:
        """Chave usada no Futures.

        No Demo a chave do Demo vale para o Futures; no Testnet o Futures tem
        ambiente e chaves próprios. Uma chave Futures explícita tem prioridade.
        """
        explicit = self.futures_api_key.strip()
        if explicit:
            return explicit
        if self.binance_environment == "demo":
            return self.binance_api_key.strip()
        return ""

    @property
    def effective_futures_api_secret(self) -> str:
        explicit = self.futures_api_secret.strip()
        if explicit:
            return explicit
        if self.binance_environment == "demo":
            return self.binance_api_secret.strip()
        return ""

    def validate(self) -> None:
        if not isinstance(self.binance_api_key, str) or not isinstance(self.binance_api_secret, str):
            raise ValueError("As chaves da Binance devem ser texto válido.")
        if not isinstance(self.binance_connected, bool):
            raise ValueError("Status de conexão inválido.")
        if not isinstance(self.binance_can_trade, bool):
            raise ValueError("Permissão de negociação Binance inválida.")
        if not isinstance(self.binance_testnet_can_trade, bool):
            raise ValueError("Permissão de negociação Testnet inválida.")
        if not isinstance(self.futures_connected, bool):
            raise ValueError("Status de conexão Futures inválido.")
        if not isinstance(self.futures_can_trade, bool):
            raise ValueError("Permissão de negociação Futures inválida.")
        if self.binance_environment not in ("demo", "testnet"):
            raise ValueError("Ambiente da Binance inválido.")
        if self.execution_product not in ("usdm_futures",):
            raise ValueError("Produto de execução inválido.")
        api_key = self.binance_api_key.strip()
        api_secret = self.binance_api_secret.strip()
        if bool(api_key) != bool(api_secret):
            raise ValueError("Preencha API Key e API Secret juntos, ou deixe ambos vazios.")
        if api_key and len(api_key) < 20:
            raise ValueError("API Key deve ter pelo menos 20 caracteres.")
        if api_secret and len(api_secret) < 20:
            raise ValueError("API Secret deve ter pelo menos 20 caracteres.")
        if not api_key and self.binance_connected:
            raise ValueError("Não é possível marcar como conectado sem chaves configuradas.")
        if self.binance_can_trade and not self.binance_connected:
            raise ValueError("A permissão de negociação exige uma conexão validada.")
        
        testnet_key = self.binance_testnet_api_key.strip()
        testnet_secret = self.binance_testnet_api_secret.strip()
        if bool(testnet_key) != bool(testnet_secret):
            raise ValueError("Preencha Testnet API Key e Testnet API Secret juntos, ou deixe ambos vazios.")
        if testnet_key and len(testnet_key) < 20:
            raise ValueError("Testnet API Key deve ter pelo menos 20 caracteres.")
        if testnet_secret and len(testnet_secret) < 20:
            raise ValueError("Testnet API Secret deve ter pelo menos 20 caracteres.")
        if not testnet_key and self.binance_testnet_connected:
            raise ValueError("Não é possível marcar Testnet como conectado sem chaves configuradas.")
        if self.binance_testnet_can_trade and not self.binance_testnet_connected:
            raise ValueError("A permissão de negociação Testnet exige uma conexão validada.")
        futures_key = self.futures_api_key.strip()
        futures_secret = self.futures_api_secret.strip()
        if bool(futures_key) != bool(futures_secret):
            raise ValueError("Preencha as duas chaves Futures ou deixe ambas vazias.")
        if futures_key and len(futures_key) < 20:
            raise ValueError("Futures API Key deve ter pelo menos 20 caracteres.")
        if futures_secret and len(futures_secret) < 20:
            raise ValueError("Futures API Secret deve ter pelo menos 20 caracteres.")
        if not futures_key and self.futures_connected and not self.effective_futures_api_key:
            raise ValueError("Não é possível marcar Futures como conectado sem chaves.")
        if self.futures_can_trade and not self.futures_connected:
            raise ValueError("Permissão de negociação Futures exige conexão validada.")
        if self.execution_mode not in ("simulated", "demo"):
            raise ValueError("Modo de execução inválido.")
        for field_name, value in (
            ("daily_loss_pct", self.daily_loss_pct),
            ("daily_loss_profit_share_pct", self.daily_loss_profit_share_pct),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 <= float(value) <= 100
            ):
                raise ValueError(f"{field_name} deve ser um número entre 0 e 100.")


@dataclass(frozen=True)
class SimulatedWallet:
    """Carteira simulada independente da Binance."""
    initial_capital: float = 10000.0
    available_balance: float = 10000.0
    invested_capital: float = 0.0
    total_equity: float = 10000.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    updated_at: str = ""

    def validate(self) -> None:
        if self.initial_capital < 0:
            raise ValueError("Capital inicial não pode ser negativo.")
        if self.available_balance < 0:
            raise ValueError("Saldo disponível não pode ser negativo.")
        if self.invested_capital < 0:
            raise ValueError("Capital investido não pode ser negativo.")


@dataclass(frozen=True)
class Position:
    """Posição aberta simulada."""
    id: int = 0
    symbol: str = "BTCUSDT"
    side: str = "long"  # "long" ou "short"
    quantity: float = 0.0
    entry_price: float = 0.0
    avg_entry_price: float = 0.0
    current_price: float = 0.0
    stop_price: float = 0.0
    take_profit_price: float = 0.0
    strategy_id: str = ""
    status: str = "open"  # "open", "closed", "stopped"
    opened_at: str = ""
    closed_at: str = ""
    realized_pnl: float = 0.0
    fees_paid: float = 0.0
    # ID da ordem STOP_MARKET (algo) que protege a posição no Futures.
    exchange_stop_id: str = ""

    def validate(self) -> None:
        if self.side not in ("long", "short"):
            raise ValueError("Side deve ser 'long' ou 'short'.")
        if self.status not in ("open", "closed", "stopped"):
            raise ValueError("Status inválido.")
        if self.status == "open" and self.quantity <= 0:
            raise ValueError("Quantidade deve ser positiva para posição aberta.")


@dataclass(frozen=True)
class Trade:
    """Operação simulada executada."""
    id: int = 0
    position_id: int = 0
    symbol: str = "BTCUSDT"
    side: str = "buy"  # "buy" ou "sell"
    quantity: float = 0.0
    price: float = 0.0
    fee: float = 0.0
    spread_cost: float = 0.0
    slippage_cost: float = 0.0
    total_cost: float = 0.0
    is_entry: bool = True  # True = entrada, False = saída
    executed_at: str = ""
    strategy_id: str = ""
    cost_breakdown: str = ""  # JSON string
    # ID da ordem na Binance (quando o trade veio de uma execução/importação real).
    exchange_order_id: str = ""

    def validate(self) -> None:
        if self.side not in ("buy", "sell"):
            raise ValueError("Side deve ser 'buy' ou 'sell'.")
        if self.quantity <= 0:
            raise ValueError("Quantidade deve ser positiva.")
        if self.price <= 0:
            raise ValueError("Preço deve ser positivo.")


@dataclass(frozen=True)
class StrategyConfig:
    """Configuração de uma estratégia."""
    id: str = ""
    name: str = ""
    enabled: bool = False
    symbol: str = "BTCUSDT"
    timeframe: str = "5m"
    parameters: str = ""  # JSON string
    created_at: str = ""
    updated_at: str = ""


class Database:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _event(connection: sqlite3.Connection, kind: str, description: str) -> None:
        connection.execute(
            "INSERT INTO app_events (created_at, kind, description) VALUES (?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), kind, description),
        )

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    workspace_name TEXT NOT NULL DEFAULT 'CryptoBot Lab',
                    display_currency TEXT NOT NULL DEFAULT 'BRL',
                    history_limit INTEGER NOT NULL DEFAULT 100,
                    binance_api_key TEXT NOT NULL DEFAULT '',
                    binance_api_secret TEXT NOT NULL DEFAULT '',
                    binance_connected INTEGER NOT NULL DEFAULT 0,
                    binance_can_trade INTEGER NOT NULL DEFAULT 0,
                    binance_last_checked_at TEXT NOT NULL DEFAULT '',
                    binance_environment TEXT NOT NULL DEFAULT 'demo',
                    binance_testnet_api_key TEXT NOT NULL DEFAULT '',
                    binance_testnet_api_secret TEXT NOT NULL DEFAULT '',
                    binance_testnet_connected INTEGER NOT NULL DEFAULT 0,
                    binance_testnet_can_trade INTEGER NOT NULL DEFAULT 0,
                    binance_testnet_last_checked_at TEXT NOT NULL DEFAULT '',
                    execution_mode TEXT NOT NULL DEFAULT 'simulated',
                    bot_enabled INTEGER NOT NULL DEFAULT 0,
                    execution_product TEXT NOT NULL DEFAULT 'usdm_futures',
                    futures_api_key TEXT NOT NULL DEFAULT '',
                    futures_api_secret TEXT NOT NULL DEFAULT '',
                    futures_connected INTEGER NOT NULL DEFAULT 0,
                    futures_can_trade INTEGER NOT NULL DEFAULT 0,
                    futures_last_checked_at TEXT NOT NULL DEFAULT '',
                    daily_loss_pct REAL NOT NULL DEFAULT 2.0,
                    daily_loss_profit_share_pct REAL NOT NULL DEFAULT 50.0
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(settings)").fetchall()}
            had_environment = "binance_environment" in columns
            migrations = {
                "binance_api_key": "TEXT NOT NULL DEFAULT ''",
                "binance_api_secret": "TEXT NOT NULL DEFAULT ''",
                "binance_connected": "INTEGER NOT NULL DEFAULT 0",
                "binance_can_trade": "INTEGER NOT NULL DEFAULT 0",
                "binance_last_checked_at": "TEXT NOT NULL DEFAULT ''",
                "binance_environment": "TEXT NOT NULL DEFAULT 'demo'",
                "binance_testnet_api_key": "TEXT NOT NULL DEFAULT ''",
                "binance_testnet_api_secret": "TEXT NOT NULL DEFAULT ''",
                "binance_testnet_connected": "INTEGER NOT NULL DEFAULT 0",
                "binance_testnet_can_trade": "INTEGER NOT NULL DEFAULT 0",
                "binance_testnet_last_checked_at": "TEXT NOT NULL DEFAULT ''",
                "execution_mode": "TEXT NOT NULL DEFAULT 'simulated'",
                "bot_enabled": "INTEGER NOT NULL DEFAULT 0",
                "strategies_seeded": "INTEGER NOT NULL DEFAULT 0",
                "trend_trail_seeded": "INTEGER NOT NULL DEFAULT 0",
                "execution_product": "TEXT NOT NULL DEFAULT 'usdm_futures'",
                "futures_api_key": "TEXT NOT NULL DEFAULT ''",
                "futures_api_secret": "TEXT NOT NULL DEFAULT ''",
                "futures_connected": "INTEGER NOT NULL DEFAULT 0",
                "futures_can_trade": "INTEGER NOT NULL DEFAULT 0",
                "futures_last_checked_at": "TEXT NOT NULL DEFAULT ''",
                "daily_loss_pct": "REAL NOT NULL DEFAULT 2.0",
                "daily_loss_profit_share_pct": "REAL NOT NULL DEFAULT 50.0",
            }
            for column_name, column_def in migrations.items():
                if column_name not in columns:
                    connection.execute(f"ALTER TABLE settings ADD COLUMN {column_name} {column_def}")

            # Migração da remoção do Spot: bancos antigos guardam
            # execution_product='spot'. Sem isso, load_settings() rejeitaria
            # o banco e o app não abriria. Só muda o produto configurado:
            # NÃO converte posições — uma posição Spot aberta precisa ser
            # fechada na Binance antes de atualizar o app.
            if "execution_product" in {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(settings)"
                ).fetchall()
            }:
                migrated = connection.execute(
                    "UPDATE settings SET execution_product = 'usdm_futures' "
                    "WHERE execution_product = 'spot'"
                )
                if migrated.rowcount:
                    self._event(
                        connection,
                        "Sistema",
                        "Produto de execução migrado de Spot para USD-M Futures "
                        "(remoção do Spot).",
                    )

            # A linha de settings precisa existir antes do seed das estratégias.
            connection.execute(
                """INSERT OR IGNORE INTO settings
                   (id, workspace_name, display_currency, history_limit,
                    binance_api_key, binance_api_secret, binance_connected,
                    binance_last_checked_at, binance_environment)
                   VALUES (1, 'CryptoBot Lab', 'BRL', 100, '', '', 0, '', 'demo')"""
            )

            # Migração única para o Binance Demo: não limpa chaves Testnet existentes.
            if not had_environment:
                connection.execute(
                    """UPDATE settings
                       SET binance_environment = 'demo'
                       WHERE id = 1"""
                )

            connection.execute("""
                CREATE TABLE IF NOT EXISTS app_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    description TEXT NOT NULL
                )
            """)

            # Carteira simulada
            connection.execute("""
                CREATE TABLE IF NOT EXISTS simulated_wallet (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_capital REAL NOT NULL DEFAULT 10000.0,
                    available_balance REAL NOT NULL DEFAULT 10000.0,
                    invested_capital REAL NOT NULL DEFAULT 0.0,
                    total_equity REAL NOT NULL DEFAULT 10000.0,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    unrealized_pnl REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
            """)

            # Posições abertas/fechadas
            connection.execute("""
                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL DEFAULT 'BTCUSDT',
                    side TEXT NOT NULL DEFAULT 'long',
                    quantity REAL NOT NULL DEFAULT 0.0,
                    entry_price REAL NOT NULL DEFAULT 0.0,
                    avg_entry_price REAL NOT NULL DEFAULT 0.0,
                    current_price REAL NOT NULL DEFAULT 0.0,
                    stop_price REAL NOT NULL DEFAULT 0.0,
                    take_profit_price REAL NOT NULL DEFAULT 0.0,
                    strategy_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    opened_at TEXT NOT NULL DEFAULT '',
                    closed_at TEXT NOT NULL DEFAULT '',
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    fees_paid REAL NOT NULL DEFAULT 0.0,
                    exchange_stop_id TEXT NOT NULL DEFAULT ''
                )
            """)
            position_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(positions)").fetchall()
            }
            if "exchange_stop_id" not in position_columns:
                connection.execute(
                    "ALTER TABLE positions ADD COLUMN exchange_stop_id TEXT NOT NULL DEFAULT ''"
                )

            # Índice único parcial: no máximo UMA posição aberta por
            # estratégia (C10). Banco antigo com duplicata NÃO quebra a
            # inicialização: registra o problema (log + evento) e só
            # cria o índice quando estiver limpo.
            duplicates = connection.execute(
                "SELECT strategy_id, COUNT(*) AS total FROM positions "
                "WHERE status = 'open' GROUP BY strategy_id HAVING total > 1"
            ).fetchall()
            if duplicates:
                detail = ", ".join(
                    f"{row['strategy_id']} ({row['total']})" for row in duplicates
                )
                message = (
                    "Banco com mais de uma posição aberta para a mesma "
                    f"estratégia ({detail}); o índice único de posição "
                    "aberta NÃO foi criado. Feche as duplicatas "
                    "manualmente para ativar a proteção."
                )
                logger.warning(message)
                self._event(connection, "Sistema", message)
            else:
                try:
                    connection.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS "
                        "idx_positions_open_per_strategy "
                        "ON positions(strategy_id) WHERE status = 'open'"
                    )
                except sqlite3.IntegrityError:
                    message = (
                        "Não foi possível criar o índice único de posição "
                        "aberta por estratégia (duplicata no banco); a "
                        "proteção ficará inativa até as duplicatas serem "
                        "resolvidas."
                    )
                    logger.warning(message)
                    self._event(connection, "Sistema", message)

            # Histórico de trades
            connection.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    position_id INTEGER NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL DEFAULT 'BTCUSDT',
                    side TEXT NOT NULL DEFAULT 'buy',
                    quantity REAL NOT NULL DEFAULT 0.0,
                    price REAL NOT NULL DEFAULT 0.0,
                    fee REAL NOT NULL DEFAULT 0.0,
                    spread_cost REAL NOT NULL DEFAULT 0.0,
                    slippage_cost REAL NOT NULL DEFAULT 0.0,
                    total_cost REAL NOT NULL DEFAULT 0.0,
                    is_entry INTEGER NOT NULL DEFAULT 1,
                    executed_at TEXT NOT NULL DEFAULT '',
                    strategy_id TEXT NOT NULL DEFAULT '',
                    cost_breakdown TEXT NOT NULL DEFAULT '',
                    exchange_order_id TEXT NOT NULL DEFAULT ''
                )
            """)
            trade_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(trades)").fetchall()
            }
            if "exchange_order_id" not in trade_columns:
                connection.execute(
                    "ALTER TABLE trades ADD COLUMN exchange_order_id TEXT NOT NULL DEFAULT ''"
                )
            # Evita importar a mesma ordem da Binance mais de uma vez.
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_exchange_order "
                "ON trades(exchange_order_id) WHERE exchange_order_id <> ''"
            )

            # Configurações de estratégias
            connection.execute("""
                CREATE TABLE IF NOT EXISTS strategies (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL DEFAULT 'BTCUSDT',
                    timeframe TEXT NOT NULL DEFAULT '5m',
                    parameters TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
            """)

            # Inicializa carteira se não existir
            result = connection.execute(
                """INSERT OR IGNORE INTO simulated_wallet
                   (id, initial_capital, available_balance, invested_capital, total_equity, realized_pnl, unrealized_pnl, updated_at)
                   VALUES (1, 10000.0, 10000.0, 0.0, 10000.0, 0.0, 0.0, '')"""
            )
            if result.rowcount:
                self._event(connection, "Sistema", "Carteira simulada inicializada com 10000 USDT.")

            # Estratégias padrão são inseridas UMA vez. Depois disso, excluir
            # uma estratégia é definitivo: ela não volta no próximo start.
            seeded = connection.execute(
                "SELECT strategies_seeded FROM settings WHERE id = 1"
            ).fetchone()
            if not seeded or not seeded["strategies_seeded"]:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                defaults = [
                    (
                        "ema_flow",
                        "Fluxo de Médias & Trilho Dinâmico",
                        {
                            "ema_fast": 9,
                            "ema_slow": 21,
                            "atr_period": 14,
                            "volume_ma_period": 20,
                            "atr_multiplier_stop": 1.5,
                            "atr_multiplier_trailing": 2.0,
                            "risk_per_trade_pct": 2.0,
                            "max_position_pct": 15.0,
                        },
                    ),
                    (
                        "supertrend_sar",
                        "SuperTrend + MACD Fluxo Contínuo",
                        {
                            "super_trend_period": 10,
                            "super_trend_multiplier": 3.0,
                            "macd_fast": 12,
                            "macd_slow": 26,
                            "macd_signal": 9,
                            "atr_period": 14,
                            "atr_multiplier_stop": 1.5,
                            "risk_per_trade_pct": 2.0,
                            "max_position_pct": 15.0,
                        },
                    ),
                    (
                        "donchian_turtle",
                        "Rompimento Donchian + Chandelier Exit",
                        {
                            "donchian_period": 20,
                            "atr_period": 14,
                            "atr_multiplier_stop": 2.5,
                            "trailing_atr_multiplier": 1.5,
                            "risk_per_trade_pct": 2.0,
                            "max_position_pct": 15.0,
                        },
                    ),
                ]
                for strategy_id, name, params in defaults:
                    connection.execute(
                        """INSERT OR IGNORE INTO strategies
                           (id, name, enabled, symbol, timeframe, parameters, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            strategy_id,
                            name,
                            0,
                            "BTCUSDT",
                            "5m",
                            json.dumps(params),
                            now,
                            now,
                        ),
                    )
                connection.execute(
                    "UPDATE settings SET strategies_seeded = 1 WHERE id = 1"
                )
                self._event(connection, "Sistema", "Banco local inicializado.")

            # Estratégia principal nova: entra uma vez, mesmo em bancos antigos.
            # Depois disso, excluir continua sendo definitivo.
            trend_seeded = connection.execute(
                "SELECT trend_trail_seeded FROM settings WHERE id = 1"
            ).fetchone()
            if not trend_seeded or not trend_seeded["trend_trail_seeded"]:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                connection.execute(
                    """INSERT OR IGNORE INTO strategies
                       (id, name, enabled, symbol, timeframe, parameters, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "trend_trail",
                        "Trend Following 5m + Trailing ATR",
                        0,
                        "BTCUSDT",
                        "5m",
                        json.dumps(
                            {
                                "ema_fast": 21,
                                "ema_slow": 55,
                                "atr_period": 14,
                                "adx_period": 14,
                                "adx_threshold": 20.0,
                                "donchian_period": 20,
                                "higher_timeframe": "15m",
                                "htf_ema_fast": 21,
                                "htf_ema_slow": 55,
                                "htf_adx_period": 14,
                                "htf_adx_threshold": 20.0,
                                "atr_multiplier_stop": 2.0,
                                "trailing_atr_multiplier": 1.5,
                                "reverse_confirm_candles": 3,
                                "risk_per_trade_pct": 1.0,
                                "max_position_pct": 20.0,
                            }
                        ),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE settings SET trend_trail_seeded = 1 WHERE id = 1"
                )

    def load_settings(self) -> Settings:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM settings WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("As configurações locais não foram inicializadas.")
        keys = set(row.keys())
        settings = Settings(
            binance_api_key=row["binance_api_key"] if "binance_api_key" in keys else "",
            binance_api_secret=row["binance_api_secret"] if "binance_api_secret" in keys else "",
            binance_connected=bool(row["binance_connected"]) if "binance_connected" in keys else False,
            binance_can_trade=bool(row["binance_can_trade"]) if "binance_can_trade" in keys else False,
            binance_last_checked_at=row["binance_last_checked_at"] if "binance_last_checked_at" in keys else "",
            binance_environment=row["binance_environment"] if "binance_environment" in keys else "demo",
            binance_testnet_api_key=row["binance_testnet_api_key"] if "binance_testnet_api_key" in keys else "",
            binance_testnet_api_secret=row["binance_testnet_api_secret"] if "binance_testnet_api_secret" in keys else "",
            binance_testnet_connected=bool(row["binance_testnet_connected"]) if "binance_testnet_connected" in keys else False,
            binance_testnet_can_trade=bool(row["binance_testnet_can_trade"]) if "binance_testnet_can_trade" in keys else False,
            binance_testnet_last_checked_at=row["binance_testnet_last_checked_at"] if "binance_testnet_last_checked_at" in keys else "",
            execution_mode=row["execution_mode"] if "execution_mode" in keys else "simulated",
            bot_enabled=bool(row["bot_enabled"]) if "bot_enabled" in keys else False,
            execution_product=row["execution_product"] if "execution_product" in keys else "usdm_futures",
            futures_api_key=row["futures_api_key"] if "futures_api_key" in keys else "",
            futures_api_secret=row["futures_api_secret"] if "futures_api_secret" in keys else "",
            futures_connected=bool(row["futures_connected"]) if "futures_connected" in keys else False,
            futures_can_trade=bool(row["futures_can_trade"]) if "futures_can_trade" in keys else False,
            futures_last_checked_at=row["futures_last_checked_at"] if "futures_last_checked_at" in keys else "",
            daily_loss_pct=float(row["daily_loss_pct"]) if "daily_loss_pct" in keys else 2.0,
            daily_loss_profit_share_pct=float(row["daily_loss_profit_share_pct"]) if "daily_loss_profit_share_pct" in keys else 50.0,
        )
        settings.validate()
        return settings

    def save_settings(self, settings: Settings) -> None:
        settings.validate()
        clean_key = settings.binance_api_key.strip()
        clean_secret = settings.binance_api_secret.strip()
        clean_testnet_key = settings.binance_testnet_api_key.strip()
        clean_testnet_secret = settings.binance_testnet_api_secret.strip()
        clean_futures_key = settings.futures_api_key.strip()
        clean_futures_secret = settings.futures_api_secret.strip()
        with self.connection() as connection:
            current = connection.execute(
                """SELECT binance_environment, execution_mode, execution_product,
                          binance_api_key, binance_api_secret,
                          binance_testnet_api_key, binance_testnet_api_secret,
                          futures_api_key, futures_api_secret
                   FROM settings WHERE id = 1"""
            ).fetchone()
            if current is None:
                raise RuntimeError("As configurações locais não foram inicializadas.")

            requested_context = (
                settings.binance_environment,
                settings.execution_mode,
                settings.execution_product,
                clean_key,
                clean_secret,
                clean_testnet_key,
                clean_testnet_secret,
                clean_futures_key,
                clean_futures_secret,
            )
            current_context = tuple(current)
            if requested_context != current_context:
                open_position = connection.execute(
                    "SELECT 1 FROM positions WHERE status = 'open' LIMIT 1"
                ).fetchone()
                bot_enabled = connection.execute(
                    "SELECT bot_enabled FROM settings WHERE id = 1"
                ).fetchone()
                if open_position or (bot_enabled and bot_enabled["bot_enabled"]):
                    raise ValueError(
                        "Desative o robô e feche as posições antes de trocar ambiente, "
                        "produto, modo de execução ou chaves."
                    )

            connection.execute(
                """UPDATE settings
                   SET binance_api_key = ?,
                       binance_api_secret = ?,
                       binance_connected = ?,
                       binance_can_trade = ?,
                       binance_last_checked_at = ?,
                       binance_environment = ?,
                       binance_testnet_api_key = ?,
                       binance_testnet_api_secret = ?,
                       binance_testnet_connected = ?,
                       binance_testnet_can_trade = ?,
                       binance_testnet_last_checked_at = ?,
                        execution_mode = ?,
                        bot_enabled = ?,
                        execution_product = ?,
                        futures_api_key = ?,
                        futures_api_secret = ?,
                        futures_connected = ?,
                        futures_can_trade = ?,
                        futures_last_checked_at = ?,
                        daily_loss_pct = ?,
                        daily_loss_profit_share_pct = ?
                    WHERE id = 1""",
                (
                    clean_key,
                    clean_secret,
                    1 if settings.binance_connected else 0,
                    1 if settings.binance_can_trade else 0,
                    settings.binance_last_checked_at.strip(),
                    settings.binance_environment,
                    clean_testnet_key,
                    clean_testnet_secret,
                    1 if settings.binance_testnet_connected else 0,
                    1 if settings.binance_testnet_can_trade else 0,
                    settings.binance_testnet_last_checked_at.strip(),
                    settings.execution_mode,
                    1 if settings.bot_enabled else 0,
                    settings.execution_product,
                    clean_futures_key,
                    clean_futures_secret,
                    1 if settings.futures_connected else 0,
                    1 if settings.futures_can_trade else 0,
                    settings.futures_last_checked_at.strip(),
                    float(settings.daily_loss_pct),
                    float(settings.daily_loss_profit_share_pct),
                ),
            )
            if settings.binance_environment == "demo":
                product_name = "Binance Futures Demo"
            else:
                product_name = "Binance Futures Testnet"
            connected = settings.futures_connected
            status_text = "conectada" if connected else "desconectada"
            self._event(
                connection,
                "Configurações",
                f"Chaves da {product_name} atualizadas ({status_text}).",
            )

    def set_execution_mode(self, mode: str) -> None:
        """Define execução local simulada ou ordens no ambiente de teste ativo."""
        if mode not in ("simulated", "demo"):
            raise ValueError("Modo de execução inválido.")
        with self.connection() as connection:
            current = connection.execute(
                "SELECT execution_mode, binance_environment "
                "FROM settings WHERE id = 1"
            ).fetchone()
            if current is None:
                raise RuntimeError("As configurações locais não foram inicializadas.")
            if current["execution_mode"] != mode:
                open_position = connection.execute(
                    "SELECT 1 FROM positions WHERE status = 'open' LIMIT 1"
                ).fetchone()
                bot_enabled = connection.execute(
                    "SELECT bot_enabled FROM settings WHERE id = 1"
                ).fetchone()
                if open_position or (bot_enabled and bot_enabled["bot_enabled"]):
                    raise ValueError(
                        "Desative o robô e feche as posições antes de trocar o modo de execução."
                    )
            connection.execute(
                "UPDATE settings SET execution_mode = ? WHERE id = 1",
                (mode,),
            )
            environment_label = (
                "Binance Futures Demo"
                if current["binance_environment"] == "demo"
                else "Binance Futures Testnet"
            )
            label = (
                f"{environment_label} (ordens de teste)"
                if mode == "demo"
                else "carteira simulada local"
            )
            self._event(connection, "Configurações", f"Modo de execução alterado para {label}.")

    def set_bot_enabled(self, enabled: bool) -> None:
        """Liga/desliga o robô mestre."""
        with self.connection() as connection:
            connection.execute(
                "UPDATE settings SET bot_enabled = ? WHERE id = 1",
                (1 if enabled else 0,),
            )
            self._event(
                connection, "Configurações", f"Robô {'ativado' if enabled else 'desativado'}."
            )

    # ==================== CARTEIRA SIMULADA ====================
    def load_wallet(self) -> SimulatedWallet:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM simulated_wallet WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("Carteira simulada não inicializada.")
        keys = set(row.keys())
        wallet = SimulatedWallet(
            initial_capital=row["initial_capital"] if "initial_capital" in keys else 10000.0,
            available_balance=row["available_balance"] if "available_balance" in keys else 10000.0,
            invested_capital=row["invested_capital"] if "invested_capital" in keys else 0.0,
            total_equity=row["total_equity"] if "total_equity" in keys else 10000.0,
            realized_pnl=row["realized_pnl"] if "realized_pnl" in keys else 0.0,
            unrealized_pnl=row["unrealized_pnl"] if "unrealized_pnl" in keys else 0.0,
            updated_at=row["updated_at"] if "updated_at" in keys else "",
        )
        wallet.validate()
        return wallet

    def save_wallet(self, wallet: SimulatedWallet, *, record_event: bool = True) -> None:
        wallet.validate()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection() as connection:
            connection.execute(
                """UPDATE simulated_wallet
                   SET initial_capital = ?,
                       available_balance = ?,
                       invested_capital = ?,
                       total_equity = ?,
                       realized_pnl = ?,
                       unrealized_pnl = ?,
                       updated_at = ?
                   WHERE id = 1""",
                (
                    wallet.initial_capital,
                    wallet.available_balance,
                    wallet.invested_capital,
                    wallet.total_equity,
                    wallet.realized_pnl,
                    wallet.unrealized_pnl,
                    now,
                ),
            )
            if record_event:
                self._event(connection, "Carteira", "Carteira simulada atualizada.")

    def reset_wallet(self, initial_capital: float = 10000.0) -> SimulatedWallet:
        """Reseta a carteira para capital inicial."""
        wallet = SimulatedWallet(
            initial_capital=initial_capital,
            available_balance=initial_capital,
            invested_capital=0.0,
            total_equity=initial_capital,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.save_wallet(wallet)
        return wallet

    # ==================== POSIÇÕES ====================
    def create_position(self, position: Position) -> int:
        position.validate()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection() as connection:
            try:
                cursor = connection.execute(
                    """INSERT INTO positions
                       (symbol, side, quantity, entry_price, avg_entry_price, current_price,
                        stop_price, take_profit_price, strategy_id, status, opened_at, closed_at,
                        realized_pnl, fees_paid, exchange_stop_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        position.symbol,
                        position.side,
                        position.quantity,
                        position.entry_price,
                        position.avg_entry_price,
                        position.current_price,
                        position.stop_price,
                        position.take_profit_price,
                        position.strategy_id,
                        position.status,
                        now,
                        position.closed_at,
                        position.realized_pnl,
                        position.fees_paid,
                        position.exchange_stop_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # Índice único parcial (C10): já existe posição aberta
                # para esta estratégia. Erro claro, sem criar duplicata.
                raise ValueError(
                    "Já existe uma posição aberta para a estratégia "
                    f"'{position.strategy_id}' ({position.symbol}); a "
                    "segunda posição não foi criada. Feche a posição "
                    "aberta antes de abrir outra."
                ) from exc
            self._event(connection, "Posição", f"Nova posição {position.side} {position.symbol} aberta.")
            return cursor.lastrowid

    def update_position(self, position: Position) -> None:
        position.validate()
        with self.connection() as connection:
            connection.execute(
                """UPDATE positions
                   SET symbol = ?,
                       side = ?,
                       quantity = ?,
                       entry_price = ?,
                       avg_entry_price = ?,
                       current_price = ?,
                       stop_price = ?,
                       take_profit_price = ?,
                       strategy_id = ?,
                       status = ?,
                       opened_at = ?,
                       closed_at = ?,
                       realized_pnl = ?,
                       fees_paid = ?,
                       exchange_stop_id = ?
                   WHERE id = ?""",
                (
                    position.symbol,
                    position.side,
                    position.quantity,
                    position.entry_price,
                    position.avg_entry_price,
                    position.current_price,
                    position.stop_price,
                    position.take_profit_price,
                    position.strategy_id,
                    position.status,
                    position.opened_at,
                    position.closed_at,
                    position.realized_pnl,
                    position.fees_paid,
                    position.exchange_stop_id,
                    position.id,
                ),
            )
            if position.status in ("closed", "stopped"):
                self._event(connection, "Posição", f"Posição {position.id} {position.status}.")

    @staticmethod
    def _position_from_row(row: sqlite3.Row) -> Position:
        keys = set(row.keys())
        return Position(
            id=row["id"],
            symbol=row["symbol"],
            side=row["side"],
            quantity=row["quantity"],
            entry_price=row["entry_price"],
            avg_entry_price=row["avg_entry_price"],
            current_price=row["current_price"],
            stop_price=row["stop_price"],
            take_profit_price=row["take_profit_price"],
            strategy_id=row["strategy_id"],
            status=row["status"],
            opened_at=row["opened_at"],
            closed_at=row["closed_at"],
            realized_pnl=row["realized_pnl"],
            fees_paid=row["fees_paid"],
            exchange_stop_id=(
                row["exchange_stop_id"] if "exchange_stop_id" in keys else ""
            ),
        )

    def get_open_position(self, strategy_id: str) -> Position | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM positions WHERE strategy_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                (strategy_id,)
            ).fetchone()
        if row is None:
            return None
        return self._position_from_row(row)

    def has_open_position_for_symbol(self, symbol: str, exclude_strategy_id: str = "") -> bool:
        """Verifica se existe qualquer posição aberta para o símbolo (trava global de 1 posição por símbolo)."""
        with self.connection() as connection:
            if exclude_strategy_id:
                row = connection.execute(
                    "SELECT 1 FROM positions WHERE symbol = ? AND status = 'open' AND strategy_id <> ? LIMIT 1",
                    (symbol, exclude_strategy_id),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT 1 FROM positions WHERE symbol = ? AND status = 'open' LIMIT 1",
                    (symbol,),
                ).fetchone()
        return row is not None

    def close_all_open_positions(self) -> int:
        """Encerra localmente todas as posições abertas (sem enviar ordens)."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection() as connection:
            cursor = connection.execute(
                "UPDATE positions SET status = 'closed', quantity = 0.0, closed_at = ? "
                "WHERE status = 'open'",
                (now,),
            )
            if cursor.rowcount:
                self._event(
                    connection,
                    "Posição",
                    f"{cursor.rowcount} posição(ões) encerrada(s) localmente para troca de modo.",
                )
            return cursor.rowcount

    def get_position(self, position_id: int) -> Position | None:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()
        if row is None:
            return None
        return self._position_from_row(row)

    def get_all_positions(self, strategy_id: str | None = None) -> list[Position]:
        with self.connection() as connection:
            if strategy_id:
                rows = connection.execute(
                    "SELECT * FROM positions WHERE strategy_id = ? ORDER BY id DESC",
                    (strategy_id,)
                ).fetchall()
            else:
                rows = connection.execute("SELECT * FROM positions ORDER BY id DESC").fetchall()
        positions = []
        for row in rows:
            positions.append(self._position_from_row(row))
        return positions

    # ==================== TRADES ====================
    def create_trade(self, trade: Trade) -> int:
        trade.validate()
        cost_breakdown_json = json.dumps(trade.cost_breakdown) if trade.cost_breakdown else ""
        with self.connection() as connection:
            cursor = connection.execute(
                """INSERT INTO trades
                   (position_id, symbol, side, quantity, price, fee, spread_cost,
                    slippage_cost, total_cost, is_entry, executed_at, strategy_id,
                    cost_breakdown, exchange_order_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    trade.position_id,
                    trade.symbol,
                    trade.side,
                    trade.quantity,
                    trade.price,
                    trade.fee,
                    trade.spread_cost,
                    trade.slippage_cost,
                    trade.total_cost,
                    1 if trade.is_entry else 0,
                    trade.executed_at,
                    trade.strategy_id,
                    cost_breakdown_json,
                    trade.exchange_order_id,
                ),
            )
            self._event(connection, "Trade", f"Trade {trade.side} {trade.symbol} @ {trade.price} registrado.")
            return cursor.lastrowid

    def get_trades_for_position(self, position_id: int) -> list[Trade]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM trades WHERE position_id = ? ORDER BY id",
                (position_id,)
            ).fetchall()
        trades = []
        for row in rows:
            keys = set(row.keys())
            cb = row["cost_breakdown"]
            cost_breakdown = json.loads(cb) if cb else ""
            trades.append(Trade(
                id=row["id"],
                position_id=row["position_id"],
                symbol=row["symbol"],
                side=row["side"],
                quantity=row["quantity"],
                price=row["price"],
                fee=row["fee"],
                spread_cost=row["spread_cost"],
                slippage_cost=row["slippage_cost"],
                total_cost=row["total_cost"],
                is_entry=bool(row["is_entry"]),
                executed_at=row["executed_at"],
                strategy_id=row["strategy_id"],
                cost_breakdown=cost_breakdown,
                exchange_order_id=row["exchange_order_id"] if "exchange_order_id" in keys else "",
            ))
        return trades

    def get_all_trades(self, strategy_id: str | None = None, limit: int = 100) -> list[Trade]:
        with self.connection() as connection:
            if strategy_id:
                rows = connection.execute(
                    "SELECT * FROM trades WHERE strategy_id = ? ORDER BY id DESC LIMIT ?",
                    (strategy_id, limit)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM trades ORDER BY id DESC LIMIT ?",
                    (limit,)
                ).fetchall()
        trades = []
        for row in rows:
            keys = set(row.keys())
            cb = row["cost_breakdown"]
            cost_breakdown = json.loads(cb) if cb else ""
            trades.append(Trade(
                id=row["id"],
                position_id=row["position_id"],
                symbol=row["symbol"],
                side=row["side"],
                quantity=row["quantity"],
                price=row["price"],
                fee=row["fee"],
                spread_cost=row["spread_cost"],
                slippage_cost=row["slippage_cost"],
                total_cost=row["total_cost"],
                is_entry=bool(row["is_entry"]),
                executed_at=row["executed_at"],
                strategy_id=row["strategy_id"],
                cost_breakdown=cost_breakdown,
                exchange_order_id=row["exchange_order_id"] if "exchange_order_id" in keys else "",
            ))
        return trades

    def import_exchange_trades(self, trades: list[Trade]) -> int:
        """Importa ordens da Binance, ignorando IDs já registrados.

        Retorna quantas ordens novas foram gravadas.
        """
        if not trades:
            return 0

        imported = 0
        with self.connection() as connection:
            existing: set[str] = set()
            existing_raw: set[str] = set()
            rows = connection.execute(
                "SELECT exchange_order_id, cost_breakdown FROM trades "
                "WHERE exchange_order_id <> '' OR cost_breakdown <> ''"
            ).fetchall()
            for row in rows:
                order_id = (row["exchange_order_id"] or "").strip()
                if order_id:
                    existing.add(order_id)
                    continue
                # Registros antigos sem exchange_order_id: reconstrói a chave
                # a partir do breakdown, quando possível.
                try:
                    breakdown = json.loads(row["cost_breakdown"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(breakdown, dict) or not breakdown.get("order_id"):
                    continue
                raw_id = str(breakdown["order_id"])
                mode = str(breakdown.get("mode", "")).strip().lower()
                if mode in ("demo", "testnet"):
                    existing.add(f"{mode}:{raw_id}")
                else:
                    existing_raw.add(raw_id)

            for trade in trades:
                order_id = (trade.exchange_order_id or "").strip()
                raw_id = order_id.split(":", 1)[-1] if order_id else ""
                # Deduplica pelo ID prefixado (demo:/testnet:) e também pelo ID
                # cru de registros legados sem ambiente.
                if order_id and (order_id in existing or raw_id in existing_raw):
                    continue
                trade.validate()
                cost_breakdown_json = (
                    json.dumps(trade.cost_breakdown) if trade.cost_breakdown else ""
                )
                connection.execute(
                    """INSERT INTO trades
                       (position_id, symbol, side, quantity, price, fee, spread_cost,
                        slippage_cost, total_cost, is_entry, executed_at, strategy_id,
                        cost_breakdown, exchange_order_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        trade.position_id,
                        trade.symbol,
                        trade.side,
                        trade.quantity,
                        trade.price,
                        trade.fee,
                        trade.spread_cost,
                        trade.slippage_cost,
                        trade.total_cost,
                        1 if trade.is_entry else 0,
                        trade.executed_at,
                        trade.strategy_id,
                        cost_breakdown_json,
                        order_id,
                    ),
                )
                if order_id:
                    existing.add(order_id)
                imported += 1

            if imported:
                self._event(
                    connection,
                    "Trade",
                    f"{imported} ordem(ns) da Binance importada(s) para o histórico.",
                )
        return imported

    # ==================== ESTRATÉGIAS ====================
    def load_strategies(self) -> list[StrategyConfig]:
        with self.connection() as connection:
            rows = connection.execute("SELECT * FROM strategies ORDER BY id").fetchall()
        strategies = []
        for row in rows:
            keys = set(row.keys())
            strategies.append(StrategyConfig(
                id=row["id"],
                name=row["name"],
                enabled=bool(row["enabled"]),
                symbol=row["symbol"],
                timeframe=row["timeframe"],
                parameters=row["parameters"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            ))
        return strategies

    def get_strategy(self, strategy_id: str) -> StrategyConfig | None:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM strategies WHERE id = ?", (strategy_id,)).fetchone()
        if row is None:
            return None
        keys = set(row.keys())
        return StrategyConfig(
            id=row["id"],
            name=row["name"],
            enabled=bool(row["enabled"]),
            symbol=row["symbol"],
            timeframe=row["timeframe"],
            parameters=row["parameters"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def save_strategy(self, strategy: StrategyConfig) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO strategies
                   (id, name, enabled, symbol, timeframe, parameters, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    strategy.id,
                    strategy.name,
                    1 if strategy.enabled else 0,
                    strategy.symbol,
                    strategy.timeframe,
                    strategy.parameters,
                    strategy.created_at or now,
                    now,
                ),
            )
            self._event(connection, "Estratégia", f"Estratégia {strategy.id} salva ({'ativada' if strategy.enabled else 'desativada'}).")

    def toggle_strategy(self, strategy_id: str, enabled: bool) -> StrategyConfig | None:
        strategy = self.get_strategy(strategy_id)
        if strategy is None:
            return None
        new_strategy = StrategyConfig(
            id=strategy.id,
            name=strategy.name,
            enabled=enabled,
            symbol=strategy.symbol,
            timeframe=strategy.timeframe,
            parameters=strategy.parameters,
            created_at=strategy.created_at,
            updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.save_strategy(new_strategy)
        return new_strategy

    def delete_strategy(self, strategy_id: str) -> bool:
        """Remove a estratégia do banco. Não toca em posições nem trades já gravados."""
        with self.connection() as connection:
            cursor = connection.execute(
                "DELETE FROM strategies WHERE id = ?", (strategy_id,)
            )
            if cursor.rowcount:
                self._event(
                    connection,
                    "Estratégia",
                    f"Estratégia {strategy_id} excluída.",
                )
            return cursor.rowcount > 0
