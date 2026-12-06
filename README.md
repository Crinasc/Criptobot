# CryptoBot Lab

Aplicação local em Python + Streamlit com visual inspirado na Binance para configurar, validar e acompanhar a conta **USD-M Futures Demo** (ambiente de teste, sem dinheiro real). O robô opera comprado e vendido, só em Futures.

## Estrutura do projeto

```text
.
├── app.py                    # entrada da interface Streamlit
├── start.py                  # supervisor e inicialização da aplicação
├── cryptobot_lab/            # motor, dados, integração Binance e interface
│   └── pages/                # páginas do Streamlit
├── tests/                    # suíte unittest
├── .streamlit/config.toml    # configuração local do Streamlit
├── requirements.txt          # faixas de versões permitidas
└── requirements-lock.txt     # versões fixadas para reproduzir o ambiente
```

Os arquivos de entrada ficam na raiz de propósito: os comandos abaixo e o supervisor usam esses caminhos.

## Preparar em outra máquina

Instale Git e **Python 3.12**. No PowerShell, clone a branch principal e crie o ambiente:

```powershell
git clone --branch main https://github.com/Crinasc/Criptobot.git
Set-Location Criptobot
py -3.12 -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install -r requirements-lock.txt
```

Se o comando `py -3.12` não estiver disponível, use `python -m venv .venv`.

Para atualizar um clone já existente:

```powershell
git switch main
git pull --ff-only origin main
```

Se as dependências mudarem, instale novamente a lista fixada com o comando acima.

## Como iniciar

Na pasta do projeto, rode:

```powershell
& '.\.venv\Scripts\python.exe' '.\start.py'
```

Acesse: **http://localhost:8501**

Para encerrar, pressione **Ctrl+C** no terminal.

## Dados locais e troca de máquina

O SQLite, o histórico local e as chaves da API ficam fora do repositório, em `%LOCALAPPDATA%\CryptoBotLab\cryptobot.sqlite3`. Ao instalar em outro computador, o app começa com um banco local novo; conecte a conta e informe as chaves novamente em **Configurações**. Não envie esse banco ao GitHub: ele contém credenciais. Se quiser migrar histórico/configurações, transfira o arquivo por um meio privado e seguro.

## Como conectar no Binance Futures Demo

Em **Configurações**, escolha o **Ambiente** (Demo ou Testnet). No **Demo**, a chave do Demo atende o Futures; no **Testnet**, o Futures usa chaves próprias.

### USD-M Futures Demo

1. Acesse https://demo.binance.com/en/futures e abra **API Management** no menu da conta
2. Use a **chave do Demo** (não é preciso criar outra) e edite as permissões
3. Habilite **Reading** e **Enable Futures**
4. Em **Configurações**, cole a chave do Demo e clique em **Salvar e testar Futures**

O motor usa **One-way**, margem **Isolated** e alavancagem **1×** na conta Futures. No modo Futures Demo, toda entrada envia uma ordem `MARKET` e um `STOP_MARKET` de proteção para a corretora; o trailing substitui essa ordem quando o stop sobe (long) ou desce (short).

### Futures Testnet (opcional)

O Futures Testnet é um ambiente separado do Demo. Crie a chave em https://testnet.binancefuture.com com **Reading** e **Futures** e informe em **Configurações** com o ambiente Testnet.

## Como o motor funciona

O motor de negociação roda junto com a aplicação e fica sincronizado com a tela de **Estratégias**:

