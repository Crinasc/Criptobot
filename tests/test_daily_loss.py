"""Testes da regra de perda máxima do dia (limite diário) e da trava de entradas.

Regra aprovada: limite do dia = max(2% do patrimônio total, 50% do lucro
já realizado no dia). Quando a perda do dia atinge o limite, novas
entradas são bloqueadas até o fim do dia (UTC); posições abertas continuam
podendo ser fechadas.
"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptobot_lab.daily_loss import (
    daily_limit_hit,
    daily_loss_limit,
    daily_loss_so_far,
    daily_loss_status,
    realized_pnl_today_utc,
)
from cryptobot_lab.database import Database, Position, Settings, Trade
from cryptobot_lab.engine import ExecutionEngine
from cryptobot_lab.futures_client import BinanceFuturesClient


class DailyLossFormulaTests(unittest.TestCase):
    """Fórmula pura: sem banco, sem motor."""

    def test_limit_no_profit_day(self):
        # Conta 10.000, dia sem lucro -> limite 200 (2% do patrimônio).
        self.assertAlmostEqual(daily_loss_limit(10000.0, 0.0), 200.0)

    def test_limit_profit_400(self):
        # Dia com 400 de lucro -> max(200, 50% de 400) = 200.
        self.assertAlmostEqual(daily_loss_limit(10000.0, 400.0), 200.0)

    def test_limit_profit_1000(self):
        # Dia com 1.000 de lucro -> max(200, 500) = 500.
        self.assertAlmostEqual(daily_loss_limit(10000.0, 1000.0), 500.0)

    def test_hit_at_exact_limit(self):
        # Perda do dia 200 com limite 200 -> trava.
        self.assertTrue(daily_limit_hit(-200.0, 10000.0))

    def test_no_hit_just_below_limit(self):
        # Perda do dia 199 com limite 200 -> não trava.
        self.assertFalse(daily_limit_hit(-199.0, 10000.0))

    def test_profit_day_never_hits(self):
        # Dia no lucro: perda do dia é 0, a trava nunca bate.
        self.assertEqual(daily_loss_so_far(400.0), 0.0)
        self.assertFalse(daily_limit_hit(400.0, 10000.0))
        self.assertFalse(daily_limit_hit(1000.0, 10000.0))

    def test_custom_percentages(self):
        # daily_loss_pct=5.0 muda o piso: limite 500 numa conta de 10.000.
        self.assertAlmostEqual(daily_loss_limit(10000.0, 0.0, loss_pct=5.0), 500.0)
        self.assertFalse(daily_limit_hit(-400.0, 10000.0, loss_pct=5.0))
        self.assertTrue(daily_limit_hit(-500.0, 10000.0, loss_pct=5.0))
        # profit_share configurável: 25% de 1.000 = 250, acima do piso 200.
        self.assertAlmostEqual(
            daily_loss_limit(10000.0, 1000.0, profit_share_pct=25.0), 250.0
        )

    def test_negative_equity_floor(self):
        self.assertAlmostEqual(daily_loss_limit(0.0, 0.0), 0.0)
        self.assertAlmostEqual(daily_loss_limit(-100.0, 0.0), 0.0)


class DailyLossEngineTests(unittest.TestCase):
    """Integração: motor simulado + trades do dia registrados no banco."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "daily_loss.db")
        self.db.initialize()
        # Sem calculadora de custos: taxas zero e P&L exato nos testes.
        self.engine = ExecutionEngine(self.db)
        self.db.reset_wallet(10000.0)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _lose(self, strategy_id: str, loss: float) -> None:
        """Gera uma perda exata no dia: compra 0,1 BTC @ 50.000 e vende tudo."""
        buy = self.engine.execute_buy(
            strategy_id, "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(buy.success, buy.message)
        exit_price = 50000.0 - loss / 0.1
        sell = self.engine.execute_sell(
            strategy_id, "BTCUSDT", exit_price, close_position=True
        )
        self.assertTrue(sell.success, sell.message)
        self.assertIsNone(self.db.get_open_position(strategy_id))

    def test_blocks_new_long_after_limit_hit(self):
        self._lose("perdedora", 200.0)
        self.assertAlmostEqual(realized_pnl_today_utc(self.db), -200.0)
        status = daily_loss_status(self.db)
        self.assertTrue(status.hit)
        # O limite usa o patrimônio ATUAL: após a perda de 200 a conta tem
        # 9.800, então o limite é 2% de 9.800 = 196 (não 200).
        self.assertAlmostEqual(status.limit, 196.0)

        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertFalse(result.success)
        self.assertIn("Limite de perda do dia atingido", result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_blocks_new_short_after_limit_hit(self):
        self._lose("perdedora", 200.0)
        result = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=51000.0
        )
        self.assertFalse(result.success)
        self.assertIn("Limite de perda do dia atingido", result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_no_block_below_limit(self):
        # 195 < 196,08: como a perda reduz o patrimônio, o limite efetivo
        # numa conta de 10.000 é 2% do patrimônio restante (~196), e não
        # 200. O caso exato 199 vs 200, com patrimônio fixo, está coberto
        # nos testes da fórmula pura.
        self._lose("perdedora", 195.0)
        self.assertFalse(daily_loss_status(self.db).hit)
        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        self.assertIsNotNone(self.db.get_open_position("trend_trail"))

    def test_open_position_can_still_close_after_limit_hit(self):
        # Abre a posição ANTES do limite bater; depois a perda do dia bate.
        opened = self.engine.execute_buy(
            "segurada", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(opened.success, opened.message)
        self._lose("perdedora", 200.0)
        self.assertTrue(daily_loss_status(self.db).hit)

        # Fechamento (como um stop faria) NÃO é bloqueado pela trava.
        closed = self.engine.execute_sell(
            "segurada", "BTCUSDT", 49000.0, close_position=True
        )
        self.assertTrue(closed.success, closed.message)
        position = self.db.get_position(opened.position.id)
        self.assertEqual(position.status, "closed")

    def test_yesterday_trades_do_not_count(self):
        yesterday = (
            datetime.now(timezone.utc) - timedelta(days=1)
        ).isoformat(timespec="seconds")
        position_id = self.db.create_position(
            Position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.0,
                entry_price=50000.0,
                avg_entry_price=50000.0,
                current_price=48000.0,
                stop_price=49000.0,
                strategy_id="ontem",
                status="closed",
                opened_at=yesterday,
                closed_at=yesterday,
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="buy",
                quantity=0.1,
                price=50000.0,
                is_entry=True,
                executed_at=yesterday,
                strategy_id="ontem",
            )
        )
        self.db.create_trade(
            Trade(
                position_id=position_id,
                symbol="BTCUSDT",
                side="sell",
                quantity=0.1,
                price=48000.0,
                is_entry=False,
                executed_at=yesterday,
                strategy_id="ontem",
            )
        )
        # Perda de 200, mas de ontem: hoje o realizado é 0 e não há trava.
        self.assertAlmostEqual(realized_pnl_today_utc(self.db), 0.0)
        self.assertFalse(daily_loss_status(self.db).hit)
        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)

    def test_custom_pct_via_settings(self):
        self.db.save_settings(Settings(daily_loss_pct=5.0))
        self._lose("perdedora", 200.0)
        # Limite agora é 500: perda de 200 não trava.
        self.assertFalse(daily_loss_status(self.db).hit)
        result = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(result.success, result.message)
        # Fecha a posição de teste e soma mais 300 de perda no dia: total 500.
        self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 50000.0, close_position=True
        )
        self._lose("perdedora", 300.0)
        self.assertTrue(daily_loss_status(self.db).hit)
        blocked = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertFalse(blocked.success)
        self.assertIn("Limite de perda do dia atingido", blocked.message)

    def test_settings_defaults_and_validation(self):
        settings = self.db.load_settings()
        self.assertEqual(settings.daily_loss_pct, 2.0)
        self.assertEqual(settings.daily_loss_profit_share_pct, 50.0)

        with self.assertRaises(ValueError):
            self.db.save_settings(Settings(daily_loss_pct=101.0))
        with self.assertRaises(ValueError):
            self.db.save_settings(Settings(daily_loss_profit_share_pct=-1.0))

        self.db.save_settings(
            Settings(daily_loss_pct=3.5, daily_loss_profit_share_pct=25.0)
        )
        reloaded = self.db.load_settings()
        self.assertEqual(reloaded.daily_loss_pct, 3.5)
        self.assertEqual(reloaded.daily_loss_profit_share_pct, 25.0)

    def test_settings_migration_on_old_database(self):
        # Banco antigo sem as colunas: initialize() migra e o default vale.
        with self.db.connection() as connection:
            connection.execute("ALTER TABLE settings DROP COLUMN daily_loss_pct")
            connection.execute(
                "ALTER TABLE settings DROP COLUMN daily_loss_profit_share_pct"
            )
        self.db.initialize()
        settings = self.db.load_settings()
        self.assertEqual(settings.daily_loss_pct, 2.0)
        self.assertEqual(settings.daily_loss_profit_share_pct, 50.0)


