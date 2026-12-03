# CryptoBot Lab

Aplicação local em Python + Streamlit com visual inspirado na Binance para configurar, validar e acompanhar sua conta no **Binance Spot Demo** (`demo.binance.com`, sem dinheiro real).

## Como iniciar

Abra um terminal **na pasta do projeto** (onde este `README.md` está) e rode:

```powershell
& '.\.venv\Scripts\python.exe' '.\start.py'
```

> Se o `.venv` ainda não existir (ex.: ao clonar em outra máquina), crie-o uma vez:
> ```powershell
> python -m venv .venv
> & '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
> ```

Acesse: **http://localhost:8501**

Para encerrar, pressione **Ctrl+C** no terminal.

## Como conectar no Binance Demo

1. Crie suas chaves (tipo HMAC) em: https://demo.binance.com/pt-BR/my/settings/api-management
2. Habilite **Leitura** e **Spot & Margin Trading**
3. No menu lateral, abra **Configurações**
4. Cole sua **API Key** e **API Secret** e clique em **Salvar e testar**

## Como o motor funciona

O motor de negociação roda junto com a aplicação e fica sincronizado com a tela de **Estratégias**:

- **Ativar** uma estratégia: o motor começa a operar imediatamente (busca o histórico, aquece os indicadores e avalia o último candle fechado).
- **Desativar** uma estratégia: o motor para de abrir novas entradas naquele instante. Se existir uma posição aberta, ela continua protegida por stop/trailing até fechar.
- **Modo de execução** (em *Configurações*):
  - **Simulado**: opera só na carteira local do app, sem enviar ordens.
  - **Binance Demo**: envia ordens `MARKET` reais para a conta Demo. Os preenchimentos viram posições/trades no app e o saldo usado no dimensionamento é o saldo livre da conta Demo. As operações aparecem em `demo.binance.com` em **Ordens → Histórico de Ordens**.
- Cada entrada é limitada a **20% do patrimônio** (`max_position_pct`), além do risco por operação (`risk_per_trade_pct`).

O motor inicia no primeiro acesso a `http://localhost:8501` e continua rodando enquanto o processo do `start.py` estiver ativo.

Também existe um modo standalone (para rodar sem a interface). **Não rode os dois ao mesmo tempo** para a mesma base, pois ambos operariam a mesma estratégia:

```powershell
& '.\.venv\Scripts\python.exe' -m cryptobot_lab.background_engine
```

## Testes

Na pasta do projeto:

```powershell
& '.\.venv\Scripts\python.exe' -m unittest discover -s tests -v
```
