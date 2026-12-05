# CryptoBot Lab

App local Streamlit + motor de trading. Código e respostas ao usuário em português. Não há linter, typecheck nem pytest configurados: a suíte é `unittest`.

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

- Ambiente ativo é `settings.binance_environment` (`demo` ou `testnet`). Cada um tem chaves próprias. Sync automático só roda em conta validada: `*_connected`, chaves e `*_last_checked_at` preenchidos.
- `settings.execution_product` (`spot` ou `usdm_futures`) escolhe o mercado. No Demo, a mesma chave do Spot vale para o Futures (`effective_futures_api_key` faz o fallback); no Testnet, o Futures usa `futures_api_key/secret` próprios. Troca de produto fica bloqueada com robô ativo ou posição aberta.
- No Futures, o cliente usa `demo=True` (base `https://demo-fapi.binance.com/fapi`) no Demo ou `testnet=True` no Testnet, configura One-way + Isolated + 1× e envia `STOP_MARKET` via `futures_create_algo_order` com `triggerPrice` e `closePosition=true`.
- A sincronização é uma thread de fundo (`start_auto_sync`). A página não consulta a Binance nem mostra spinner. O cache fica em `cryptobot.sqlite3.sync.json`, ao lado do banco. Saldo: TTL 15s, polling 10s. Histórico: 120s. Dashboard/Transações usam `st.fragment(run_every=15)`.
- Saldo exibido vem de `get_account_overview`, não da carteira local de 10.000 USDT. A carteira local só aparece se não houver snapshot.
- Preço em USDT não é só `ATIVOUSDT`: fiat usa par inverso (`USDTBRL`) e, se faltar, BTC/ETH/BNB ou outra stable. Ativo sem cotação vai para `unpriced_assets` e não entra no total.
- P&L do dashboard é FIFO das ordens com `exchange_order_id`, filtrado pelo ambiente do snapshot. Passe `holdings_from_snapshot`: transferências/conversões deixam o lote maior que o saldo real e o aberto fica errado.
- Deduplicação de ordem importada: `demo:orderId` / `testnet:orderId`.
- `preferred_snapshot` usa a conta ativa se ela tiver saldo; senão, a conta validada com maior patrimônio.

## Motor

`app.py` chama `ensure_engine_running` a cada rerun do Streamlit. A instância vive no processo (`engine_manager`), não em cada rerun. `bot_enabled=0` bloqueia novas entradas; posição aberta continua com stop/trailing. `execution_mode=demo` envia ordem MARKET real para a Demo (Spot ou Futures, conforme `execution_product`). Não ligue o motor em teste contra a base real com estratégia ativa.

- Toda entrada exige `stop_price > 0`. No Spot `execute_buy` recusa a operação sem stop e não abre short. No Futures há short real: `execute_sell` abre venda com stop acima e `execute_buy` fecha com `reduce_only`.
- O stop é local: o motor checa o preço a cada 10s e também o `low/high` de cada candle fechado. As estratégias não fecham posição sozinhas.
- No Futures Demo o stop também é enviado como `STOP_MARKET` (`closePosition=true`). O trailing cancela a ordem antiga e envia a nova; se a corretora recusar, o stop local antigo continua valendo.
- `TrendTrailStrategy` (`trend_trail`) usa `higher_timeframe` (padrão `15m`) como filtro de direção: EMA 21/55 + ADX no 15m liberam long ou short, e o candle de 5m dá o gatilho (rompimento Donchian ou reversão pós-stop). O warm-up busca os dois timeframes; o motor processa o 15m antes do 5m no mesmo ciclo.
- Após um stop, `notify_stop_out` guarda lado e timestamp; a reversão só é aceita no candle seguinte dentro da janela (`reversal_window_candles`) e com confirmação do 5m.
- `strategies_seeded` em `settings`: as estratégias padrão são criadas uma única vez. Excluir uma estratégia é definitivo; `initialize()` não a recria.
- Estratégia do banco sem classe correspondente não entra no motor, mas uma posição aberta dela continua protegida pelo stop (varredura de todas as posições abertas).
- Na tela Configurações há dois botões: **Reiniciar motor** (relê o banco, não recarrega código) e **Reiniciar aplicação** (derruba o processo Streamlit e sobe outro via `start.py`; é o único que aplica alteração de código).
- O P&L realizado desconta taxa de entrada e de saída. A tela do dashboard tem um cartão por posição aberta com preço, stop e resultado líquido.
- Enquanto o processo da aplicação estiver encerrado, o stop local não é executado. No Futures Demo, a ordem `STOP_MARKET` na Binance cobre esse intervalo; no Spot isso não existe.
