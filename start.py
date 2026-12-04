"""Inicia o Streamlit em loopback com o mesmo interpretador do ambiente virtual."""

import os
import subprocess
import sys
import time
from pathlib import Path

from cryptobot_lab.app_restart import RESTART_EXIT_CODE, SUPERVISOR_ENV

MAX_RESTARTS_PER_MINUTE = 5


def _start_streamlit(root: Path, environment: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", str(root / "app.py"),
         "--server.address=127.0.0.1", "--server.port=8501", "--server.headless=true",
         "--browser.gatherUsageStats=false", "--server.fileWatcherType=none"],
        cwd=root,
        env=environment,
    )


def main() -> int:
    root = Path(__file__).resolve().parent
    environment = dict(os.environ, **{SUPERVISOR_ENV: "1"})
    restarts: list[float] = []

    print("CryptoBot Lab: http://localhost:8501 | Encerrar: Ctrl+C", flush=True)
    while True:
        process = _start_streamlit(root, environment)
        try:
            code = process.wait()
        except KeyboardInterrupt:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
            return 0

        if code != RESTART_EXIT_CODE:
            return code

        now = time.monotonic()
        restarts = [moment for moment in restarts if now - moment < 60]
        restarts.append(now)
        if len(restarts) > MAX_RESTARTS_PER_MINUTE:
            print("Reinícios demais em sequência; encerrando.", flush=True)
            return 1

        print("Reiniciando aplicação...", flush=True)
        time.sleep(1)
        print("CryptoBot Lab: http://localhost:8501 | Encerrar: Ctrl+C", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
