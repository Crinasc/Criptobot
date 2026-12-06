"""Testes do Lote 11 — filtro de volume no rompimento.

A entrada por rompimento só vale se o volume do candle for maior que
1,5x a média dos 20 candles anteriores de 5 min. Rompimento com volume
é mais gente entrando junto — o movimento tem mais chance de continuar;
rompimento com volume baixo pode ser só barulho, e o robô fica de fora.

O que estes testes garantem:
- rompimento com volume alto entra (long e short);
- rompimento com volume baixo NÃO entra, e o bloqueio é contado;
- volume exatamente no limite (1,5x) NÃO entra — a regra é "maior que";
- a média usa só os candles ANTERIORES (o candle atual não entra nela);
- a reversão pós-stop NÃO passa pelo filtro (entra mesmo com volume baixo);
- o CLOSE NÃO passa pelo filtro (fecha mesmo com volume baixo);
- o trailing NÃO passa pelo filtro (continua com volume baixo);
- o multiplicador (1,5) e a janela (20) são configurações guardadas no
  banco e lidas pela estratégia; banco antigo ganha os padrões sozinho;
- multiplicador ou janela zerados desligam o filtro.
- o histórico guardado acompanha a janela configurada (correção do
  achado Codex P2 no PR #18): janela 75 e janela 100 entram
  normalmente; a janela 20 continua igual (histórico de 75 candles);
  aumentar a janela na tela e reiniciar o motor não trava o robô.
"""

import json
import tempfile
import unittest
from pathlib import Path

from cryptobot_lab.core.engine import ExecutionEngine
from cryptobot_lab.core.indicators import Candle
from cryptobot_lab.core.strategy import SignalType, TrendTrailStrategy
from cryptobot_lab.data.database import Database


BASE_TS = 1_700_000_000_000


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


class VolumeFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "volume.db")
        self.db.initialize()
        self.engine = ExecutionEngine(self.db)
        self.strategy = TrendTrailStrategy(self.db, self.engine)
        self.strategy.entries_enabled = False

    def tearDown(self):
        self.temp_dir.cleanup()

    # ---------- aquecimento ----------
    def _feed_htf(self, direction, count=120):
        step = 20.0 if direction == "up" else -20.0
        for index in range(count):
            close = 50000.0 + index * step
            self.strategy.on_higher_timeframe_candle(
                _candle(
                    BASE_TS + index * 900_000,
                    close,
                    step=30.0,
                    bearish=direction == "down",
                )
            )
        self.assertEqual(
            self.strategy._htf_trend, "long" if direction == "up" else "short"
        )

    def _feed_5m(self, direction, count=120):
        step = 10.0 if direction == "up" else -10.0
        for index in range(count):
            close = 50000.0 + index * step
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + index * 300_000,
                    close,
                    step=8.0,
                    bearish=direction == "down",
                )
            )
        self.assertTrue(self.strategy.indicators.is_ready())

    def _breakout_candle(self, direction, timestamp, volume=200.0):
        values = self.strategy.indicators.get_values()
        if direction == "up":
            close = values["donchian_upper"] + 5.0
            return _candle(timestamp, close, step=8.0, volume=volume)
        close = values["donchian_lower"] - 5.0
        return _candle(timestamp, close, step=8.0, bearish=True, volume=volume)

    def _open_long(self):
        """Aquece em alta e abre long no rompimento com volume alto."""
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True
        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )
        self.assertEqual(signal.type, SignalType.BUY)
        result = self.engine.execute_decision("trend_trail", "BTCUSDT", signal)
        self.assertTrue(result.success, result.message)
        position = self.db.get_open_position("trend_trail")
        self.assertIsNotNone(position)
        return position

    def _strategy_with_window(self, window):
        """Estratégia nova lendo a janela do banco.

        É o que acontece ao vivo quando o Cristiano muda a janela na
        tela de Estratégias e salva: a tela grava no banco e reinicia
        o motor, e a próxima estratégia já nasce com o histórico do
        tamanho da janela nova.
        """
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        params["volume_window"] = window
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
            conn.commit()
        return TrendTrailStrategy(self.db, self.engine)

    def _use_window(self, window):
        """Troca a estratégia do teste por uma com a janela pedida."""
        self.strategy = self._strategy_with_window(window)
        # Como no setUp: entradas desligadas durante o aquecimento,
        # para os candles do aquecimento não contarem como bloqueios.
        self.strategy.entries_enabled = False
        return self.strategy

    # ---------- janela grande (correção do achado Codex P2, PR #18) ----------
    def test_janela_75_entra_normalmente(self):
        # A armadilha: o histórico guardava só 75 candles, e a janela
        # 75 precisa de 76 (75 anteriores + o atual). Antes da correção
        # a média vinha vazia e TODOS os rompimentos eram bloqueados,
        # sem avisar. Agora o histórico tem 76 e o rompimento entra.
        self._use_window(75)
        self.assertEqual(self.strategy.indicators.candles.maxlen, 76)
        self._feed_htf("up")
        self._feed_5m("up")
        self.assertEqual(self.strategy._previous_volume_average(75), 100.0)
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_janela_100_entra_normalmente(self):
        # O campo da tela aceita até 100: com janela 100 o histórico
        # tem 101 candles, a média dos 100 anteriores é 100 e o
        # rompimento com volume 200 entra — o robô não trava.
        self._use_window(100)
        self.assertEqual(self.strategy.indicators.candles.maxlen, 101)
        self._feed_htf("up")
        self._feed_5m("up")
        self.assertEqual(self.strategy._previous_volume_average(100), 100.0)
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_janela_20_continua_igual(self):
        # Com a janela padrão nada muda: o histórico continua com 75
        # candles (o piso de sempre) e o rompimento com volume alto
        # entra como antes da correção.
        self.assertEqual(self.strategy.indicators.candles.maxlen, 75)
        self._feed_htf("up")
        self._feed_5m("up")
        self.assertEqual(self.strategy._previous_volume_average(20), 100.0)
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_aumentar_janela_para_100_na_tela_e_o_filtro_continua(self):
        # O fluxo da tela: começa com janela 20 (histórico de 75),
        # o Cristiano aumenta para 100 e salva, o motor reinicia e a
        # estratégia nova já nasce com histórico de 101 — o filtro
        # continua funcionando e o rompimento entra.
        self.assertEqual(self.strategy.indicators.candles.maxlen, 75)
        self._use_window(100)
        self.assertEqual(self.strategy.indicators.candles.maxlen, 101)
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_historico_acompanha_a_janela(self):
        # A regra do tamanho: histórico = maior entre o piso de 75
        # candles e a janela + 1 (o candle atual também fica guardado).
        cases = {0: 75, 20: 75, 50: 75, 74: 75, 75: 76, 100: 101}
        for window, expected in cases.items():
            with self.subTest(window=window):
                strategy = self._strategy_with_window(window)
                self.assertEqual(
                    strategy.indicators.candles.maxlen, expected
                )

    # ---------- rompimento com volume ----------
    def test_rompimento_com_volume_alto_entra_long(self):
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_rompimento_com_volume_alto_entra_short(self):
        self._feed_htf("down")
        self._feed_5m("down")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", BASE_TS + 130 * 300_000, volume=200.0)
        )

        self.assertEqual(signal.type, SignalType.SELL)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_rompimento_com_volume_baixo_nao_entra_long(self):
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=100.0)
        )

        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIn("volume", signal.reason.lower())
        self.assertEqual(self.strategy._volume_blocks, 1)
        self.assertIsNone(self.db.get_open_position("trend_trail"))

    def test_rompimento_com_volume_baixo_nao_entra_short(self):
        self._feed_htf("down")
        self._feed_5m("down")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("down", BASE_TS + 130 * 300_000, volume=100.0)
        )

        self.assertEqual(signal.type, SignalType.NONE)
        self.assertIn("volume", signal.reason.lower())
        self.assertEqual(self.strategy._volume_blocks, 1)

    def test_volume_exatamente_no_limite_nao_entra(self):
        # A regra é "maior que" 1,5x — exatamente 1,5x (150 com média
        # 100) NÃO confirma o rompimento.
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=150.0)
        )

        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(self.strategy._volume_blocks, 1)

    def test_volume_um_pouco_acima_do_limite_entra(self):
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=151.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_media_nao_inclui_o_candle_atual(self):
        # Depois do aquecimento (só candles de volume 100), um candle
        # de volume 500 entra na série: a média dos 20 anteriores tem
        # que continuar 100 — se o candle atual entrasse na própria
        # média, ela seria 120 e a régua ficaria errada.
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.on_candle_closed(
            _candle(BASE_TS + 130 * 300_000, 51200.0, step=8.0, volume=500.0)
        )
        self.assertEqual(self.strategy._previous_volume_average(20), 100.0)

    def test_janela_personalizada_muda_a_media(self):
        # 6 candles recentes de volume 300 sobre uma base de 100: com
        # janela 5 a média é 300 (volume 400 não confirma); com janela
        # 20 a média é 150 (volume 400 confirma). A média exclui o
        # último candle da série — no fluxo real, ele é o candle de
        # rompimento que está sendo avaliado.
        self._feed_htf("up")
        self._feed_5m("up")
        for index in range(6):
            close = 50000.0 + (120 + index) * 10.0
            self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (120 + index) * 300_000,
                    close,
                    step=8.0,
                    volume=300.0,
                )
            )
        self.assertEqual(self.strategy._previous_volume_average(5), 300.0)
        self.assertEqual(self.strategy._previous_volume_average(20), 150.0)
        probe = _candle(BASE_TS + 130 * 300_000, 51300.0, volume=400.0)
        self.strategy.params["volume_window"] = 5
        self.assertFalse(self.strategy._volume_confirmed(probe))
        self.strategy.params["volume_window"] = 20
        self.assertTrue(self.strategy._volume_confirmed(probe))

    # ---------- o filtro NÃO vale para o resto ----------
    def test_reversao_pos_stop_com_volume_baixo_entra(self):
        # A reversão depois do stop não passa pelo filtro: ela já tem
        # confirmação dupla (virada dos dois timeframes + candle de
        # confirmação) e a janela é de só 3 candles. Volume 100 (igual
        # à média) tem que entrar do mesmo jeito.
        self._feed_htf("down")
        self._feed_5m("down")
        ema_fast = self.strategy.indicators.ema_fast.get_last()
        candle = _candle(
            BASE_TS + 130 * 300_000, ema_fast - 100.0, step=20.0,
            bearish=True, volume=100.0,
        )
        self.strategy._stop_out_side = "long"
        self.strategy._stop_out_ts = candle.timestamp - 300_000
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(candle)

        self.assertEqual(signal.type, SignalType.SELL)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_close_nao_passa_pelo_filtro(self):
        # Com posição aberta, a virada confirmada fecha mesmo com
        # volume baixo em todos os candles — fechar nunca precisa de
        # permissão do filtro.
        position = self._open_long()
        self._feed_htf("down", count=80)
        # Vira o 15m: alimenta 80 candles de 15m de baixa por cima do
        # aquecimento (o último define a direção).
        self.assertEqual(self.strategy._htf_trend, "short")
        signal = SignalType.NONE
        for index in range(90):
            close = float(position.entry_price) - index * 10.0
            signal = self.strategy.on_candle_closed(
                _candle(
                    BASE_TS + (131 + index) * 300_000,
                    close,
                    step=8.0,
                    bearish=True,
                    volume=100.0,
                )
            )
            if signal.type == SignalType.CLOSE:
                break
        self.assertEqual(signal.type, SignalType.CLOSE)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_trailing_nao_passa_pelo_filtro(self):
        # Com posição aberta, candles de volume baixo não travam o
        # trailing: o stop continua subindo pelo preço.
        position = self._open_long()
        signal = self.strategy.on_price_update(float(position.entry_price) + 500.0)
        self.assertEqual(signal.type, SignalType.UPDATE_STOP)
        self.assertEqual(self.strategy._volume_blocks, 0)
        # Candle de 5m com volume baixo e posição aberta: nada de
        # bloqueio por volume, só gestão da posição.
        signal = self.strategy.on_candle_closed(
            _candle(
                BASE_TS + 131 * 300_000,
                float(position.entry_price) + 500.0,
                step=8.0,
                volume=100.0,
            )
        )
        self.assertEqual(signal.type, SignalType.NONE)
        self.assertEqual(signal.reason, "posicao aberta")
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_filtro_desligado_com_multiplicador_zero(self):
        # Zero no multiplicador desliga o filtro: rompimento com volume
        # baixo volta a entrar.
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.params["volume_multiplier"] = 0
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=100.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    def test_filtro_desligado_com_janela_zero(self):
        self._feed_htf("up")
        self._feed_5m("up")
        self.strategy.params["volume_window"] = 0
        self.strategy.entries_enabled = True

        signal = self.strategy.on_candle_closed(
            self._breakout_candle("up", BASE_TS + 130 * 300_000, volume=100.0)
        )

        self.assertEqual(signal.type, SignalType.BUY)
        self.assertEqual(self.strategy._volume_blocks, 0)

    # ---------- configuração no banco ----------
    def test_configuracao_padrao_no_banco(self):
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        self.assertEqual(params["volume_multiplier"], 1.5)
        self.assertEqual(params["volume_window"], 20)
        self.assertEqual(self.strategy._num("volume_multiplier", 0), 1.5)
        self.assertEqual(self.strategy._int("volume_window", 0), 20)

    def test_banco_antigo_ganha_os_parametros_na_migracao(self):
        # Banco que nasceu sem o filtro: tirar os dois parâmetros e
        # abrir de novo preenche os padrões, sem tocar valor
        # personalizado.
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        del params["volume_multiplier"]
        del params["volume_window"]
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
            conn.commit()
        self.db.initialize()
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        self.assertEqual(params["volume_multiplier"], 1.5)
        self.assertEqual(params["volume_window"], 20)

        params["volume_multiplier"] = 2.0
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
            conn.commit()
        self.db.initialize()
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        self.assertEqual(params["volume_multiplier"], 2.0)
        self.assertEqual(params["volume_window"], 20)

    def test_estrategia_nova_le_o_multiplicador_do_banco(self):
        # Mudar o multiplicador no banco muda o comportamento da
        # próxima estratégia criada — sem mexer em código.
        params = json.loads(self.db.get_strategy("trend_trail").parameters)
        params["volume_multiplier"] = 3.0
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE strategies SET parameters = ? WHERE id = 'trend_trail'",
                (json.dumps(params),),
            )
            conn.commit()
        fresh = TrendTrailStrategy(self.db, self.engine)
        self.assertEqual(fresh._num("volume_multiplier", 0), 3.0)


if __name__ == "__main__":
    unittest.main()
