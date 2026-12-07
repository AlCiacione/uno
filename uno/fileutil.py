"""Scrittura atomica dei file JSON di UNO (memoria, promemoria, consumi, allowlist, preferenze)."""
import json
import os


def scrivi_json_atomico(path: str, dati, indent: int = 1) -> None:
    """Scrive `dati` in `path` via .tmp + fsync + os.replace: mai un file a meta'."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
