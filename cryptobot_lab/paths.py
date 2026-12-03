"""Caminhos de dados independentes do diretório de execução."""

import os
from pathlib import Path


def data_directory() -> Path:
    override = os.environ.get("CRYPTOBOT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share")))
    return base / "CryptoBotLab"