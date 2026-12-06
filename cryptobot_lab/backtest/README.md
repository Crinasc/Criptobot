# Backtest honesto

Roda a `trend_trail` de verdade (o mesmo código do robô ao vivo) sobre
candles reais da Binance Futures, numa janela de dias, e mostra o
resultado com os custos explícitos (taxa de 0,04% por lado e derrapagem
de 0,05% por perna). Nada aqui envia ordem nem muda parâmetro nenhum:
o backtest é só régua de calibração — resultado negativo não é
avaliação do robô nem motivo para mudar nada.

## Como rodar

Na pasta do projeto, com o venv do projeto:

```powershell
# Janela de 7 dias — o ciclo semanal (28/11 a 05/12/2026)
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.backtest.runner --days 7

# Janela de 30 dias — a régua (05/11 a 05/12/2026), é o padrão
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.backtest.runner --days 30
```

Sem `--days`, roda 30 dias. O relatório é impresso no terminal e salvo
em JSON na pasta do projeto (`backtest_7d_honesto.json` ou
`backtest_30d_honesto.json`). Para salvar com outro nome:

```powershell
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.backtest.runner --days 7 --out meu_backtest_7d.json
```

No Linux, troque `.\.venv\Scripts\python.exe` por `.venv/bin/python`.

## O que muda entre 7 e 30 dias

Só a janela. As duas terminam no mesmo dia (05/12/2026); a de 7 dias
começa em 28/11 e a de 30 dias em 05/11. Todo o resto é igual: os mesmos
300 candles de aquecimento, as mesmas taxas, a mesma derrapagem, os
mesmos parâmetros da estratégia e o mesmo formato de relatório. O
relatório mostra a janela em destaque (datas e dias), para ninguém
confundir um backtest de 7 dias com um de 30.

## Dentro e fora da amostra

A janela é dividida em dois pedaços: o começo é "dentro da amostra"
(para observar) e o fim é "fora da amostra" (para validar). A divisão é
proporcional — os primeiros ~2/3 dentro, o resto fora:

| Janela | Dentro da amostra | Fora da amostra |
| ------ | ----------------- | --------------- |
| 30 dias | primeiros 20 dias | últimos 10 dias |
| 7 dias | primeiros 5 dias | últimos 2 dias |

Com 7 dias, o "fora da amostra" tem só 2 dias — é uma validação fraca,
porque cabem poucas operações nele. O relatório diz isso com clareza,
em vez de fingir que a validação é forte.

## Comparação com a régua

A régua é o backtest de 30 dias da main (líquido 8.956,22 em
174 operações). Ela só aparece no relatório de 30 dias: comparar uma
janela de 7 dias com a régua seria comparar períodos diferentes, e os
números não seriam comparáveis. Para acompanhar a semana, compare o
backtest de 7 dias com o de 7 dias da semana anterior.

## O que o relatório mostra

Resumo com ganhos, perdas, taxas e derrapagem; motivo de cada
fechamento (stop, trailing, CLOSE ou manual); dentro/fora da amostra;
Monte Carlo (1.000 sorteios, semente fixa 42); as premissas escritas
(o que o backtest assume e o que ele NÃO modela: stop conferido só
dentro do candle de 5 min, funding não modelado, liquidez infinita) e
o que o backtest não prova. Leia as premissas junto com os números —
o número sozinho não diz nada.

Detalhes do código: `runner.py` (busca os candles e roda o robô) e
`report.py` (monta o relatório). Testes em `tests/test_backtest_honesto.py`
e `tests/test_backtest_7d.py`.
