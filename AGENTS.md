# CryptoBot Lab

App local Streamlit + motor de trading. Código e respostas ao usuário em português. Não há linter, typecheck nem pytest configurados: a suíte é `unittest`.

## Estado atual (pós-PRs #2 e #3, main `6e0849ef`)

- O projeto é **só Futures (USD-M)**: todo o código Spot foi removido (PR #2). Não existe mais produto Spot, tela Spot nem cliente Spot.
- Os 5 achados críticos da auditoria foram corrigidos (PR #3): expiração da direção do 15m após 30 min (2 candles) sem candle novo (NF5); trava contra dois motores na mesma base (`engine.lock`) + índice único de posição aberta (B4.5/C10); stop com `clientAlgoId` único e reconciliação de stops órfãos (N1/S2.3); retry com espera para erros 429/-1003/timeout da Binance, até 3 tentativas (B4.1/I10); posição importada sem stop bloqueia novas entradas no símbolo, sem criar stop automático (S2.6).
- Limite de perda do dia (`cryptobot_lab/daily_loss.py`): limite = maior entre 2% do patrimônio total e 50% do lucro já feito no dia (UTC); quando bate, sem novas entradas no dia, posições abertas seguem protegidas pelo stop.

## Comandos

Use o interpretador do venv, não o `python` global:

```powershell
& '.\.venv\Scripts\python.exe' -m unittest discover -s tests
& '.\.venv\Scripts\python.exe' -m unittest tests.test_account_analytics -v
& '.\.venv\Scripts\python.exe' .\start.py
```

`start.py` sobe `app.py` em `http://127.0.0.1:8501` com `--server.fileWatcherType=none`. Alteração de código **não recarrega**; é preciso encerrar o processo e subir de novo. Não rode `python -m cryptobot_lab.background_engine` junto com `start.py` na mesma base: os dois operam as mesmas estratégias.

## Dados e testes

- Banco real: `%LOCALAPPDATA%\CryptoBotLab\cryptobot.sqlite3`. Chaves da API ficam nesse banco, não no repositório.
- `CRYPTOBOT_DATA_DIR` troca o diretório de dados. Testes que importam `app.py` precisam desse override; sem ele o teste grava na base real.
- Aviso `missing ScriptRunContext` nos testes de UI é esperado.

## Conta Binance

- Ambiente ativo é `settings.binance_environment` (`demo` ou `testnet`). Cada um tem chaves próprias. Sync automático só roda em conta validada: `futures_connected`, chaves e `futures_last_checked_at` preenchidos. O robô opera só em USD-M Futures (`settings.execution_product` é sempre `usdm_futures`; bancos antigos com `spot` são migrados em `initialize()`).
- No Demo, a chave do Demo vale para o Futures (`effective_futures_api_key` faz o fallback para `binance_api_key`); no Testnet, o Futures usa `futures_api_key/secret` próprios. As chaves Testnet Spot (`binance_testnet_*`) são legado morto e **não são necessárias para nada** — os campos só continuam no banco para não quebrar bancos antigos (ver comentário em `cryptobot_lab/database.py`).
- No Futures, o cliente usa `demo=True` (base `https://demo-fapi.binance.com/fapi`) no Demo ou `testnet=True` no Testnet, configura One-way + Isolated + 1× e envia `STOP_MARKET` via `futures_create_algo_order` com `triggerPrice` e `closePosition=true`.
- A sincronização é uma thread de fundo (`start_auto_sync`). A página não consulta a Binance nem mostra spinner. O cache fica em `cryptobot.sqlite3.sync.json`, ao lado do banco. Saldo: TTL 15s, polling 10s. Histórico: 120s. Dashboard/Transações usam `st.fragment(run_every=15)`.
- Saldo exibido vem de `get_account_overview` do cliente Futures (patrimônio = carteira + P&L aberto; disponível e margem em uso). A carteira local só aparece se não houver snapshot.
- O resultado do dashboard vem da contabilidade local do motor (P&L realizado + aberto das posições que ele gerencia); o saldo total é o patrimônio real da conta Futures na Binance.
- Deduplicação de ordem importada: `futures:demo:orderId` / `futures:testnet:orderId`. Ordens antigas com prefixo `demo:` (era Spot) continuam no histórico como fatos passados.
- `preferred_snapshot` usa a conta ativa se ela tiver saldo; senão, a conta validada com maior patrimônio.

## Motor

`app.py` chama `ensure_engine_running` a cada rerun do Streamlit. A instância vive no processo (`engine_manager`), não em cada rerun. `bot_enabled=0` bloqueia novas entradas; posição aberta continua com stop/trailing. `execution_mode=demo` envia ordem MARKET real para a Demo Futures. Não ligue o motor em teste contra a base real com estratégia ativa.

- Toda entrada exige `stop_price > 0`. No Futures há short real: `execute_sell` abre venda com stop acima e `execute_buy` fecha com `reduce_only`.
- O stop é local: o motor checa o preço a cada 10s e também o `low/high` de cada candle fechado. As estratégias não fecham posição sozinhas.
- No Futures Demo o stop também é enviado como `STOP_MARKET` (`closePosition=true`). O trailing cancela a ordem antiga e envia a nova; se a corretora recusar, o stop local antigo continua valendo.
- `TrendTrailStrategy` (`trend_trail`) usa `higher_timeframe` (padrão `15m`) como filtro de direção: EMA 21/55 + ADX no 15m liberam long ou short, e o candle de 5m dá o gatilho (rompimento Donchian ou reversão pós-stop). O warm-up busca os dois timeframes; o motor processa o 15m antes do 5m no mesmo ciclo.
- Após um stop, `notify_stop_out` guarda lado e timestamp; a reversão só é aceita no candle seguinte dentro da janela (`reversal_window_candles`) e com confirmação do 5m.
- `strategies_seeded` em `settings`: as estratégias padrão são criadas uma única vez. Excluir uma estratégia é definitivo; `initialize()` não a recria.
- Estratégia do banco sem classe correspondente não entra no motor, mas uma posição aberta dela continua protegida pelo stop (varredura de todas as posições abertas).
- Na tela Configurações há dois botões: **Reiniciar motor** (relê o banco, não recarrega código) e **Reiniciar aplicação** (derruba o processo Streamlit e sobe outro via `start.py`; é o único que aplica alteração de código).
- O P&L realizado desconta taxa de entrada e de saída. A tela do dashboard tem um cartão por posição aberta com preço, stop e resultado líquido.
- Enquanto o processo da aplicação estiver encerrado, o stop local não é executado. No Futures Demo, a ordem `STOP_MARKET` na Binance cobre esse intervalo.
