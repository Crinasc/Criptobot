"""Inicia o Streamlit em loopback com o mesmo interpretador do ambiente virtual."""

import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent
    print("CryptoBot Lab: http://localhost:8501 | Encerrar: Ctrl+C", flush=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", str(root / "app.py"),
         "--server.address=127.0.0.1", "--server.port=8501", "--server.headless=true",
         "--browser.gatherUsageStats=false", "--server.fileWatcherType=none"],
        cwd=root,
    )
    try:
        return process.wait()
    except KeyboardInterrupt:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())