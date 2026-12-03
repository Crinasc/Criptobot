# CryptoBot Lab

Aplicação local em Python + Streamlit com visual inspirado na Binance para configurar, validar e acompanhar sua conta no **Binance Spot Demo** (`demo.binance.com`, sem dinheiro real).

## Como iniciar

```powershell
Set-Location 'C:\Projetos\Criptobot'
& '.\.venv\Scripts\python.exe' '.\start.py'
```

Acesse: **http://localhost:8501**

Para encerrar, pressione **Ctrl+C** no terminal.

## Como conectar no Binance Demo

1. Crie suas chaves (tipo HMAC) em: https://demo.binance.com/pt-BR/my/settings/api-management
2. Habilite **Leitura** e **Spot & Margin Trading**
3. No menu lateral, abra **Configurações**
4. Cole sua **API Key** e **API Secret** e clique em **Salvar e testar**

## Testes

```powershell
Set-Location 'C:\Projetos\Criptobot'
& '.\.venv\Scripts\python.exe' -m unittest discover -s tests -v
```
