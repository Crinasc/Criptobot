"""Mantém o motor de negociação vivo junto com a aplicação Streamlit.

A aplicação Streamlit é reexecutada a cada interação, mas o processo é o mesmo.
Este módulo guarda uma instância única do motor por banco de dados, de forma que
o motor continue rodando em uma thread de background entre as reexecuções.
"""

import threading
from typing import Optional

from cryptobot_lab.background_engine import BackgroundEngine
from cryptobot_lab.database import Database


_lock = threading.Lock()
_engines: dict[str, BackgroundEngine] = {}


def _key(database: Database) -> str:
    return str(database.path.resolve())


def _needs_engine(database: Database) -> bool:
    """Motor necessário se há estratégia ativa ou posição aberta a gerenciar."""
    if any(strategy.enabled for strategy in database.load_strategies()):
        return True
    return any(position.status == "open" for position in database.get_all_positions())


def ensure_engine_running(database: Database) -> Optional[BackgroundEngine]:
    """
    Garante que o motor esteja rodando quando houver estratégia ativa.

    - Se alguma estratégia está habilitada e o motor ainda não existe, ele é
      criado e iniciado (o que já faz o warm-up e opera na hora).
    - Se o motor já existe, recarrega o estado do banco para aplicar
      ativações/desativações imediatamente.
    - Sem estratégia ativa, o motor permanece ocioso (mas pode continuar
      gerenciando uma posição aberta de estratégia desativada).
    """
    key = _key(database)
    enabled = _needs_engine(database)

    with _lock:
        engine = _engines.get(key)

        # Motor morreu/existe mas não está rodando -> descarta.
        if engine is not None and not engine.running:
            _engines.pop(key, None)
            engine = None

        if engine is None:
            if not enabled:
                return None
            engine = BackgroundEngine(database, database.load_settings())
            engine.start()
            _engines[key] = engine
        else:
            engine.reload_strategies()

    return engine


def running_engine(database: Database) -> Optional[BackgroundEngine]:
    """Retorna o motor em execução para este banco, se houver."""
    with _lock:
        engine = _engines.get(_key(database))
    if engine is not None and engine.running:
        return engine
    return None
