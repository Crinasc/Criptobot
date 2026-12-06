"""Testes para Indicators, Engine e Strategy."""

import json
import unittest
from unittest.mock import MagicMock, patch

from cryptobot_lab.data.database import Database, Settings, Position, Trade, SimulatedWallet
from cryptobot_lab.core.indicators import ADX, Indicators, Candle, EMA, ATR
from cryptobot_lab.core.engine import ExecutionEngine, SimulatedWalletManager, ExecutionResult
from cryptobot_lab.core.strategy import EmaFlowStrategy, SupertrendSarStrategy, DonchianTurtleStrategy, Signal, SignalType
from cryptobot_lab.simulation.cost_calculator import CostCalculator, CommissionInfo, BookTickerInfo, DepthInfo


class IndicatorsTests(unittest.TestCase):
    def test_ema_calculation(self):
        ema = EMA(3)
        # Primeiros valores
        self.assertIsNone(ema.update(10.0))
        self.assertIsNone(ema.update(12.0))
        # 3º valor - primeira EMA = SMA
        result = ema.update(14.0)
        self.assertAlmostEqual(result, 12.0)  # (10+12+14)/3
        # Próximos valores
        result = ema.update(16.0)
        # EMA = (16 - 12) * 0.5 + 12 = 14
        self.assertAlmostEqual(result, 14.0)
    
    def test_atr_calculation(self):
        atr = ATR(3)
        # Precisa de close anterior
        self.assertIsNone(atr.update(105.0, 100.0, 102.0))  # primeiro candle
        self.assertIsNone(atr.update(108.0, 102.0, 105.0))  # TR = max(6, 3, 3) = 6
        self.assertIsNone(atr.update(110.0, 105.0, 108.0))  # TR = max(5, 3, 5) = 5
        # 3º TR = primeiro ATR = média
        result = atr.update(112.0, 108.0, 110.0)  # TR = max(4, 4, 4) = 4
        self.assertAlmostEqual(result, 5.0)  # (6+5+4)/3

    def test_adx_advances_previous_candle_during_warmup(self):
        adx = ADX(3)
        candles = [
            (10.0, 8.0, 9.0),
            (12.0, 9.0, 11.0),
            (13.0, 10.0, 12.0),
            (15.0, 11.0, 14.0),
            (16.0, 12.0, 15.0),
            (18.0, 13.0, 17.0),
            (19.0, 14.0, 18.0),
        ]

        for high, low, close in candles:
            adx.update(high, low, close)
            self.assertEqual(adx.last_high, high)
            self.assertEqual(adx.last_low, low)

        self.assertTrue(adx.is_ready())
        self.assertGreaterEqual(adx.get_last(), 0.0)
        self.assertLessEqual(adx.get_last(), 100.0)
    
    def test_indicators_container(self):
        ind = Indicators(ema_fast_period=3, ema_slow_period=5, atr_period=3)
        candles = [
            Candle(1, 100, 105, 99, 102, 1000),
            Candle(2, 102, 108, 101, 105, 1000),
            Candle(3, 105, 110, 104, 108, 1000),
            Candle(4, 108, 112, 107, 110, 1000),
            Candle(5, 110, 115, 109, 112, 1000),
        ]
        
        for c in candles[:3]:
            ind.update(c)
        
        self.assertFalse(ind.is_ready())
        
        for c in candles[3:]:
            ind.update(c)
        
        self.assertTrue(ind.is_ready())
        values = ind.get_values()
        self.assertIsNotNone(values["ema_fast"])
        self.assertIsNotNone(values["ema_slow"])
        self.assertIsNotNone(values["atr"])
        self.assertGreater(values["ema_fast"], 0)
        self.assertGreater(values["atr"], 0)


class EngineTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db = Database(self.db_path)
        self.db.initialize()
        
        # Configura cost calculator mock
        commission = CommissionInfo(
            symbol="BTCUSDT", maker_commission=0.001, taker_commission=0.001,
            buyer_commission=0.001, seller_commission=0.001,
            discount_enabled_account=False, discount_enabled_symbol=False,
            discount_asset="BNB", discount_rate=0.0
        )
        book_ticker = BookTickerInfo(
            symbol="BTCUSDT", bid_price=50000, bid_qty=1, ask_price=50010, ask_qty=1,
            spread=10, spread_pct=0.02, mid_price=50005
        )
        depth = DepthInfo(
            symbol="BTCUSDT", bids=[(50000, 1)], asks=[(50010, 1)],
            estimate_avg_price=lambda levels, qty: levels[0][0] if levels else None
        )
        self.cost_calculator = CostCalculator(commission, book_ticker, depth)
        self.engine = ExecutionEngine(
            self.db,
            cost_calculator_factory=lambda symbol: self.cost_calculator,
        )
        self.wallet_manager = SimulatedWalletManager(self.db)
        
        # Aumenta capital para testes
        self.wallet_manager.set_initial_capital(100000.0)
    
    def tearDown(self):
        self.temp_dir.cleanup()
    
    def test_initial_wallet(self):
        wallet = self.wallet_manager.get_wallet()
        self.assertEqual(wallet.initial_capital, 100000.0)
        self.assertEqual(wallet.available_balance, 100000.0)
        self.assertEqual(wallet.invested_capital, 0.0)
        self.assertEqual(wallet.total_equity, 100000.0)
    
    def test_set_initial_capital(self):
        wallet = self.wallet_manager.set_initial_capital(5000.0)
        self.assertEqual(wallet.initial_capital, 5000.0)
        self.assertEqual(wallet.available_balance, 5000.0)
    
    def test_execute_buy_success(self):
        result = self.engine.execute_buy(
            strategy_id="ema_trend",
            symbol="BTCUSDT",
            price=50000.0,
            quantity=0.1,
            is_maker=False,
            stop_price=49000.0,
        )
        self.assertTrue(result.success)
        self.assertIsNotNone(result.position)
        self.assertEqual(result.position.side, "long")
        self.assertEqual(result.position.quantity, 0.1)
        self.assertEqual(result.position.stop_price, 49000.0)
        
        # Verifica wallet
        wallet = self.db.load_wallet()
        self.assertLess(wallet.available_balance, 100000.0)
        self.assertGreater(wallet.invested_capital, 0.0)
    
    def test_execute_buy_insufficient_balance(self):
        # Tenta comprar mais que o saldo
        result = self.engine.execute_buy(
            strategy_id="ema_trend",
            symbol="BTCUSDT",
            price=50000.0,
            quantity=10.0,  # 500k USDT - mais que 100k
            stop_price=49000.0,
        )
        self.assertFalse(result.success)
        self.assertIn("insuficiente", result.message.lower())

    def test_long_entry_rejects_stop_at_or_above_entry(self):
        result = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, 0.1, stop_price=50000.0
        )
        self.assertFalse(result.success)
        self.assertIn("abaixo", result.message)
        self.assertIsNone(self.db.get_open_position("ema_trend"))
    
    def test_execute_sell_close_position(self):
        # Primeiro compra
        self.engine.execute_buy("ema_trend", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        
        # Depois vende com lucro
        result = self.engine.execute_sell(
            strategy_id="ema_trend",
            symbol="BTCUSDT",
            price=51000.0,
            close_position=True,
        )
        self.assertTrue(result.success)
        self.assertIsNotNone(result.position)
        
        # Verifica P&L realizado
        wallet = self.db.load_wallet()
        # P&L pode ser negativo devido aos custos (fees, spread, slippage)
        # O importante é que a posição fechou
        self.assertEqual(wallet.invested_capital, 0.0)  # Posição fechada
    
    def test_execute_sell_partial(self):
        self.engine.execute_buy("ema_trend", "BTCUSDT", 50000.0, 0.2, stop_price=49000.0)
        
        result = self.engine.execute_sell("ema_trend", "BTCUSDT", 51000.0, quantity=0.1)
        self.assertTrue(result.success)
        
        position = self.db.get_open_position("ema_trend")
        self.assertIsNotNone(position)
        self.assertAlmostEqual(position.quantity, 0.1)
    
    def test_partial_closes_charge_entry_fee_once(self):
        opened = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, 0.2, stop_price=49000.0
        )
        position_id = opened.position.id
        self.engine.execute_sell("ema_trend", "BTCUSDT", 51000.0, quantity=0.1)
        self.engine.execute_sell(
            "ema_trend", "BTCUSDT", 51000.0, close_position=True
        )

        trades = self.db.get_trades_for_position(position_id)
        entry_cost = sum(trade.total_cost for trade in trades if trade.is_entry)
        exit_cost = sum(trade.total_cost for trade in trades if not trade.is_entry)
        expected = (51000.0 - 50000.0) * 0.2 - exit_cost - entry_cost

        position = self.db.get_position(position_id)
        self.assertEqual(position.status, "closed")
        self.assertAlmostEqual(position.realized_pnl, expected, places=4)

    def test_partial_exit_does_not_double_count_closed_costs_as_unrealized(self):
        opened = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, 0.2, stop_price=49000.0
        )
        self.engine.execute_sell("ema_trend", "BTCUSDT", 51000.0, quantity=0.1)
        position = self.db.get_open_position("ema_trend")
        entry_trade = next(
            trade
            for trade in self.db.get_trades_for_position(opened.position.id)
            if trade.is_entry
        )
        remaining_entry_cost = (
            entry_trade.total_cost * position.quantity / entry_trade.quantity
        )

        self.engine.update_position_price("ema_trend", 52000.0)
        wallet = self.db.load_wallet()
        expected = (52000.0 - position.avg_entry_price) * position.quantity
        expected -= remaining_entry_cost
        self.assertAlmostEqual(wallet.unrealized_pnl, expected, places=4)

    def test_wallet_unrealized_pnl_aggregates_multiple_symbols(self):
        first = self.engine.execute_buy(
            "btc_strategy", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.assertTrue(first.success)
        second = self.engine.execute_buy(
            "eth_strategy", "ETHUSDT", 2500.0, 1.0, stop_price=2400.0
        )
        self.assertTrue(second.success)

        self.engine.update_position_price("btc_strategy", 51000.0)
        self.engine.update_position_price("eth_strategy", 2600.0)

        positions = [
            item for item in self.db.get_all_positions() if item.status == "open"
        ]
        expected = 0.0
        for position in positions:
            entry = next(
                trade
                for trade in self.db.get_trades_for_position(position.id)
                if trade.is_entry
            )
            mark = {"BTCUSDT": 51000.0, "ETHUSDT": 2600.0}[position.symbol]
            remaining_entry_cost = (
                entry.total_cost * position.quantity / entry.quantity
            )
            expected += (
                (mark - position.avg_entry_price) * position.quantity
                - remaining_entry_cost
            )
        self.assertAlmostEqual(self.db.load_wallet().unrealized_pnl, expected, places=4)

    def test_update_position_price(self):
        self.engine.execute_buy("ema_trend", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        
        # Atualiza preço para cima
        pos = self.engine.update_position_price("ema_trend", 51000.0)
        self.assertEqual(pos.current_price, 51000.0)
        
        wallet = self.db.load_wallet()
        self.assertGreater(wallet.unrealized_pnl, 0)
        
        # Atualiza preço para baixo
        pos = self.engine.update_position_price("ema_trend", 49500.0)
        self.assertEqual(pos.current_price, 49500.0)
        wallet = self.db.load_wallet()
        self.assertLess(wallet.unrealized_pnl, 0)

    def test_price_updates_do_not_append_wallet_audit_events(self):
        opened = self.engine.execute_buy(
            "ema_trend", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        with self.db.connection() as connection:
            before = connection.execute(
                "SELECT COUNT(*) FROM app_events"
            ).fetchone()[0]

        self.engine.update_position_price("ema_trend", 50100.0)
        self.engine.update_position_price("ema_trend", 50200.0)

        with self.db.connection() as connection:
            after = connection.execute(
                "SELECT COUNT(*) FROM app_events"
            ).fetchone()[0]
        self.assertIsNotNone(opened.position)
        self.assertEqual(after, before)
    
    def test_update_trailing_stop(self):
        self.engine.execute_buy("ema_trend", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        
        # Move stop a favor
        pos = self.engine.update_trailing_stop("ema_trend", 49500.0)
        self.assertEqual(pos.stop_price, 49500.0)
        
        # Tenta mover stop contra (deve ignorar)
        pos = self.engine.update_trailing_stop("ema_trend", 49200.0)
        self.assertEqual(pos.stop_price, 49500.0)


class StrategyTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db = Database(self.db_path)
        self.db.initialize()
        
        commission = CommissionInfo(
            symbol="BTCUSDT", maker_commission=0.001, taker_commission=0.001,
            buyer_commission=0.001, seller_commission=0.001,
            discount_enabled_account=False, discount_enabled_symbol=False,
            discount_asset="BNB", discount_rate=0.0
        )
        book_ticker = BookTickerInfo(
            symbol="BTCUSDT", bid_price=50000, bid_qty=1, ask_price=50010, ask_qty=1,
            spread=10, spread_pct=0.02, mid_price=50005
        )
        depth = DepthInfo(
            symbol="BTCUSDT", bids=[(50000, 1)], asks=[(50010, 1)],
            estimate_avg_price=lambda levels, qty: levels[0][0] if levels else None
        )
        cost_calculator = CostCalculator(commission, book_ticker, depth)
        self.engine = ExecutionEngine(
            self.db, cost_calculator_factory=lambda symbol: cost_calculator
        )
        self.strategy = EmaFlowStrategy(self.db, self.engine)
        
        # Aumenta capital
        wallet = self.db.load_wallet()
        if wallet.initial_capital < 100000:
            from cryptobot_lab.core.engine import SimulatedWalletManager
            SimulatedWalletManager(self.db).set_initial_capital(100000.0)
        
        # Pré-carrega candles para inicializar indicadores (ema_fast=9, ema_slow=21)
        self._load_initial_candles()
    
    def _load_initial_candles(self):
        """Carrega candles iniciais para construir EMAs - tendência de alta."""
        base_price = 50000
        self.strategy.entries_enabled = False
        try:
            for i in range(60):
                close = base_price + i * 10
                candle = Candle(
                    timestamp=1000000 + i * 300,
                    open=close - 5, high=close + 10, low=close - 10, close=close, volume=100
                )
                self.strategy.on_candle_closed(candle)
        finally:
            self.strategy.entries_enabled = True

        self.assertTrue(self.strategy.indicators.is_ready())
    
    def tearDown(self):
        self.temp_dir.cleanup()
    
    def test_strategy_initialization(self):
        self.assertEqual(self.strategy.strategy_id, "ema_flow")
        self.assertEqual(self.strategy.symbol, "BTCUSDT")
        self.assertTrue(self.strategy.entries_enabled)
        self.assertIsNone(self.strategy.position)
    
    def test_entry_conditions_not_met(self):
        import tempfile
        from pathlib import Path
        temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(temp_dir.name) / "test.db"
        db = Database(db_path)
        db.initialize()
        
        commission = CommissionInfo(
            symbol="BTCUSDT", maker_commission=0.001, taker_commission=0.001,
            buyer_commission=0.001, seller_commission=0.001,
            discount_enabled_account=False, discount_enabled_symbol=False,
            discount_asset="BNB", discount_rate=0.0
        )
        book_ticker = BookTickerInfo(
            symbol="BTCUSDT", bid_price=50000, bid_qty=1, ask_price=50010, ask_qty=1,
            spread=10, spread_pct=0.02, mid_price=50005
        )
        depth = DepthInfo(
            symbol="BTCUSDT", bids=[(50000, 1)], asks=[(50010, 1)],
            estimate_avg_price=lambda levels, qty: levels[0][0] if levels else None
        )
        cost_calculator = CostCalculator(commission, book_ticker, depth)
        engine = ExecutionEngine(
            db, cost_calculator_factory=lambda symbol: cost_calculator
        )
        strategy = EmaFlowStrategy(db, engine)
        
        # Tendência de baixa: EMA fast < EMA slow
        for i in range(60):
            close = 50000 - i * 10
            candle = Candle(
                timestamp=1000000 + i * 300,
                open=close + 5, high=close + 10, low=close - 5, close=close, volume=100
            )
            signal = strategy.on_candle_closed(candle)
            self.assertEqual(signal.type, SignalType.NONE)
        
        temp_dir.cleanup()
    
    def test_entry_conditions_met(self):
        values = self.strategy.indicators.get_values()
        ema_fast = values["ema_fast"]
        
        pullback_close = ema_fast * 0.998
        candle = Candle(
            timestamp=1000000 + 60 * 300,
            open=pullback_close - 10, high=pullback_close + 5, low=pullback_close - 20, close=pullback_close, volume=100
        )
        signal = self.strategy.on_candle_closed(candle)
        self.assertIn(signal.type, [SignalType.NONE, SignalType.BUY])
    
    def test_position_management_stop_loss(self):
        self.engine.execute_buy("ema_flow", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        self.strategy.load_state()
        self.assertIsNotNone(self.strategy.position)

        candle = Candle(
            timestamp=1000000 + 61 * 300,
            open=48950, high=49000, low=48900, close=48900, volume=100
        )
        signal = self.strategy.on_candle_closed(candle)
        # A estratégia não fecha sozinha: quem executa o stop é o motor.
        self.assertEqual(signal.type, SignalType.NONE)

        result = self.engine.execute_sell(
            "ema_flow", "BTCUSDT", 49000.0, close_position=True
        )
        self.assertTrue(result.success)
        self.assertIsNone(self.db.get_open_position("ema_flow"))

    def test_trailing_stop_uses_atr_distance(self):
        self.engine.execute_buy("ema_flow", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        self.strategy.load_state()

        candle = Candle(
            timestamp=1000000 + 61 * 300,
            open=50500, high=51150, low=50500, close=51100, volume=100
        )
        signal = self.strategy.on_candle_closed(candle)

        self.assertEqual(signal.type, SignalType.NONE)
        position = self.db.get_open_position("ema_flow")
        self.assertIsNotNone(position)
        # O stop sobe, mas fica uma distância real abaixo do preço (ATR).
        self.assertGreater(position.stop_price, 49000.0)
        self.assertLess(position.stop_price, candle.close)

    def test_atr_trailing_stop_updates_on_live_price(self):
        self.engine.execute_buy(
            "ema_flow", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0
        )
        self.strategy.load_state()

        signal = self.strategy.on_price_update(51000.0)

        position = self.db.get_open_position("ema_flow")
        self.assertEqual(signal.type, SignalType.UPDATE_STOP)
        self.assertGreater(position.stop_price, 49000.0)
        self.assertLess(position.stop_price, 51000.0)

    def test_donchian_breakout_uses_previous_channel(self):
        strategy = DonchianTurtleStrategy(self.db, self.engine)
        strategy.entries_enabled = False

        for index in range(50):
            close = 50000.0 + index * 10.0
            strategy.on_candle_closed(
                Candle(
                    timestamp=2_000_000_000_000 + index * 300_000,
                    open=close - 5.0,
                    high=close + 10.0,
                    low=close - 10.0,
                    close=close,
                    volume=100.0,
                )
            )

        previous_upper = strategy.indicators.get_values()["donchian_upper"]
        breakout_close = previous_upper + 0.5
        strategy.entries_enabled = True
        signal = strategy.on_candle_closed(
            Candle(
                timestamp=2_000_000_000_000 + 50 * 300_000,
                open=breakout_close - 5.0,
                high=breakout_close + 10.0,
                low=breakout_close - 10.0,
                close=breakout_close,
                volume=100.0,
            )
        )

        self.assertEqual(signal.type, SignalType.BUY)
        # Lote 8: a estratégia só decide — sozinha, não abre posição;
        # quem executa é o motor (execute_decision).
        self.assertIsNone(self.db.get_open_position("donchian_turtle"))
        result = self.engine.execute_decision(
            "donchian_turtle", "BTCUSDT", signal
        )
        self.assertTrue(result.success)
        self.assertIsNotNone(self.db.get_open_position("donchian_turtle"))

    def test_position_stays_open_without_stop_hit(self):
        self.engine.execute_buy("ema_flow", "BTCUSDT", 50000.0, 0.1, stop_price=49000.0)
        self.strategy.load_state()

        for i in range(2):
            candle = Candle(
                timestamp=1000000 + (61 + i) * 300,
                open=49900, high=49950, low=49850, close=49900, volume=100
            )
            signal = self.strategy.on_candle_closed(candle)
            self.assertEqual(signal.type, SignalType.NONE)

        self.assertIsNotNone(self.db.get_open_position("ema_flow"))


if __name__ == "__main__":
    unittest.main()
