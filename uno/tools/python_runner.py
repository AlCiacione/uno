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
import sys


def _radice(p):
    """Percorso assoluto normalizzato, senza link, per i confronti."""
    return os.path.normcase(os.path.realpath(p))


SANDBOX = _radice(os.environ["UNO_SANDBOX"])
CONSENTITI = [_radice(p) for p in os.environ.get("UNO_CONSENTITI", "").split(os.pathsep) if p]
# Librerie: prefissi di Python e ogni voce di sys.path (con 'uv run --with' le
# librerie stanno nella cache di uv, fuori dal prefisso).
LETTURA_LIBERA = [_radice(p) for p in {sys.prefix, sys.base_prefix, sys.exec_prefix,
                                        os.environ.get("SystemRoot", r"C:\Windows"), *filter(None, sys.path)}]
_SCRITTURA = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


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
    """Audit hook: decide per ogni accesso al filesystem o avvio di processo."""
    if evento == "open":
        p, modo, flag = _percorso(args[0]), args[1], args[2] or 0
        if p is None:
            return
        scrive = any(c in modo for c in "wax+") if modo else bool(flag & _SCRITTURA)
        if _dentro(p, [SANDBOX] + CONSENTITI) or (not scrive and _dentro(p, LETTURA_LIBERA)):
            return
        raise PermissionError(f"UNO_FUORI_SANDBOX|{'scrivere' if scrive else 'leggere'}|{p}")
    if evento in ("os.remove", "os.rmdir", "shutil.rmtree", "os.unlink"):
        p = _percorso(args[0])
        if p is not None and not _dentro(p, [SANDBOX]):
            raise PermissionError(f"UNO_VIETATO|eliminare fuori dalla sandbox|{p}")
    elif evento in ("os.rename", "os.replace", "os.mkdir", "os.chmod", "os.utime", "shutil.copyfile",
                    "shutil.copytree", "shutil.move", "os.link", "os.symlink"):
        for x in args[:2]:
            p = _percorso(x)
            if p is not None and not _dentro(p, [SANDBOX] + CONSENTITI):
                raise PermissionError(f"UNO_FUORI_SANDBOX|modificare|{p}")
    elif evento in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile"):
        raise PermissionError(f"UNO_VIETATO|avviare programmi|{args[0]!r}")


def main():
    """Legge lo script (prima dell'hook), installa l'hook ed esegue lo script."""
    script = os.path.abspath(sys.argv[1])
    with open(script, encoding="utf-8") as f:
        codice = f.read()
    sys.addaudithook(_hook)
    exec(compile(codice, script, "exec"), {"__name__": "__main__", "__file__": script})


if __name__ == "__main__":
    main()
