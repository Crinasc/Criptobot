"""Testes do Lote 9 — Decisão 2: pausa de 2 candles após o stop.

O bug (confirmado na auditoria, 02/12 18:45): stop do short a 59.418 e
nova venda a 59.210 NO MESMO candle. Causa: nada marcava que houve
posição entre a entrada e o primeiro candle fechado com ela aberta
(``_enter``/``confirm_entry`` nunca marcavam ``_had_position``) e nada
marcava a saída no momento do stop (``_close_at_stop`` nunca marcava
``_last_exit_ts``) — se a posição vivia menos de 1 candle, a saída
passava despercebida e o robô reentrava no mesmo candle.

O que muda aqui:
- ``confirm_entry`` marca ``_had_position`` (houve posição);
- ``notify_stop_out`` marca a saída na hora (``_last_exit_ts`` + pausa)
  e grava a hora do stop no banco (a pausa sobrevive a restart);
- depois de um stop, nenhuma NOVA entrada no candle do stop nem no
  seguinte — só no terceiro (2 candles de 5 min);
- a pausa NÃO trava fechamentos nem a inversão do CLOSE (fechar na
  virada e entrar na direção contrária não é reentrada após stop).
"""

import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import Database


BASE_TS = 1_700_000_000_000
CANDLE_5M = 300_000


def _candle(timestamp, close, step=10.0, volume=100.0, bearish=False):
    open_price = close + step / 2 if bearish else close - step / 2
    return Candle(
        timestamp=timestamp,
        open=open_price,
        high=max(open_price, close) + step,
        low=min(open_price, close) - step,
        close=close,
        volume=volume,
    )


class StopPauseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "pause.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)
        self.strategy.entries_enabled = False

    def tearDown(self):
        self.temp_dir.cleanup()

    # ---------- aquecimento ----------
    def _feed_htf(self, direction, count=120, start_index=0, start_close=50000.0):
        step = 20.0 if direction == "up" else -20.0
        for index in range(count):
            close = start_close + index * step
            self.strategy.on_higher_timeframe_candle(
                _candle(
                    BASE_TS + (start_index + index) * 900_000,
                    close,
                    step=30.0,
                    bearish=direction == "down",
                )
            )
        return (
            BASE_TS + (start_index + count - 1) * 900_000,
            start_close + (count - 1) * step,
        )

    def _feed_5m(self, direction, count=120, start_index=0, start_close=50000.0):
        step = 10.0 if direction == "up" else -10.0
        for index in range(count):
            close = start_close + index * step
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (start_index + index) * CANDLE_5M,
                    close,
                    step=8.0,
                    bearish=direction == "down",
                )
            )
        return (
            BASE_TS + (start_index + count - 1) * CANDLE_5M,
            start_close + (count - 1) * step,
        )

    def _breakout_candle(self, direction, timestamp):
        values = self.strategy.indicators.get_values()
        if direction == "up":
            close = values["donchian_upper"] + 5.0
            # Lote 11: o rompimento precisa de volume acima de 1,5x a
            # média dos 20 anteriores (base 100) para entrar.
            return _candle(timestamp, close, step=8.0, volume=200.0)
        close = values["donchian_lower"] - 5.0
        return _candle(timestamp, close, step=8.0, bearish=True, volume=200.0)

    def _confirmation_candle(self, side, timestamp):
        """Candle de confirmação da direção ``side`` (abaixo/acima da EMA)."""
        ema_fast = self.strategy.indicators.ema_fast.get_last()
        self.assertIsNotNone(ema_fast)
        if side == "long":
            close = ema_fast + 100.0
            return _candle(timestamp, close, step=20.0)
        close = ema_fast - 100.0
        return _candle(timestamp, close, step=20.0, bearish=True)

    def _open_long(self):
        """Aquece em alta, abre long no rompimento; devolve a posição."""
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.BUY)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        # Como o motor de fundo faz em ``_execute_signal``: avisa a
        # estratégia que a entrada foi executada.
        self.strategy.confirm_entry(result.position)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "long")
        return position

    def _open_short(self):
        """Aquece em baixa, abre short no rompimento; devolve a posição."""
        self._feed_htf("down")
        self._feed_5m("down")
        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", BASE_TS + 130 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.SELL)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        self.strategy.confirm_entry(result.position)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        self.assertEqual(position.side, "short")
        return position

    def _stop_out(self, position, stop_candle_ts):
        """Fecha a posição como o motor de fundo faz no stop.

        Executa o fechamento no motor e avisa a estratégia — é o caminho
        real de ``BackgroundEngine._close_at_stop``. Devolve o preço do stop.
        """
        if position.side == "long":
            result = self.engine.execute_sell(
                "trend_trail",
                position.symbol,
                position.stop_price,
                close_position=True,
            )
        else:
            result = self.engine.execute_buy(
                "trend_trail",
                position.symbol,
                position.stop_price,
                quantity=position.quantity,
            )
        self.assertTrue(result.success, result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.strategy.notify_stop_out(position.side, stop_candle_ts)
        return position.stop_price

    def _flip_and_close(self, reverse_side, start_close_5m):
        start_close_5m = float(start_close_5m)
        """Vira o 15m e alimenta 5m até o primeiro CLOSE; devolve o sinal."""
        htf_direction = "down" if reverse_side == "short" else "up"
        last_htf_close = 52380.0 if reverse_side == "short" else 47620.0
        self._feed_htf(
            htf_direction, count=80, start_index=120, start_close=last_htf_close
        )
        self.assertEqual(
            self.strategy._htf_trend, "long" if reverse_side == "long" else "short"
        )
        step_5m = -10.0 if reverse_side == "short" else 10.0
        for index in range(90):
            close = start_close_5m + index * step_5m
            candle_ts = BASE_TS + (131 + index) * CANDLE_5M
            signal = self.strategy.on_candle_closed(
                _candle(
                    candle_ts,
                    close,
                    step=8.0,
                    bearish=reverse_side == "short",
                )
            )
            if signal.type == SignalType.CLOSE:
                self._close_candle_ts = candle_ts
                return signal
        self.fail("CLOSE não foi emitido após a virada confirmada")

    # ---------- causa raiz ----------
    def test_entrada_marca_que_houve_posicao(self):
        position = self._open_long()
        # A entrada marca que houve posição — sem isso, um stop antes do
        # primeiro candle fechado com a posição aberta passava
        # despercebido (a causa raiz do bug de 02/12).
        self.assertTrue(self.strategy._had_position)
        self.assertIsNotNone(position)

    def test_stop_marca_a_saida_na_hora(self):
        position = self._open_long()
        stop_ts = BASE_TS + 131 * CANDLE_5M
        self._stop_out(position, stop_ts)
        self.assertEqual(self.strategy._last_exit_ts, stop_ts)
        self.assertEqual(self.strategy._last_stop_exit_ts, stop_ts)
        self.assertFalse(self.strategy._had_position)
        self.assertIsNone(self.strategy.position)

    # ---------- bug de 02/12 ----------
    def test_bug_02_12_stop_e_reentrada_no_mesmo_candle(self):
        """Posição que viveu menos de 1 candle: stop e nova entrada no mesmo candle.

        Em 02/12 o stop do short e a nova venda caíram no mesmo candle
        (18:45). Aqui a posição abre no candle 130 e toma stop no
        candle 131, sem nenhum candle fechar com ela aberta — antes da
        correção, a saída não era registrada e o rompimento no candle
        131 virava uma nova entrada no mesmo candle do stop.
        """
        position = self._open_long()
        stop_ts = BASE_TS + 131 * CANDLE_5M
        self._stop_out(position, stop_ts)
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", stop_ts)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIn("pausa", signal.reason)
        self.assertEqual(self.strategy._pause_blocks, 1)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_pausa_trava_candle_do_stop_e_seguinte_libera_terceiro_long(self):
        position = self._open_long()
        stop_ts = BASE_TS + 131 * CANDLE_5M
        self._stop_out(position, stop_ts)
        # Candle do stop: travado.
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", stop_ts)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        # Candle seguinte: travado também.
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", stop_ts + CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(self.strategy._pause_blocks, 2)
        # Terceiro candle: liberado, entra de novo.
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", stop_ts + 2 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.BUY)

    def test_pausa_trava_candle_do_stop_e_seguinte_libera_terceiro_short(self):
        position = self._open_short()
        stop_ts = BASE_TS + 131 * CANDLE_5M
        self._stop_out(position, stop_ts)
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", stop_ts)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", stop_ts + CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(self.strategy._pause_blocks, 2)
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", stop_ts + 2 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.SELL)

    def test_pausa_trava_tambem_a_reversao_pos_stop(self):
        """A reversão após stop (lado contrário) também espera os 2 candles.

        A janela de reversão é de 3 candles, então a inversão continua
        possível no terceiro candle — só não no candle do stop nem no
        seguinte.
        """
        position = self._open_long()
        # Vira o 5m para baixa com a posição ainda aberta (o stop não é
        # aplicado no nível da estratégia, só o motor o executa).
        last_close = float(position.entry_price)
        for index in range(60):
            last_close -= 10.0
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (131 + index) * CANDLE_5M,
                    last_close,
                    step=8.0,
                    bearish=True,
                )
            )
        # Vira o 15m para baixa também.
        self._feed_htf("down", count=80, start_index=120, start_close=52380.0)
        self.assertEqual(self.strategy._htf_trend, "short")
        # Stop no candle 191.
        stop_ts = BASE_TS + 191 * CANDLE_5M
        self._stop_out(position, stop_ts)
        # Candle seguinte (192): a reversão para short estaria confirmada,
        # mas a pausa trava.
        signal = self.strategy.on_candle_closed(
            self._confirmation_candle("short", stop_ts + CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(self.strategy._pause_blocks, 1)
        # Terceiro candle (193): a reversão acontece (dentro da janela
        # de 3 candles).
        signal = self.strategy.on_candle_closed(
            self._confirmation_candle("short", stop_ts + 2 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.SELL)

    # ---------- CLOSE não é travado pela pausa ----------
    def test_close_inverte_mesmo_com_pausa_pendente(self):
        """A inversão do CLOSE não consulta a pausa.

        Com posição aberta, a virada confirmada emite CLOSE com a
        entrada contrária junto — mesmo que uma pausa de um stop anterior
        ainda esteja pendente, a inversão acontece. (Na prática, com uma
        só estratégia, a posição aberta e a pausa pendente não coexistem
        no fluxo normal — o stop que criou a pausa fechou a posição —,
        mas a garantia é do caminho de decisão: o CLOSE nunca passa pela
        trava de novas entradas.)
        """
        position = self._open_long()
        # Simula uma pausa pendente de um stop anterior.
        pause_ts = BASE_TS + 131 * CANDLE_5M
        self.strategy._last_stop_exit_ts = pause_ts
        self.strategy._last_exit_ts = pause_ts
        signal = self._flip_and_close("short", position.entry_price)
        self.assertEqual(signal.type, SignalType.CLOSE)
        self.assertEqual(signal.metadata.get("reverse_side"), "short")
        self.assertGreater(signal.metadata.get("reverse_quantity") or 0, 0)
        self.assertGreater(signal.metadata.get("reverse_stop_price") or 0, 0)
        self.assertEqual(self.strategy._pause_blocks, 0)

    def test_motor_inverte_no_close_mesmo_com_pausa_pendente(self):
        position = self._open_long()
        pause_ts = BASE_TS + 131 * CANDLE_5M
        self.strategy._last_stop_exit_ts = pause_ts
        self.strategy._last_exit_ts = pause_ts
        signal = self._flip_and_close("short", position.entry_price)
        self.assertEqual(signal.type, SignalType.CLOSE)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        self.assertIn("Inversão:", result.message)
        new_position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(new_position)
        self.assertEqual(new_position.side, "short")

    # ---------- pausa não trava fechamentos ----------
    def test_pausa_nao_trava_trailing_nem_fechamento_manual(self):
        position = self._open_long()
        pause_ts = BASE_TS + 131 * CANDLE_5M
        self.strategy._last_stop_exit_ts = pause_ts
        self.strategy._last_exit_ts = pause_ts
        # Trailing continua subindo o stop com a pausa pendente.
        signal = self.strategy.on_price_update(float(position.entry_price) + 500.0)
        self.assertEqual(signal.type, SignalType.UPDATE_STOP)
        # Fechamento manual continua funcionando com a pausa pendente.
        result = self.engine.execute_sell(
            "trend_trail", "BTCUSDT", float(position.entry_price) + 500.0,
            close_position=True,
        )
        self.assertTrue(result.success, result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_close_nao_cria_pausa_de_2_candles(self):
        """Fechar por CLOSE só guarda o candle da saída (trava de 1 candle).

        A pausa de 2 candles é só para saídas por stop. Depois de um
        CLOSE sem inversão, a entrada volta já no segundo candle — não
        no terceiro.
        """
        position = self._open_long()
        signal = self._flip_and_close("short", position.entry_price)
        self.assertEqual(signal.type, SignalType.CLOSE)
        close_ts = self._close_candle_ts
        # Trava a inversão no porteiro para o CLOSE fechar sem abrir
        # posição nova (a regra diária não é tocada neste teste).
        self.engine.risk_gate.halt("teste: travar inversão")
        try:
            result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        finally:
            self.engine.risk_gate.resume()
        self.assertTrue(result.success, result.message)
        self.assertIn("Inversão travada", result.message)
        self.assertIsNone(self.db.get_open_position("trend_trail"))
        self.assertEqual(self.strategy._last_stop_exit_ts, 0)
        # A estratégia foi avisada do fechamento (como o motor faz em
        # ``_execute_signal``).
        if result.position is not None:
            self.strategy.confirm_entry(result.position)
        # Candle seguinte ao do CLOSE: travado só pela guarda do candle
        # da saída (1 candle) — e a pausa de stop continua zerada.
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", close_ts + CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(self.strategy._pause_blocks, 0)
        self.assertEqual(self.strategy._last_stop_exit_ts, 0)
        # Segundo candle depois do CLOSE: a entrada volta (short).
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", close_ts + 2 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.SELL)

    # ---------- persistência (restart) ----------
    def test_pausa_sobrevive_a_reiniciar_o_app(self):
        position = self._open_long()
        stop_ts = BASE_TS + 131 * CANDLE_5M
        self._stop_out(position, stop_ts)
        # A hora do stop ficou gravada no banco.
        self.assertEqual(self.db.load_settings().last_stop_exit_ms, stop_ts)
        # "Reinicia o app": estratégia nova no mesmo banco.
        restarted = TrendTrailStrategy(self.db, self.engine)
        self.assertEqual(restarted._last_stop_exit_ts, stop_ts)
        self.assertEqual(restarted._last_exit_ts, stop_ts)
        # Aquece a estratégia nova e tenta entrar: travado no candle
        # seguinte ao stop, liberado no terceiro.
        self._warm_restarted(restarted)
        restarted.entries_enabled = True
        signal = restarted.on_candle_closed(
            self._breakout_candle_restarted(restarted, "up", stop_ts + CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.NONE)
        signal = restarted.on_candle_closed(
            self._breakout_candle_restarted(restarted, "up", stop_ts + 2 * CANDLE_5M)
        )
        self.assertEqual(signal.type, SignalType.BUY)

    def _warm_restarted(self, strategy):
        """Aquece uma estratégia recém-criada (indicadores zerados)."""
        for index in range(120):
            close = 50000.0 + index * 20.0
            strategy.on_higher_timeframe_candle(
                _candle(BASE_TS + index * 900_000, close, step=30.0)
            )
        for index in range(120):
            close = 50000.0 + index * 10.0
            strategy.on_candle_closed(
                _candle(BASE_TS + index * CANDLE_5M, close, step=8.0)
            )
        self.assertTrue(strategy.indicators.is_ready())

    def _breakout_candle_restarted(self, strategy, direction, timestamp):
        values = strategy.indicators.get_values()
        if direction == "up":
            close = values["donchian_upper"] + 5.0
            # Lote 11: volume acima de 1,5x a média dos 20 anteriores.
            return _candle(timestamp, close, step=8.0, volume=200.0)
        close = values["donchian_lower"] - 5.0
        return _candle(timestamp, close, step=8.0, bearish=True, volume=200.0)

    def test_pausa_antiga_ja_nasce_vencida_apos_restart(self):
        """Stop de 1 hora atrás: reiniciar não trava nada."""
        old_stop = BASE_TS
        self.db.record_last_stop_exit(old_stop)
        restarted = TrendTrailStrategy(self.db, self.engine)
        self.assertEqual(restarted._last_stop_exit_ts, old_stop)
        self._warm_restarted(restarted)
        restarted.entries_enabled = True
        signal = restarted.on_candle_closed(
            self._breakout_candle_restarted(
                restarted, "up", BASE_TS + 132 * CANDLE_5M
            )
        )
        self.assertEqual(signal.type, SignalType.BUY)

    # ---------- migração do banco ----------
    def test_banco_antigo_ganha_a_coluna_na_migracao(self):
        """Banco sem a coluna nova: initialize() cria a coluna (default 0)."""
        import sqlite3

        db_path = Path(self.temp_dir.name) / "antigo.db"
        connection = sqlite3.connect(db_path)
        connection.execute(
            "CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1),"
            " binance_api_key TEXT NOT NULL DEFAULT '')"
        )
        connection.commit()
        connection.close()
        old_db = Database(db_path)
        old_db.initialize()
        settings = old_db.load_settings()
        self.assertEqual(settings.last_stop_exit_ms, 0)
        old_db.record_last_stop_exit(12345)
        self.assertEqual(old_db.load_settings().last_stop_exit_ms, 12345)
