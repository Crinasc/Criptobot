"""Sincronização automática da conta Binance, fora do caminho da interface.

O histórico e o saldo são buscados em uma thread de fundo e gravados em disco.
Trocar de página ou atualizar o navegador só lê esse cache: nunca espera a
Binance nem mostra aviso de sincronização.
"""

import json
import logging
import threading
import time
from dataclasses import replace
from typing import Any

from cryptobot_lab.binance_client import BinanceClient
from cryptobot_lab.database import Database, Settings
from cryptobot_lab.futures_client import BinanceFuturesClient
from cryptobot_lab.history_sync import sync_binance_history

# Intervalos de atualização automática. Saldo curto para a tela acompanhar a conta.
HISTORY_TTL_SECONDS = 120
ACCOUNT_TTL_SECONDS = 15

HISTORY_STAMP_KEY = "binance_history_synced_at"
ACCOUNTS_STAMP_KEY = "binance_accounts_synced_at"
SNAPSHOTS_KEY = "binance_account_snapshots"
FUTURES_SNAPSHOTS_KEY = "binance_futures_snapshots"
FUTURES_ACCOUNTS_STAMP_KEY = "binance_futures_accounts_synced_at"
MESSAGE_KEY = "binance_sync_message"
_POLL_SECONDS = 10

_guard = threading.Lock()
_cache_lock = threading.Lock()
_wake = threading.Event()
_workers: dict[str, threading.Thread] = {}
_force: set[str] = set()
_stop: set[str] = set()
_logger = logging.getLogger("cryptobot_lab")


def validated_accounts(settings: Settings) -> list[str]:
    """Ambientes (demo/testnet) efetivamente validados por um teste de conexão."""
    accounts = []
    if (
        settings.binance_connected
        and settings.binance_api_key
        and settings.binance_api_secret
        and settings.binance_last_checked_at
    ):
        accounts.append("demo")
    if (
        settings.binance_testnet_connected
        and settings.binance_testnet_api_key
        and settings.binance_testnet_api_secret
        and settings.binance_testnet_last_checked_at
    ):
        accounts.append("testnet")
    return accounts


def _due(state: Any, key: str, ttl: int) -> bool:
    last = float(state.get(key, 0.0) or 0.0)
    return (time.time() - last) > ttl


def auto_sync_pending(settings: Settings, state: Any) -> bool:
    """True quando há conta validada e algum dado precisa ser atualizado."""
    if not validated_accounts(settings):
        return False
    return _due(state, HISTORY_STAMP_KEY, HISTORY_TTL_SECONDS) or _due(
        state, ACCOUNTS_STAMP_KEY, ACCOUNT_TTL_SECONDS
    )


