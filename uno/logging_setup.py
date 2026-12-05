"""Configura i logger di UNO: log di debug completo più i canali dedicati a conversazioni e tool."""
import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

from . import config
from .core.security import redact_text

class _RedactingFormatter(logging.Formatter):
    """Formatter che oscura chiavi API, token e percorsi sensibili in ogni riga di log."""

    def format(self, record):
        return redact_text(super().format(record), config.SECRETS)


def _handler(path, fmt):
    """Crea un RotatingFileHandler UTF-8 sul file dato, con il formato di riga passato."""
    h = RotatingFileHandler(path, maxBytes=config.LOG_MAX_BYTES,
                             backupCount=config.LOG_BACKUP_COUNT, encoding="utf-8")
    h.setFormatter(_RedactingFormatter(fmt))
    return h


_full_handler = _handler(config.LOG_FILE_FULL, "%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def _channel_logger(name, path, fmt, level):
    """Crea un logger dedicato che scrive sia sul proprio file sia sul log di debug completo."""
    lg = logging.getLogger(name)
    lg.setLevel(level)
    lg.addHandler(_handler(path, fmt))
    lg.addHandler(_full_handler)
    lg.propagate = False
    return lg


logger = logging.getLogger("uno.full")
logger.setLevel(logging.DEBUG)
logger.addHandler(_full_handler)
logger.propagate = False

conv_logger = _channel_logger("uno.conversazioni", config.LOG_FILE_CONVERSAZIONI,
                               "%(asctime)s | %(message)s", logging.INFO)
tools_logger = _channel_logger("uno.tools", config.LOG_FILE_TOOLS,
                                "%(asctime)s | %(message)s", logging.INFO)

metriche_logger = logging.getLogger("uno.metriche")
metriche_logger.setLevel(logging.INFO)
metriche_logger.addHandler(_handler(config.LOG_FILE_METRICHE, "%(message)s"))
metriche_logger.propagate = False


def metrica(tipo: str, **campi) -> None:
    """Registra una riga JSONL su metriche.jsonl senza bloccare o sollevare."""
    try:
        riga = json.dumps({"t": round(time.time(), 3), "tipo": tipo, **campi}, ensure_ascii=False)
        metriche_logger.info(riga)
    except Exception:
        pass

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")