class FakeFuturesClient:
    """Cliente Futures em memória (mínimo para testar a trava no motor)."""

    parse_order_fill = staticmethod(BinanceFuturesClient.parse_order_fill)

    def __init__(self, price: float = 50000.0):
        self.price = price
        self.calls = []
        self._next_order = 1
        self._next_stop = 100

    def is_configured(self):
        return True

    def get_symbol_filters(self, symbol):
        return {
            "success": True,
            "data": {
                "symbol": symbol,
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "status": "TRADING",
                "step_size": 0.001,
                "min_qty": 0.001,
                "market_step_size": 0.001,
                "market_min_qty": 0.001,
                "tick_size": 0.1,
                "min_notional": 5.0,
            },
        }

    def ensure_account_configuration(self, symbol, leverage=1):
        self.calls.append(("configure", symbol, leverage))
        return {"success": True}

    def cancel_all_algo_orders(self, symbol):
        self.calls.append(("cancel_all", symbol))
        return {"success": True}

    def place_market_order(self, symbol, side, quantity, reduce_only=False, new_client_order_id=None):
        self.calls.append(("market", side, quantity, reduce_only, new_client_order_id))
        order_id = self._next_order
        self._next_order += 1
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        return {
            "success": True,
            "order": {
                "orderId": order_id,
                "clientOrderId": new_client_order_id or f"fake-{order_id}",
                "executedQty": f"{quantity:.8f}",
                "avgPrice": f"{self.price:.8f}",
                "cumQuote": f"{quantity * self.price:.8f}",
                "fills": [{"commission": "0.5", "commissionAsset": "USDT"}],
                "updateTime": now_ms,
                "status": "FILLED",
            },
        }

    def place_stop_market(self, symbol, side, stop_price, close_position=True):
        self.calls.append(("stop", side, stop_price, close_position))
        stop_id = self._next_stop
        self._next_stop += 1
        return {"success": True, "order": {"algoId": stop_id}}

    def cancel_algo_order(self, symbol, algo_id):
        self.calls.append(("cancel_stop", symbol, str(algo_id)))
        return {"success": True}


