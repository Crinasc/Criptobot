"""Reinício completo do processo da aplicação.

O botão de reiniciar apenas o motor não recarrega módulos Python já importados.
Para aplicar código novo é preciso derrubar o processo Streamlit e subir outro.

Dois caminhos:

- Iniciado por ``start.py`` (o normal): ``start.py`` marca o processo filho com
  ``CRYPTOBOT_SUPERVISOR=1``. O app apenas encerra com ``RESTART_EXIT_CODE`` e o
  supervisor sobe outra instância. O terminal continua sendo o dono do processo.
- Iniciado de outra forma (ex.: ``streamlit run`` direto): não há supervisor,
  então este módulo agenda um ``start.py`` novo e encerra o atual.
"""

import os
import subprocess
import sys
from pathlib import Path

RESTART_DELAY_SECONDS = 3
RESTART_EXIT_CODE = 3
SUPERVISOR_ENV = "CRYPTOBOT_SUPERVISOR"


def restart_application(delay: int = RESTART_DELAY_SECONDS) -> None:
    """Agenda um novo `start.py` e retorna; quem chama deve encerrar o processo."""
    root = Path(__file__).resolve().parent.parent
    start_script = root / "start.py"
    if not start_script.exists():
        raise RuntimeError(f"start.py não encontrado em {root}")

    python = sys.executable
    if os.name == "nt":
        command = [
            "powershell",
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-Command",
            f"Start-Sleep -Seconds {delay}; & '{python}' '{start_script}'",
        ]
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        command = [
            "bash",
            "-c",
            f"sleep {delay}; exec '{python}' '{start_script}'",
        ]
        flags = 0

    subprocess.Popen(
        command,
        cwd=str(root),
        creationflags=flags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def request_restart(delay: int = RESTART_DELAY_SECONDS) -> None:
    """Reinicia a aplicação e encerra o processo atual (não retorna)."""
    if os.environ.get(SUPERVISOR_ENV) == "1":
        os._exit(RESTART_EXIT_CODE)
        return
    restart_application(delay)
    os._exit(0)