def run_history_sync(
    database: Database,
    state: Any,
    environments: list[str] | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """Sincroniza o histórico respeitando o TTL (ou forçando com ``force``)."""
    if not force and not _due(state, HISTORY_STAMP_KEY, HISTORY_TTL_SECONDS):
        return None
    result = sync_binance_history(database, environments=environments)
    state[HISTORY_STAMP_KEY] = time.time()
    if result.get("imported"):
        state[MESSAGE_KEY] = ("success", result.get("message", ""))
    elif not result.get("success"):
        state[MESSAGE_KEY] = ("warning", result.get("message", ""))
    return result


def refresh_account_snapshots(
    settings: Settings,
    state: Any,
    environments: list[str] | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    """Atualiza o saldo real de cada conta validada, com cache na sessão."""
    if not force and not _due(state, ACCOUNTS_STAMP_KEY, ACCOUNT_TTL_SECONDS):
        return state.get(SNAPSHOTS_KEY, {})

    envs = environments if environments is not None else validated_accounts(settings)
    snapshots = dict(state.get(SNAPSHOTS_KEY, {}))
    errors: list[str] = []
    for environment in envs:
        client = BinanceClient(
            replace(settings, binance_environment=environment), timeout=8
        )
        result = client.get_account_overview()
        if result.get("success"):
            data = dict(result["data"])
            data["environment"] = environment
            data["fetched_at"] = time.time()
            snapshots[environment] = data
        else:
            errors.append(result.get("message", environment))

    state[ACCOUNTS_STAMP_KEY] = time.time()
    if snapshots:
        state[SNAPSHOTS_KEY] = snapshots
    if errors and not snapshots:
        state[MESSAGE_KEY] = ("warning", "Não foi possível consultar o saldo: " + "; ".join(errors))
    return snapshots


def _count_open_futures_positions(client: Any) -> int | None:
    """Número de posições Futures abertas, numa única chamada sem símbolo.

    Melhor esforço: devolve ``None`` quando o cliente não expõe o cliente
    bruto da API ou a consulta falha — nesse caso o snapshot fica sem a
    chave ``open_positions`` em vez de quebrar a sincronização.
    """
    raw = getattr(client, "client", None)
    if raw is None or not hasattr(raw, "futures_position_information"):
        return None
    try:
        positions = raw.futures_position_information()
    except Exception:
        return None
    if not isinstance(positions, list):
        return None
    count = 0
    for item in positions:
        try:
            if float(item.get("positionAmt", 0) or 0) != 0:
                count += 1
        except (TypeError, ValueError):
            continue
    return count


def refresh_futures_snapshots(
    settings: Settings,
    state: Any,
    environments: list[str] | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    """Atualiza o saldo livre USDT e as posições abertas do Futures.

    Guarda em ``state[FUTURES_SNAPSHOTS_KEY]``, com carimbo próprio
    (mesmo TTL de 15 s do Spot), sem tocar nos snapshots Spot nem mudar o
    formato deles. Só roda quando o Futures foi validado
    (``settings.futures_connected``): sem isso a chave pode nem ter
    permissão de Futures. Falhas por conta são registradas e não levantam
    exceção — o sync Spot nunca depende daqui.
    """
    if not settings.futures_connected:
        return state.get(FUTURES_SNAPSHOTS_KEY, {})
    if not force and not _due(state, FUTURES_ACCOUNTS_STAMP_KEY, ACCOUNT_TTL_SECONDS):
        return state.get(FUTURES_SNAPSHOTS_KEY, {})

    envs = environments if environments is not None else validated_accounts(settings)
    snapshots = dict(state.get(FUTURES_SNAPSHOTS_KEY, {}))
    errors: list[str] = []
    for environment in envs:
        try:
            client = BinanceFuturesClient(
                replace(settings, binance_environment=environment), timeout=8
            )
        except Exception as exc:
            errors.append(f"futures:{environment}: {exc}")
            continue
        if not client.is_configured():
            continue
        result = client.get_free_balance("USDT")
        if not result.get("success"):
            errors.append(f"futures:{environment}: {result.get('message', 'sem acesso à conta')}")
            continue
        data = dict(result["data"])
        data["environment"] = environment
        data["fetched_at"] = time.time()
        open_positions = _count_open_futures_positions(client)
        if open_positions is not None:
            data["open_positions"] = open_positions
        snapshots[environment] = data

    state[FUTURES_ACCOUNTS_STAMP_KEY] = time.time()
    if snapshots:
        state[FUTURES_SNAPSHOTS_KEY] = snapshots
    if errors and not snapshots:
        state[MESSAGE_KEY] = ("warning", "Não foi possível consultar o saldo Futures: " + "; ".join(errors))
    return snapshots


def ensure_auto_sync(
    database: Database,
    settings: Settings,
    state: Any,
) -> dict[str, Any]:
    """Executa as sincronizações automáticas devidas e devolve um resumo."""
    accounts = validated_accounts(settings)
    if not accounts:
        return {
            "accounts": [],
            "history": None,
            "snapshots": {},
            "futures_snapshots": {},
        }

    history = run_history_sync(database, state, environments=accounts)
    snapshots = refresh_account_snapshots(settings, state, environments=accounts)
    try:
        futures_snapshots = refresh_futures_snapshots(
            settings, state, environments=accounts
        )
    except Exception:
        # Falha no Futures não pode quebrar o sync Spot já feito acima.
        futures_snapshots = state.get(FUTURES_SNAPSHOTS_KEY, {})
    return {
        "accounts": accounts,
        "history": history,
        "snapshots": snapshots,
        "futures_snapshots": futures_snapshots,
    }


def _cache_path(database: Database):
    return database.path.with_name(database.path.name + ".sync.json")


def load_sync_cache(database: Database) -> dict[str, Any]:
    """Cache persistido. Sobrevive a troca de página e a refresh do navegador."""
    path = _cache_path(database)
    with _cache_lock:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return payload if isinstance(payload, dict) else {}


def cache_age_seconds(database: Database, key: str = ACCOUNTS_STAMP_KEY) -> float | None:
    stamp = float(load_sync_cache(database).get(key, 0.0) or 0.0)
    if stamp <= 0:
        return None
    return max(0.0, time.time() - stamp)


def save_sync_cache(database: Database, state: Any) -> None:
    payload = {
        HISTORY_STAMP_KEY: float(state.get(HISTORY_STAMP_KEY, 0.0) or 0.0),
        ACCOUNTS_STAMP_KEY: float(state.get(ACCOUNTS_STAMP_KEY, 0.0) or 0.0),
        SNAPSHOTS_KEY: state.get(SNAPSHOTS_KEY, {}) or {},
        FUTURES_ACCOUNTS_STAMP_KEY: float(
            state.get(FUTURES_ACCOUNTS_STAMP_KEY, 0.0) or 0.0
        ),
        FUTURES_SNAPSHOTS_KEY: state.get(FUTURES_SNAPSHOTS_KEY, {}) or {},
    }
    path = _cache_path(database)
    temporary = path.with_suffix(".tmp")
    with _cache_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        temporary.replace(path)


def _database_key(database: Database) -> str:
    return str(database.path.resolve())


def request_sync(database: Database) -> None:
    """Pede uma atualização em segundo plano, sem bloquear quem chamou."""
    with _guard:
        _force.add(_database_key(database))
    _wake.set()


def _sync_once(database: Database, force: bool = False) -> None:
    settings = database.load_settings()
    state = load_sync_cache(database)
    if force:
        state[HISTORY_STAMP_KEY] = 0.0
        state[ACCOUNTS_STAMP_KEY] = 0.0
        state[FUTURES_ACCOUNTS_STAMP_KEY] = 0.0
    if not validated_accounts(settings):
        return
    if not force and not auto_sync_pending(settings, state):
        return
    ensure_auto_sync(database, settings, state)
    save_sync_cache(database, state)


def _sync_loop(database_path) -> None:
    database = Database(database_path)
    key = str(database_path.resolve())
    try:
        # Sincroniza logo na entrada; depois repete por TTL ou quando acordado.
        while database_path.exists():
            with _guard:
                if key in _stop:
                    _stop.discard(key)
                    break
                force = key in _force
                _force.discard(key)
            try:
                _sync_once(database, force=force)
            except Exception:
                _logger.exception("Falha na sincronização automática da Binance")
            _wake.wait(timeout=_POLL_SECONDS)
            _wake.clear()
    finally:
        with _guard:
            if _workers.get(key) is threading.current_thread():
                _workers.pop(key, None)


def start_auto_sync(database: Database) -> None:
    """Garante a thread de sincronização. Retorna na hora, sem consultar a API."""
    key = _database_key(database)
    with _guard:
        worker = _workers.get(key)
        if worker is not None and worker.is_alive():
            return
        worker = threading.Thread(
            target=_sync_loop,
            args=(database.path,),
            name="binance-auto-sync",
            daemon=True,
        )
        _workers[key] = worker
        worker.start()
    _wake.set()


def stop_auto_sync(database: Database, timeout: float = 2) -> None:
    """Encerra a thread de um banco. Usado nos testes para liberar o arquivo."""
    key = _database_key(database)
    with _guard:
        worker = _workers.get(key)
        _stop.add(key)
        _force.discard(key)
    _wake.set()
    if worker is not None and worker.is_alive():
        worker.join(timeout)


def preferred_snapshot(
    settings: Settings,
    state: Any = None,
    database: Database | None = None,
) -> dict[str, Any] | None:
    """Saldo da conta ativa; se ela estiver vazia, usa a conta com patrimônio."""
    snapshots = state.get(SNAPSHOTS_KEY, {}) if state is not None else {}
    if not snapshots and database is not None:
        snapshots = load_sync_cache(database).get(SNAPSHOTS_KEY, {}) or {}
    if not snapshots:
        return None
    active = snapshots.get(settings.binance_environment)
    if active and float(active.get("total_usdt", 0.0) or 0.0) > 0:
        return active
    richest = max(snapshots.values(), key=lambda item: item.get("total_usdt", 0.0))
    if float(richest.get("total_usdt", 0.0) or 0.0) > 0:
        return richest
    return active or richest