class DailyLossFuturesTests(unittest.TestCase):
    """A trava vale também no Futures Demo — e o fechamento não é bloqueado."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "daily_loss_fut.db")
        self.db.initialize()
        self.fake = FakeFuturesClient()
        self.engine = ExecutionEngine(
            self.db, futures_client_factory=lambda settings: self.fake
        )
        self.db.save_settings(
            Settings(
                execution_mode="demo",
                execution_product="usdm_futures",
                futures_api_key="k" * 25,
                futures_api_secret="s" * 25,
                futures_connected=True,
                futures_can_trade=True,
            )
        )
        self.db.reset_wallet(10000.0)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_futures_open_blocked_after_limit_hit(self):
        # Perda de 200 no dia via Futures: abre long (0,05 BTC) e fecha com
        # prejuízo. Quantidade pequena para caber no saldo com a taxa.
        opened = self.engine.execute_buy(
            "perdedora", "BTCUSDT", 50000.0, 0.05, stop_price=49000.0
        )
        self.assertTrue(opened.success, opened.message)
        self.fake.price = 46000.0
        closed = self.engine.execute_sell(
            "perdedora", "BTCUSDT", 46000.0, close_position=True
        )
        self.assertTrue(closed.success, closed.message)
        self.assertTrue(daily_loss_status(self.db).hit)

        # Nenhuma ordem nova pode sair: nem long nem short.
        blocked_long = self.engine.execute_buy(
            "trend_trail", "BTCUSDT", 50000.0, 0.05, stop_price=49000.0
        )
        self.assertFalse(blocked_long.success)
        self.assertIn("Limite de perda do dia atingido", blocked_long.message)
        blocked_short = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", 50000.0, 0.05, stop_price=51000.0
        )
        self.assertFalse(blocked_short.success)
        self.assertIn("Limite de perda do dia atingido", blocked_short.message)
        self.assertEqual(
            [call[:4] for call in self.fake.calls if call[0] == "market"],
            [("market", "BUY", 0.05, False), ("market", "SELL", 0.05, True)],
        )

    def test_futures_close_not_blocked_after_limit_hit(self):
        opened = self.engine.execute_buy(
            "segurada", "BTCUSDT", 50000.0, 0.05, stop_price=49000.0
        )
        self.assertTrue(opened.success, opened.message)
        # A alavancagem da abertura é fixa em 1x.
        self.assertIn(("configure", "BTCUSDT", 1), self.fake.calls)

        # Outra estratégia perde 200 no dia (abre e fecha no próprio
        # Futures com preço menor).
        self.fake.price = 50000.0
        loser = self.engine.execute_buy(
            "perdedora", "BTCUSDT", 50000.0, 0.05, stop_price=49000.0
        )
        self.assertTrue(loser.success, loser.message)
        self.fake.price = 46000.0
        closed_loser = self.engine.execute_sell(
            "perdedora", "BTCUSDT", 46000.0, close_position=True
        )
        self.assertTrue(closed_loser.success, closed_loser.message)
        self.assertTrue(daily_loss_status(self.db).hit)

        # Fechar a posição aberta NÃO é bloqueado (é o caminho do stop).
        self.fake.price = 49000.0
        closed = self.engine.execute_sell(
            "segurada", "BTCUSDT", 49000.0, close_position=True
        )
        self.assertTrue(closed.success, closed.message)
        self.assertEqual(self.db.get_position(opened.position.id).status, "closed")


class TestConfigurationTests(unittest.TestCase):
    """Seed/defaults da configuração do teste do MVP."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "config.db")
        self.db.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_trend_trail_seed(self):
        strategy = self.db.get_strategy("trend_trail")
        self.assertIsNotNone(strategy)
        self.assertEqual(strategy.symbol, "BTCUSDT")
        self.assertEqual(strategy.timeframe, "5m")
        params = json.loads(strategy.parameters)
        self.assertEqual(params["max_position_pct"], 20.0)
        self.assertEqual(params["higher_timeframe"], "15m")
        self.assertEqual(params["risk_per_trade_pct"], 1.0)

    def test_settings_defaults_and_test_configuration(self):
        settings = self.db.load_settings()
        # Defaults seguros de uma instalação nova: nada é enviado à Binance
        # sem configuração explícita (simulado + Spot).
        self.assertEqual(settings.execution_mode, "simulated")
        self.assertEqual(settings.execution_product, "spot")
        self.assertEqual(settings.binance_environment, "demo")
        # A configuração do teste (Futures Demo) é aplicável pelos setters
        # existentes e persiste.
        self.db.set_execution_product("usdm_futures")
        self.db.set_execution_mode("demo")
        applied = self.db.load_settings()
        self.assertEqual(applied.execution_product, "usdm_futures")
        self.assertEqual(applied.execution_mode, "demo")
        self.assertEqual(applied.binance_environment, "demo")


if __name__ == "__main__":
    unittest.main()
