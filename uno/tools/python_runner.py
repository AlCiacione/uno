"""Esegue uno script scritto dal modello con un audit hook che ferma gli accessi
fuori dalla sandbox. Gira in un processo separato, avviato dal tool 'python':
    python -I python_runner.py <script>

Regole (ambiente: UNO_SANDBOX, UNO_CONSENTITI = percorsi gia' confermati):
- dentro la sandbox e nei percorsi consentiti: tutto libero;
- fuori: leggere/scrivere/creare/spostare si ferma con UNO_FUORI_SANDBOX, cosi'
  il tool chiede conferma e riesegue con il percorso consentito;
- eliminare fuori dalla sandbox e avviare programmi: sempre vietato (UNO_VIETATO).
La lettura di librerie Python (compresa la cache di uv) e font di sistema e' libera.

Non e' un isolamento: protegge da errori e casi normali, non da codice scritto
apposta per aggirarlo (ctypes, per esempio)."""
import os
from pathlib import Path
import sys


def _radice(p):
    """Percorso assoluto normalizzato, senza link, per i confronti."""
    return os.path.normcase(os.path.realpath(os.path.abspath(str(Path(os.path.expanduser(p)).resolve(strict=False)))))


SANDBOX = _radice(os.environ["UNO_SANDBOX"])
CONSENTITI = [_radice(p) for p in os.environ.get("UNO_CONSENTITI", "").split(os.pathsep) if p]
ALLOW_NET = os.environ.get("UNO_ALLOW_NET", "0") == "1"
# Librerie: prefissi di Python e ogni voce di sys.path (con 'uv run --with' le
# librerie stanno nella cache di uv, fuori dal prefisso).
LETTURA_LIBERA = [_radice(p) for p in {sys.prefix, sys.base_prefix, sys.exec_prefix,
                                        os.environ.get("SystemRoot", r"C:\Windows"), *filter(None, sys.path)}]
_SCRITTURA = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_EXT_VIETATE = {".pem", ".key", ".pfx", ".p12"}


def _dir_blacklist():
    dirs = [
        os.path.join("~", ".ssh"),
        os.path.join("~", ".gnupg"),
        os.path.join("~", ".aws"),
        os.path.join("~", ".azure"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(appdata)
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        for rel in (
            os.path.join("Google", "Chrome", "User Data"),
            os.path.join("Microsoft", "Edge", "User Data"),
            "BraveSoftware",
            os.path.join("Microsoft", "Credentials"),
            os.path.join("Microsoft", "Vault"),
            os.path.join("Microsoft", "Windows", "Notifications"),
        ):
            dirs.append(os.path.join(localappdata, rel))
    return tuple(_radice(d) for d in dirs)


BLACKLIST_DIRS = _dir_blacklist()


def _ha_componente_sensibile(norm):
    for part in Path(norm).parts:
        pl = part.lower()
        if pl == ".env" or pl.startswith(".env."):
            return True
    nome = os.path.basename(norm).lower()
    if nome.startswith(("id_rsa", "id_ed25519")):
        return True
    _, ext = os.path.splitext(nome)
    return ext in _EXT_VIETATE


def _in_blacklist(p, allow_system_lib=False):
    raw = os.path.normcase(os.path.abspath(os.path.expanduser(p)))
    if _ha_componente_sensibile(raw):
        return True
    norm = _radice(p)
    if _ha_componente_sensibile(norm):
        return True
    if allow_system_lib and any(norm == r or norm.startswith(r + os.sep) for r in LETTURA_LIBERA):
        return False
    return any(norm == d or norm.startswith(d + os.sep) for d in BLACKLIST_DIRS)


def _dentro(p, radici):
    """True se il percorso p sta in (o coincide con) una delle radici."""
    p = _radice(p)
    return any(p == r or p.startswith(r + os.sep) for r in radici)


def _percorso(x):
    """Il percorso come str, o None per descrittori numerici e simili."""
    if isinstance(x, (str, bytes, os.PathLike)):
        return os.fsdecode(x)
    return None


def _hook(evento, args):
    """Audit hook: decide per ogni accesso al filesystem, rete o avvio di processo."""
    if evento == "open":
        p, modo, flag = _percorso(args[0]), args[1], args[2] or 0
        if p is None:
            return
        scrive = any(c in modo for c in "wax+") if modo else bool(flag & _SCRITTURA)
        if _in_blacklist(p, allow_system_lib=not scrive):
            raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
        if _dentro(p, [SANDBOX] + CONSENTITI) or (not scrive and _dentro(p, LETTURA_LIBERA)):
            return
        raise PermissionError(f"UNO_FUORI_SANDBOX|{'scrivere' if scrive else 'leggere'}|{p}")
    if evento in ("os.scandir", "os.listdir"):
        p = _percorso(args[0]) if args else None
        if p is not None and _in_blacklist(p, allow_system_lib=True):
            raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
    elif evento in ("os.remove", "os.rmdir", "shutil.rmtree", "os.unlink"):
        p = _percorso(args[0])
        if p is not None and _in_blacklist(p):
            raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
        if p is not None and not _dentro(p, [SANDBOX]):
            raise PermissionError(f"UNO_VIETATO|eliminare fuori dalla sandbox|{p}")
    elif evento in ("os.rename", "os.replace", "os.mkdir", "os.chmod", "os.utime", "shutil.copyfile",
                    "shutil.copytree", "shutil.move", "os.link", "os.symlink"):
        for x in args[:2]:
            p = _percorso(x)
            if p is not None and _in_blacklist(p):
                raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
            if p is not None and not _dentro(p, [SANDBOX] + CONSENTITI):
                raise PermissionError(f"UNO_FUORI_SANDBOX|modificare|{p}")
    elif not ALLOW_NET and evento in ("socket.connect", "socket.bind", "socket.getaddrinfo", "urllib.Request"):
        raise PermissionError(f"UNO_VIETATO|accesso alla rete non consentito|{evento}")
    elif evento in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile"):
        raise PermissionError(f"UNO_VIETATO|avviare programmi|{args[0]!r}")
    elif evento == "ctypes.dlopen":
        p = _percorso(args[0]) if args else None
        if p is not None and (os.sep in p or "/" in p) and not _dentro(p, [SANDBOX] + LETTURA_LIBERA):
            raise PermissionError(f"UNO_VIETATO|caricamento libreria non consentito|{p}")


def main():
    """Legge lo script (prima dell'hook), installa l'hook ed esegue lo script."""
    script = os.path.abspath(sys.argv[1])
    with open(script, encoding="utf-8") as f:
        codice = f.read()
    sys.addaudithook(_hook)
    exec(compile(codice, script, "exec"), {"__name__": "__main__", "__file__": script})


if __name__ == "__main__":
    main()
