# CryptoBot Lab

App local Streamlit + motor de trading. Código e respostas ao usuário em português. Não há linter, typecheck nem pytest configurados: a suíte é `unittest`.

## Estado atual (pós-PRs #1 a #16, main `2da3344`)

- O projeto é **só Futures (USD-M)**: todo o código Spot foi removido (PR #2). Não existe mais produto Spot, tela Spot nem cliente Spot.
- Os 5 achados críticos da auditoria foram corrigidos (PR #3): expiração da direção do 15m após 30 min (2 candles) sem candle novo (NF5); trava contra dois motores na mesma base (`engine.lock`) + índice único de posição aberta (B4.5/C10); stop com `clientAlgoId` único e reconciliação de stops órfãos (N1/S2.3); retry com espera para erros 429/-1003/timeout da Binance, até 3 tentativas (B4.1/I10); posição importada sem stop bloqueia novas entradas no símbolo, sem criar stop automático (S2.6).
- Limpeza concluída em lotes (PRs #4 a #10): docs corrigidos e `kilo.json` removido (PR #4); código morto apagado (PR #5); chaves Testnet Spot mortas removidas (PR #6); duplicados unificados (PR #7); desempenho do dashboard e do motor (PR #8); pastas reorganizadas (PR #9); FIFO long/short reescrito (PR #10). Suíte: **247 testes passando**.
- Lote 8 (separar decidir de executar + porteiro único de risco) foi juntado (PR #11, main `b37fddcc`): estratégia só decide, `RiskGate` (`core/risk.py`) autoriza ou trava a entrada, `OrderExecutor` (`core/execution.py`) envia a ordem, confere o fill e registra o que executou; o motor (`core/engine.py`) orquestra. Nenhum parâmetro, sinal ou regra mudou. Suíte: **263 testes passando** (247 + 16 novos).
- Lote 9 — Decisão 1 (CLOSE na trend_trail) foi juntado (PR #12, main `0e12abbe`): com posição aberta, se o 15m e o 5m virarem para o lado contrário e o candle de 5m confirmar, a estratégia emite `SignalType.CLOSE` — fecha a posição com lucro ou prejuízo (a tese morreu) e inverte se a entrada contrária passar pelo porteiro; o fechamento nunca é travado pela regra do dia, só a nova entrada pode ser. Nenhum parâmetro de trailing/stop, regra diária ou tamanho mudou. Suíte: **273 testes passando** (263 + 10 novos).
- Lote 9 — Decisão 3 (remover as estratégias legadas) foi juntado (PR #13, main `8b7b9c79`): só a `trend_trail` tem código — as outras três estratégias e os testes delas foram removidos, e banco novo só nasce com a `trend_trail`. Banco antigo com uma estratégia removida ativa cai para a `trend_trail` na carga do banco (migração em `Database.initialize()`): a antiga fica desativada, a linha continua no banco e a posição aberta dela continua protegida pelo stop. Nenhum parâmetro, sinal ou regra mudou. Suíte: **275 testes passando** (273 − 1 removido + 3 novos do fallback).
- Lote 9 — Decisão 2 (pausa de 2 candles após o stop) foi juntado (PR #14, main `0de51ddd`): depois que um stop fecha uma posição, nenhuma nova entrada acontece no candle do stop nem no seguinte (só no terceiro, candles de 5 min); a causa raiz foi corrigida (`confirm_entry` marca `_had_position` e `notify_stop_out` marca a saída na hora, com a hora do stop gravada no banco em `settings.last_stop_exit_ms`, então a pausa sobrevive a reiniciar o app). A inversão do CLOSE não é travada pela pausa, nem os fechamentos, nem a regra diária. Nenhum parâmetro de trailing/stop, regra diária ou tamanho mudou. Suíte: **288 testes passando** (275 + 13 novos da pausa).
- Lote 9 — Decisão 4 (dinheiro em Decimal) foi juntado (PR #15, main `4b588879`): todo o dinheiro do app virou `Decimal` (`cryptobot_lab/money.py`): patrimônio/carteira, saldos, P&L realizado e aberto (FIFO), taxas/spread/slippage, preços de entrada/saída/stop e regra diária. O `Decimal` nasce na fronteira com a Binance e com o banco (texto da API e do banco viram `Decimal` na entrada, nunca passam por `float`); no SQLite novo o dinheiro é guardado como TEXTO, e banco antigo com valores em número (REAL) continua carregando e vira `Decimal` na leitura (migração de leitura, sem reescrever o banco). Na tela o dinheiro vira texto com 2 casas, como antes. Arredondamento só na exibição e nos valores que a Binance exige — nunca no meio da conta. Quantidades (BTC) continuam `float` no banco e no código; preços de candle e indicadores (EMA/ATR/ADX) continuam `float` (são medidas para decidir, não dinheiro) e viram `Decimal` só quando entram na contabilidade; percentuais e taxas continuam `float`. Correção de comportamento encontrada na migração: o trailing comparava o stop gravado (`Decimal`) com o stop novo (`float`) com `==`, o que dá falso para dízimas — agora compara `Decimal` com `Decimal` (`strategy.py`, `_trail_stop`/`_trail_stop_short`). Nenhum parâmetro, sinal, regra ou tamanho mudou; backtest de 30 dias (régua) bateu até os centavos com o "antes". Suíte: **295 testes passando** (288 + 7 novos de Decimal).
- Lote 9 — Decisão 5 (dimensionamento por risco) foi juntado (PR #16, main `2da3344`): o tamanho da entrada sai da conta `risco ÷ distância até o stop`, com a taxa taker (0,04% por lado) incluída — ideia do Jesse (`qty = min(risk_qty, max_qty)`). Risco de **2% do patrimônio por operação** (escolha do Cristiano, 2026-12-06; antes era 1%) e **teto de 20% por entrada** (antes o teto era o tamanho fixo). Os dois valores são parâmetros da `trend_trail` no banco (`risk_per_trade_pct`, `max_position_pct`), aparecem na tela de Estratégias e podem ser mudados lá sem mexer em código; bancos antigos com o padrão 1% migram para 2% sozinhos na abertura do app (valor personalizado não é tocado). A conta é toda em `Decimal` (`_sizing_breakdown` em `strategy.py`); sinais, regra diária, porteiro, pausa e CLOSE intocados. Atenção: com risco de 2%, um único stop já bate o limite de perda do dia num dia sem lucro — consequência da escolha de 2%, não bug. Suíte: **309 testes passando** (295 + 14 novos do risco).
- Lote 9 — Decisão 6 (backtest honesto, PR para revisão, sem merge): o backtest agora mora dentro do projeto (`cryptobot_lab/backtest/runner.py` + `report.py`) e roda a `trend_trail` de verdade sobre candles reais da Binance, em vez do script solto fora do repo. Taxas ida+volta (0,04% por lado) e **slippage de 0,05% por perna** cobrados como custo visível; motivo de cada fechamento (stop, trailing, CLOSE, manual); premissas escritas no relatório (o que é assumido e o que NÃO é modelado: stop conferido só dentro do candle de 5 min, funding não modelado, liquidez infinita); validação fora da amostra (primeiros 20 dias para observar, últimos 10 para validar) e Monte Carlo (1.000 sorteios reembaralhando as operações, semente fixa 42). Correção de modelo encontrada: o script solto deixava os 30 dias caírem todos no mesmo dia do calendário, e a regra diária travava as entradas depois da primeira perda acumulada — aqui o relógio é simulado (cada trade leva a data do candle) e cada dia tem seu próprio limite, como ao vivo. Por isso os números mudam em relação à régua antiga (líquido 9.615,93 em 103 operações): a diferença vem do modelo mais honesto (slippage + relógio), não de mudança na estratégia. Nenhum parâmetro, sinal, regra ou tamanho mudou; backtest continua sendo só régua de calibração. Suíte: **333 testes passando** (309 + 24 novos do backtest honesto).
- Lote 11 — filtro de volume no rompimento (PR para revisão, sem merge): a entrada por rompimento só vale se o volume do candle for maior que **1,5x a média dos 20 candles anteriores de 5 min** (`_volume_confirmed` em `core/strategy.py`, aplicado em `on_candle_closed` depois de decidido o lado). A média usa só os candles anteriores — o candle de rompimento não entra na própria média. Vale SÓ para o rompimento: a reversão pós-stop não passa pelo filtro (já tem confirmação dupla e janela de 3 candles), o CLOSE também não (fechar nunca precisa de permissão, e a inversão do CLOSE é reversão, não rompimento), e trailing, stop, regra diária e pausa não mudam. Os dois valores são parâmetros da `trend_trail` no banco (`volume_multiplier`, `volume_window`), com seed e migração para bancos antigos em `Database.initialize()` e campos na tela de Estratégias ("Filtro de volume no rompimento"); zero no multiplicador ou na janela desliga o filtro. O backtest conta os bloqueios (`_volume_blocks` → `volume_blocks` no resultado e no relatório) e o texto "por que mudou" agora inclui o filtro. Correção pequena junto: a premissa do Monte Carlo dizia "174 operações" fixo — agora usa o número real de operações do backtest. Backtest honesto de 30 dias (05/11–05/12, BTC): antes líquido 8.956,22 em 174 operações (30 ganhos, 144 perdas); depois líquido 9.186,67 em 143 operações (21 ganhos, 122 perdas), com **121 entradas bloqueadas pelo filtro** — melhorou 230,45, mas continua negativo; é só régua de calibração. Suíte: **350 testes passando** (334 + 16 novos do filtro).
- Limite de perda do dia (`cryptobot_lab/core/daily_loss.py`): limite = maior entre 2% do patrimônio total e 50% do lucro já feito no dia (UTC); quando bate, sem novas entradas no dia, posições abertas seguem protegidas pelo stop.

## Árvore de pastas (Lote 6)

Cada pasta tem um trabalho só; só o endereço do arquivo mudou, nenhuma função mudou de comportamento:

```text
cryptobot_lab/
├── __init__.py        # não reexporta nomes
├── paths.py           # diretório de dados (CRYPTOBOT_DATA_DIR)
├── logging_setup.py   # configuração de logs
├── app_restart.py     # reinício da aplicação
├── core/              # o robô em si: engine (orquestra), execution (executor), risk (porteiro), daily_loss, strategy, indicators, background_engine
├── exchange/          # fala com a Binance: futures_client, history_sync, auto_sync
├── data/              # guarda no banco: database, account_analytics, transaction_view
├── simulation/        # dinheiro de mentira: cost_calculator (a carteira simulada ainda vive dentro de core/engine.py — extrair é trabalho de outro lote)
├── ui/                # interface: theme, engine_manager, pages/ (dashboard, strategies, transactions, history, settings)
└── backtest/          # backtest honesto (Lote 9 — Decisão 6): runner.py roda a trend_trail real sobre candles reais; report.py monta o relatório com taxas, slippage, motivo de cada fechamento, premissas, fora da amostra e Monte Carlo
```

O `engine.lock` e o banco continuam ao lado do banco, via `data_directory()` — não dependem da pasta do código.

## Comandos

Use o interpretador do venv, não o `python` global:

```powershell
& '.\.venv\Scripts\python.exe' -m unittest discover -s tests
& '.\.venv\Scripts\python.exe' -m unittest tests.test_account_analytics -v
& '.\.venv\Scripts\python.exe' .\start.py
```

`start.py` sobe `app.py` em `http://127.0.0.1:8501` com `--server.fileWatcherType=none`. Alteração de código **não recarrega**; é preciso encerrar o processo e subir de novo. Não rode `python -m cryptobot_lab.core.background_engine` junto com `start.py` na mesma base: os dois operam as mesmas estratégias.

## Dados e testes

- Banco real: `%LOCALAPPDATA%\CryptoBotLab\cryptobot.sqlite3`. Chaves da API ficam nesse banco, não no repositório.
- `CRYPTOBOT_DATA_DIR` troca o diretório de dados. Testes que importam `app.py` precisam desse override; sem ele o teste grava na base real.
- Aviso `missing ScriptRunContext` nos testes de UI é esperado.

## Conta Binance

- Ambiente ativo é `settings.binance_environment` (`demo` ou `testnet`). Cada um tem chaves próprias. Sync automático só roda em conta validada: `futures_connected`, chaves e `futures_last_checked_at` preenchidos. O robô opera só em USD-M Futures (`settings.execution_product` é sempre `usdm_futures`; bancos antigos com `spot` são migrados em `initialize()`).
- No Demo, a chave do Demo vale para o Futures (`effective_futures_api_key` faz o fallback para `binance_api_key`); no Testnet, o Futures usa `futures_api_key/secret` próprios. As chaves Testnet Spot (`binance_testnet_*`) eram legado morto e foram removidas (Lote 3): bancos antigos que ainda têm essas colunas continuam carregando, pois nada as lê.
- No Futures, o cliente usa `demo=True` (base `https://demo-fapi.binance.com/fapi`) no Demo ou `testnet=True` no Testnet, configura One-way + Isolated + 1× e envia `STOP_MARKET` via `futures_create_algo_order` com `triggerPrice` e `closePosition=true`.
- A sincronização é uma thread de fundo (`start_auto_sync`). A página não consulta a Binance nem mostra spinner. O cache fica em `cryptobot.sqlite3.sync.json`, ao lado do banco. Saldo: TTL 15s, polling 10s. Histórico: 120s. Dashboard/Transações usam `st.fragment(run_every=15)`.
- Saldo exibido vem de `get_account_overview` do cliente Futures (patrimônio = carteira + P&L aberto; disponível e margem em uso). A carteira local só aparece se não houver snapshot.
- O resultado do dashboard vem da contabilidade local do motor (P&L realizado + aberto das posições que ele gerencia); o saldo total é o patrimônio real da conta Futures na Binance.
- Deduplicação de ordem importada: `futures:demo:orderId` / `futures:testnet:orderId`. Ordens antigas com prefixo `demo:` (era Spot) continuam no histórico como fatos passados.
- `preferred_snapshot` usa a conta ativa se ela tiver saldo; senão, a conta validada com maior patrimônio.

## Motor

`app.py` chama `ensure_engine_running` a cada rerun do Streamlit. A instância vive no processo (`engine_manager`), não em cada rerun. `bot_enabled=0` bloqueia novas entradas; posição aberta continua com stop/trailing. `execution_mode=demo` envia ordem MARKET real para a Demo Futures. Não ligue o motor em teste contra a base real com estratégia ativa.

- Quem faz o quê (Lote 8): a estratégia só DECIDE (devolve um sinal de compra/venda/segurar, com quantidade e stop); o motor executa a decisão (`execute_decision`): a entrada passa pelo porteiro único de risco (`RiskGate`, em `core/risk.py`) e vai ao executor (`OrderExecutor`, em `core/execution.py`), que envia a ordem, confere o fill e registra o que executou de verdade. Fechamentos (stop/trailing/manual) nunca passam pelo porteiro.
- O porteiro tem 3 estados: `normal` (entradas liberadas), `so_reduzir` (regra diária bateu ou há posição sem stop no símbolo: sem novas entradas, fechar/reduzir liberado) e `parado` (travado manualmente com `halt()`, até `resume()`; a regra diária sozinha nunca produz `parado`). A regra diária é a mesma de sempre (`core/daily_loss.py`): limite = maior entre 2% do patrimônio e 50% do lucro do dia (UTC); se a checagem falhar, o porteiro não bloqueia (fail-open com log).

- Toda entrada exige `stop_price > 0`. No Futures há short real: `execute_sell` abre venda com stop acima e `execute_buy` fecha com `reduce_only`.
- O stop é local: o motor checa o preço a cada 10s e também o `low/high` de cada candle fechado. As estratégias não fecham posição sozinhas.
- No Futures Demo o stop também é enviado como `STOP_MARKET` (`closePosition=true`). O trailing cancela a ordem antiga e envia a nova; se a corretora recusar, o stop local antigo continua valendo.
- `TrendTrailStrategy` (`trend_trail`) usa `higher_timeframe` (padrão `15m`) como filtro de direção: EMA 21/55 + ADX no 15m liberam long ou short, e o candle de 5m dá o gatilho (rompimento Donchian ou reversão pós-stop). O warm-up busca os dois timeframes; o motor processa o 15m antes do 5m no mesmo ciclo. Com posição aberta, a virada confirmada (15m e 5m virados + candle de confirmação) emite CLOSE: o motor fecha pelo executor e inverte se o porteiro liberar a nova entrada; o fechamento em si nunca é travado pela regra do dia.
- Após um stop, `notify_stop_out` guarda lado e timestamp; a reversão só é aceita no candle seguinte dentro da janela (`reversal_window_candles`) e com confirmação do 5m.
- `strategies_seeded` em `settings`: as estratégias padrão são criadas uma única vez. Excluir uma estratégia é definitivo; `initialize()` não a recria.
- Estratégia do banco sem classe correspondente não entra no motor, mas uma posição aberta dela continua protegida pelo stop (varredura de todas as posições abertas). Exceção (Lote 9 — Decisão 3): se uma estratégia removida estava ATIVA no banco, a `trend_trail` assume no lugar dela na carga do banco e a antiga fica desativada.
- Na tela Configurações há dois botões: **Reiniciar motor** (relê o banco, não recarrega código) e **Reiniciar aplicação** (derruba o processo Streamlit e sobe outro via `start.py`; é o único que aplica alteração de código).
- O P&L realizado desconta taxa de entrada e de saída. A tela do dashboard tem um cartão por posição aberta com preço, stop e resultado líquido.
- Enquanto o processo da aplicação estiver encerrado, o stop local não é executado. No Futures Demo, a ordem `STOP_MARKET` na Binance cobre esse intervalo.