- **Ativar** uma estratégia: o motor começa a operar imediatamente (busca o histórico, aquece os indicadores e avalia o último candle fechado).
- **Desativar** uma estratégia: o motor para de abrir novas entradas naquele instante. Se existir uma posição aberta, ela continua protegida por stop/trailing até fechar (se a estratégia tiver sido excluída do código, o stop fixo continua valendo, mas sem trailing).
- **Excluir** uma estratégia é definitivo: ela não é recriada no próximo start. Posições abertas dela continuam com o stop gravado.
- **Ambiente** (em *Configurações*): **Demo** ou **Testnet** do USD-M Futures. A troca fica bloqueada com o robô ativo ou posição aberta.
- **Modo de execução** (em *Configurações*):
  - **Simulado**: opera só na carteira local do app, sem enviar ordens. O simulado reproduz o Futures 1x: aceita long e short, com margem igual ao valor cheio da posição. Os custos (taxa e spread) são estimados com os dados atuais do livro Futures; sem conexão, o resultado pode não incluir esses custos. O simulado **não modela funding rate** — no MVP, com trades curtos, o efeito é pequeno, mas o resultado simulado não inclui esse custo.
  - **Demo/Testnet**: envia ordens `MARKET` para o ambiente selecionado. Os preenchimentos viram posições/trades no app e o saldo usado no dimensionamento vem da conta ativa. São saldos de teste, não dinheiro real.
- **Bot mestre** (em *Configurações*): mesmo com estratégias ativas, o motor não abre novas entradas enquanto o robô estiver desligado. Posições já abertas continuam protegidas por stop/trailing.
- **Moedas operadas**: o robô opera **5 moedas** com a mesma estratégia (`trend_trail`): BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT e BNBUSDT. A lista fica guardada no banco e é mudada em **Configurações** ("Moedas operadas"), sem mexer em código. **Uma posição aberta por moeda, sem limite de quantas juntas** — cada moeda tem seu próprio stop, trailing e pausa pós-stop. Atenção: com risco de 2% por operação, **até 5 posições abertas podem perder cerca de 10% juntas** num único movimento (as moedas caem juntas), porque a regra de perda do dia só trava NOVAS entradas — não impede as posições já abertas de bater no stop ao mesmo tempo. A exposição total também pode passar de 20%, porque o teto de 20% vale por entrada, não no total.
- **Tamanho da entrada pelo risco**: cada entrada é dimensionada pela conta `risco ÷ distância até o stop`, já com a taxa taker (0,04% por lado) incluída — o tamanho cabe no risco mesmo depois das taxas. O **risco é 2% do patrimônio por operação** e o **teto é 20% do patrimônio por entrada**: se a conta der mais que o teto, a entrada é de 20%. Os dois valores ficam guardados nos parâmetros da estratégia (`risk_per_trade_pct` e `max_position_pct`) e podem ser mudados na tela de **Estratégias**, em "Tamanho da entrada", sem mexer em código. Atenção: com risco de 2% por operação, **um único stop já é uma perda de ~2%** — num dia sem lucro acumulado, isso já bate o limite de perda do dia (o maior entre 2% do total e 50% do lucro do dia) e o robô não abre novas entradas nesse dia. É consequência direta da escolha de 2%, não é bug; a regra diária não foi mudada.
- **Limite de perda do dia**: o limite é o maior entre **2% do patrimônio total** e **50% do lucro já feito no dia** (dia em UTC). Quando a perda realizada do dia atinge o limite, o motor não abre novas entradas até o fim do dia; as posições abertas continuam protegidas pelo stop.
- Toda entrada exige **stop loss**. O motor verifica o stop a cada 10 segundos e também no `low/high` de cada candle fechado. No Futures Demo, o stop também existe como ordem `STOP_MARKET` na corretora.
- **Só existe uma estratégia, a `trend_trail`**: as estratégias antigas foram removidas. Se o banco ainda tiver uma antiga ativa, a `trend_trail` assume no lugar dela na próxima abertura do app; a linha antiga continua na tela de Estratégias e pode ser excluída.
- A estratégia **Tendência 5m/15m** (`trend_trail`) usa o candle de **15 min como filtro de direção** e o de **5 min como gatilho**: com o 15 min em alta, só abre compra; em baixa, só abre venda. O trailing roda no 5 min. Depois de um stop, uma reversão só é aceita se o candle de 5 min confirmar a direção oposta dentro da janela configurada. Com posição aberta, se o 15 min e o 5 min virarem para o lado contrário e o candle de 5 min confirmar, o robô **fecha a posição (com lucro ou prejuízo) e inverte** para o outro lado — o fechamento nunca é travado pelo limite de perda do dia, só a nova entrada da inversão pode ser.
- Em **Configurações** existem dois reinícios: **Reiniciar motor** (relê o banco, sem recarregar código) e **Reiniciar aplicação** (derruba e sobe o processo; é o que aplica alteração de código).

