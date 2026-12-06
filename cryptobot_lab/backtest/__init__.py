"""Backtest honesto, separado do robô ao vivo (Lote 9 — Decisão 6).

- ``runner.py``: roda a trend_trail de verdade sobre candles reais da
  Binance, com taxas ida+volta, slippage, motivo de cada fechamento,
  relógio simulado para a regra diária, validação fora da amostra e
  Monte Carlo.
- ``report.py``: monta o relatório com os números, a comparação com a
  régua da main e as premissas escritas (o que é assumido e o que NÃO é
  modelado).

Uso: ``python -m cryptobot_lab.backtest.runner --out resultado.json``.
Nenhum parâmetro da estratégia muda por causa do backtest: ele é só
régua de calibração.
"""
