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
- A sincronização é uma thread de fundo (`start_auto_sync`). A página não consulta a Binance nem mostra spinner. O cache fica em `cryptobot.sqlite3.sync.json`, ao lado do banco. Saldo: TTL 15s, polling 10s. Histórico: 120s. Dashboard/Transações usam `st.fragment(run_every=15)`.
- Saldo exibido vem de `get_account_overview`, não da carteira local de 10.000 USDT. A carteira local só aparece se não houver snapshot.
- Preço em USDT não é só `ATIVOUSDT`: fiat usa par inverso (`USDTBRL`) e, se faltar, BTC/ETH/BNB ou outra stable. Ativo sem cotação vai para `unpriced_assets` e não entra no total.
- P&L do dashboard é FIFO das ordens com `exchange_order_id`, filtrado pelo ambiente do snapshot. Passe `holdings_from_snapshot`: transferências/conversões deixam o lote maior que o saldo real e o aberto fica errado.
- Deduplicação de ordem importada: `demo:orderId` / `testnet:orderId`.
- `preferred_snapshot` usa a conta ativa se ela tiver saldo; senão, a conta validada com maior patrimônio.

## Motor

`app.py` chama `ensure_engine_running` a cada rerun do Streamlit. A instância vive no processo (`engine_manager`), não em cada rerun. `bot_enabled=0` bloqueia novas entradas; posição aberta continua com stop/trailing. `execution_mode=demo` envia ordem MARKET real para a Demo. Não ligue o motor em teste contra a base real com estratégia ativa.

- Toda entrada exige `stop_price > 0`. `execute_buy` recusa a operação sem stop e não existe abertura de short.
- O stop é local: o motor checa o preço a cada 10s e também o `low/high` de cada candle fechado. As estratégias não fecham posição sozinhas.
- `strategies_seeded` em `settings`: as estratégias padrão são criadas uma única vez. Excluir uma estratégia é definitivo; `initialize()` não a recria.
- Estratégia do banco sem classe correspondente não entra no motor, mas uma posição aberta dela continua protegida pelo stop (varredura de todas as posições abertas).
- Na tela Configurações há dois botões: **Reiniciar motor** (relê o banco, não recarrega código) e **Reiniciar aplicação** (derruba o processo Streamlit e sobe outro via `start.py`; é o único que aplica alteração de código).
- O P&L realizado desconta taxa de entrada e de saída. A tela do dashboard tem um cartão por posição aberta com preço, stop e resultado líquido.
- Enquanto o processo da aplicação estiver encerrado, o stop local não é executado. Proteção garantida com a aplicação fechada exigiria ordem de stop na própria Binance (não implementado).