O motor inicia no primeiro acesso a `http://localhost:8501` e continua rodando enquanto o processo do `start.py` estiver ativo. Enquanto a aplicação estiver fechada, o stop local não é executado.

## Histórico de transações

A página **Transações** mostra:

- as operações executadas pelo próprio motor (modo simulado ou Demo/Testnet);
- as ordens **já executadas na sua conta Binance**, incluindo as feitas manualmente ou fora do app.

## Sincronização automática (histórico e saldo)

Tudo vem da conta, sem passos manuais:

- A atualização roda **em segundo plano**, sem aviso e sem travar a tela. Atualizar o navegador ou trocar de página só lê o último saldo já salvo.
- O **saldo** é atualizado a cada 15 segundos e o **histórico** a cada 2 minutos.
- A importação de histórico é uma amostra operacional: consulta até 10 pares candidatos e até 1.000 fills recentes por par; não é um extrato integral de toda a conta.
- A Visão geral e as Transações se atualizam sozinhas a cada 15 segundos.
- O botão **Sincronizar** apenas pede uma atualização em segundo plano; não bloqueia a página.
- A chave de deduplicação é o `orderId` da Binance (prefixado com `futures:demo:`/`futures:testnet:`), então cada ordem é gravada uma única vez.

O dashboard usa o saldo real da conta Futures (não mais a carteira simulada de 10.000 USDT) e calcula o resultado a partir das operações do motor. Se a conta ativa estiver vazia, ele mostra a conta conectada com patrimônio, para nunca abrir sem informação.

> **Atualização de uma versão com Spot:** bancos antigos com o produto `spot` salvo são migrados sozinhos para Futures na primeira abertura. Antes de atualizar, **feche as posições Spot e desligue o robô**: posição Spot aberta não vira posição Futures sozinha. O histórico antigo (ordens `demo:...`) continua no banco como fato passado.

Para importar, a conta precisa de chaves com permissão de **Leitura**. As ordens importadas aparecem com a estratégia **Binance (importadas)** na página **Histórico**.

Também existe um modo standalone (para rodar sem a interface). **Não rode os dois ao mesmo tempo** para a mesma base, pois ambos operariam a mesma estratégia:

```powershell
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.background_engine
```

## Backtest honesto

Roda a `trend_trail` de verdade sobre candles reais da Binance Futures
e mostra o resultado com custos explícitos. É só régua de calibração —
não muda parâmetro nenhum nem envia ordem.

```powershell
# Ciclo semanal: 7 dias (28/11 a 05/12/2026)
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.backtest.runner --days 7

# Régua: 30 dias (05/11 a 05/12/2026) — é o padrão quando não passa --days
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.backtest.runner --days 30
```

Detalhes em [`cryptobot_lab/backtest/README.md`](cryptobot_lab/backtest/README.md).

## Testes

Na pasta do projeto:

```powershell
$env:CRYPTOBOT_DATA_DIR = Join-Path $env:TEMP ('cryptobot_tests_' + [guid]::NewGuid().ToString('N'))
& '.\.venv\Scripts\python.exe' -m unittest discover -s tests -v
Remove-Item Env:CRYPTOBOT_DATA_DIR
```

O diretório temporário evita que os testes alterem o banco real da máquina.
