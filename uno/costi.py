"""Contatore giornaliero atomico di consumi e tetti API/task per UNO 3.0 (G1)."""
from datetime import date, timedelta
import json
import os
import threading

from . import config
from .logging_setup import logger

_lock = threading.Lock()
_MAX_GIORNI_STORICO = 60


def _oggi_str(giorno: str | None = None) -> str:
    return giorno or date.today().isoformat()


def _carica_locked(path: str) -> dict:
    if not os.path.exists(path):
        return {"giorni": {}, "avvisati": {}}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {"giorni": {}, "avvisati": {}}
        giorni = raw.get("giorni")
        avvisati = raw.get("avvisati")
        return {
            "giorni": dict(giorni) if isinstance(giorni, dict) else {},
            "avvisati": dict(avvisati) if isinstance(avvisati, dict) else {},
        }
    except (OSError, ValueError):
        return {"giorni": {}, "avvisati": {}}


def _salva_locked(path: str, dati: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cutoff = (date.today() - timedelta(days=_MAX_GIORNI_STORICO)).isoformat()
    dati["giorni"] = {k: v for k, v in dati["giorni"].items() if k >= cutoff}
    dati["avvisati"] = {k: v for k, v in dati["avvisati"].items() if k >= cutoff}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sotto_tetto(voce: str, *, giorno: str | None = None) -> bool:
    """True se oggi la voce e' sotto il tetto configurato in TETTI_GIORNO."""
    tetto = (config.TETTI_GIORNO or {}).get(voce)
    if not tetto or tetto <= 0:
        return True
    oggi = _oggi_str(giorno)
    with _lock:
        dati = _carica_locked(config.CONSUMI_FILE)
        cur = float((dati["giorni"].get(oggi) or {}).get(voce, 0) or 0)
        return cur < tetto


def conta(voce: str, quantita: float = 1, *, giorno: str | None = None, on_warn=None) -> bool:
    """Somma al contatore di oggi; False se il tetto giornaliero e' superato."""
    if quantita <= 0:
        return sotto_tetto(voce, giorno=giorno)
    oggi = _oggi_str(giorno)
    tetto = (config.TETTI_GIORNO or {}).get(voce)
    avviso_pct: int | None = None
    esito = True

    with _lock:
        dati = _carica_locked(config.CONSUMI_FILE)
        giorno_map = dict(dati["giorni"].get(oggi) or {})
        cur = float(giorno_map.get(voce, 0) or 0)

        if tetto is not None and tetto > 0 and cur >= tetto:
            if voce != "live_tokens":
                return False
            esito = False

        nuovo = cur + float(quantita)
        giorno_map[voce] = int(nuovo) if nuovo.is_integer() else round(nuovo, 3)
        dati["giorni"][oggi] = giorno_map

        avv_oggi = list(dati["avvisati"].get(oggi) or [])
        if tetto is not None and tetto > 0 and nuovo >= 0.8 * tetto and voce not in avv_oggi:
            avv_oggi.append(voce)
            dati["avvisati"][oggi] = avv_oggi
            avviso_pct = int(100 * nuovo / tetto)

        _salva_locked(config.CONSUMI_FILE, dati)

    if avviso_pct is not None:
        logger.warning(f"[COSTI] {voce} al {avviso_pct}% del tetto giornaliero ({tetto})")
        if on_warn is not None:
            try:
                on_warn(voce, avviso_pct)
            except Exception:
                pass
    return esito


def leggi_consumi(giorni: int = 30) -> dict[str, dict[str, float]]:
    """Ritorna i consumi salvati degli ultimi N giorni (ordinati per data)."""
    cutoff = (date.today() - timedelta(days=max(1, giorni) - 1)).isoformat()
    with _lock:
        dati = _carica_locked(config.CONSUMI_FILE)
    return {
        k: dict(v)
        for k, v in sorted(dati["giorni"].items())
        if k >= cutoff and isinstance(v, dict)
    }


def reset_for_tests() -> None:
    """No-op hook di reset tra i test (lo stato e' su file isolato in tmp_path)."""
    return None
