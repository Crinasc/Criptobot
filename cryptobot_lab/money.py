"""Dinheiro em Decimal (Lote 9 — Decisão 4, achado M9).

Por que Decimal e não float: float é número binário e não representa
centavos com exatidão — ``0.1 + 0.2`` dá ``0.30000000000000004`` em
float. Em dinheiro isso vira centavos fantasmas que se acumulam a cada
conta. Decimal guarda o número como ele é escrito (``0.1 + 0.2 = 0.3``),
então o P&L, as taxas e o patrimônio batem até o centavo.

Regras da migração (documentadas também no PR):

(a) ONDE O DECIMAL NASCE — na fronteira: o valor que chega da Binance
    (texto da API, ex.: ``"50123.45"``) ou do banco vira Decimal na
    entrada, com ``to_money`` — nunca passa por float no meio. Texto
    vira Decimal direto do texto (exato); float antigo vira Decimal
    pelo seu texto (``Decimal(str(valor))``), sem inventar precisão.
(b) COMO É GUARDADO — como TEXTO no SQLite (``str(Decimal)``), nunca
    REAL. Banco novo já nasce com as colunas de dinheiro em TEXT.
    Banco antigo (colunas REAL) continua carregando: na leitura, número
    ou texto viram Decimal do mesmo jeito (migração de leitura, sem
    reescrever o banco). Escrever texto numa coluna REAL antiga faz o
    SQLite guardar como REAL — a leitura recupera o valor com erro
    menor que um centavo, e o banco antigo segue funcionando.
(c) COMO VIRA TEXTO NA TELA — só na exibição, com 2 casas
    (``fmt_money`` / ``fmt_signed_money``), no padrão brasileiro
    (``1.234,56``). A tela mostra exatamente o que mostrava antes.
(d) ARREDONDAMENTO — só em dois lugares: na exibição (2 casas) e nos
    valores que a Binance exige (tick/step, que já eram arredondados
    com Decimal). No meio da conta NÃO se arredonda: o Decimal carrega
    a precisão cheia até o fim.

O que NÃO é dinheiro e continua float:

- QUANTIDADES (BTC): já eram Decimal só no arredondamento do tamanho
  da ordem; no banco e nas contas continuam float, como antes. Só
  viram Decimal na hora de multiplicar por um preço, para a conta do
  dinheiro não passar por float.
- PREÇOS DE CANDLE E INDICADORES (EMA/ATR/ADX, abertura/fechamento de
  candle): são medidas para DECIDIR, não dinheiro guardado — continuam
  float na estratégia e nos indicadores. O preço vira Decimal quando
  entra na contabilidade (entrada, saída, stop, preço atual da
  posição).
- PERCENTUAIS E TAXAS (2% da regra diária, 0,04% de taxa taker):
  são proporções, não dinheiro — continuam float nas configurações e
  viram Decimal só na multiplicação pelo dinheiro.
- PREÇOS DE MERCADO ao vivo (ticker, mark price): chegam como float
  do cliente e viram Decimal na fronteira de quem usa (motor,
  reconciliação), via ``to_money``.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal("0")
CENT = Decimal("0.01")
FOUR_DP = Decimal("0.0001")
EIGHT_DP = Decimal("0.00000001")

# Tolerâncias para comparar dinheiro (nunca para arredondar conta):
# 1e-9 USDT — muito abaixo de um centavo, só para absorver poeira de
# conversões de valores antigos que passaram por float.
MONEY_EPSILON = Decimal("0.000000001")


def to_money(value) -> Decimal:
    """Converte um valor de dinheiro em Decimal, sem passar por float.

    Aceita Decimal (devolve como está), int, float (via ``str`` — o
    texto que o float mostra, sem inventar precisão), str (direto, é
    o caso exato: o texto que veio da Binance) e None/vazio (zero).
    """
    if isinstance(value, Decimal):
        return value
    if value is None:
        return ZERO
    if isinstance(value, bool):
        return Decimal(int(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ZERO
        return Decimal(text)
    return Decimal(str(value))


def money_str(value) -> str:
    """Decimal como texto para guardar no banco (nunca REAL)."""
    return str(to_money(value))


def quantize_money(value, places: Decimal = CENT) -> Decimal:
    """Arredonda dinheiro para exibição ou fechamento de conta.

    Meio centavo arredonda para cima (ROUND_HALF_UP), como no
    arredondamento comercial. Só usar na saída (tela, total do dia);
    nunca no meio da conta.
    """
    return to_money(value).quantize(places, rounding=ROUND_HALF_UP)


def fmt_money(value, decimals: int = 2) -> str:
    """Dinheiro formatado no padrão brasileiro (``1.234,56``)."""
    places = Decimal(1).scaleb(-decimals)
    text = f"{quantize_money(value, places):,.{decimals}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_signed_money(value, decimals: int = 2) -> str:
    """Dinheiro com sinal (``+1.234,56`` / ``−12,34``)."""
    amount = to_money(value)
    signal = "+" if amount >= 0 else "−"
    return f"{signal}{fmt_money(abs(amount), decimals)}"
