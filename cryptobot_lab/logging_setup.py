"""Logs locais com rotação, sem handlers duplicados nos reruns."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_logging(directory: Path) -> logging.Logger:
    directory.mkdir(parents=True, exist_ok=True)
    target = (directory / "cryptobot.log").resolve()
    logger = logging.getLogger("cryptobot_lab")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if any(getattr(handler, "baseFilename", None) == str(target) for handler in logger.handlers):
        return logger
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(target, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.info("Logs locais inicializados; negociação real indisponível.")
    return logger