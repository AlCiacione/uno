"""Esegue uno script scritto dal modello con un audit hook che ferma gli accessi
fuori dalla sandbox. Gira in un processo separato, avviato dal tool 'python':
    python -I python_runner.py <script>

Regole (ambiente: UNO_SANDBOX, UNO_CONSENTITI = percorsi gia' confermati):
- dentro la sandbox e nei percorsi consentiti: tutto libero;
- fuori: leggere/scrivere/creare/spostare/elencare si ferma con UNO_FUORI_SANDBOX,
  cosi' il tool chiede conferma e riesegue con il percorso consentito;
- eliminare fuori dalla sandbox, avviare programmi, ctypes, registro e rete:
  sempre vietato (UNO_VIETATO).
La lettura di librerie Python (compresa la cache di uv) e font di sistema e' libera.

L'audit hook da solo non e' un isolamento: il blocco dei processi figli lo
impone Windows (job object con un solo processo), il resto lo filtra prima il
tool 'python', che manda in conferma ogni script fuori da un sottoinsieme sicuro.
Le regole stanno tutte dentro _crea_hook, con copie delle funzioni di sistema
prese all'avvio: lo script non le raggiunge e cambiare os.path non le tocca."""
import os
from pathlib import Path
import sys
import types


def _crea_hook(env):
    """Costruisce l'audit hook: stato e funzioni restano nella chiusura, non nei globali del modulo."""
    normcase, realpath, abspath, expanduser = os.path.normcase, os.path.realpath, os.path.abspath, os.path.expanduser
    basename, splitext, join, sep, fsdecode, pathsep = (os.path.basename, os.path.splitext, os.path.join,
                                                        os.sep, os.fsdecode, os.pathsep)
    PathLike, path_cls = os.PathLike, Path
    scrittura_flag = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC

    def radice(p):
        """Percorso assoluto normalizzato, senza link, per i confronti."""
        return normcase(realpath(abspath(str(path_cls(expanduser(p)).resolve(strict=False)))))

    sandbox = radice(env["UNO_SANDBOX"])
    consentiti = tuple(radice(p) for p in env.get("UNO_CONSENTITI", "").split(pathsep) if p)
    allow_net = env.get("UNO_ALLOW_NET", "0") == "1"
    # Librerie: prefissi di Python e ogni voce di sys.path (con 'uv run --with' le
    # librerie stanno nella cache di uv, fuori dal prefisso); font di sistema e utente.
    lettura_libera = tuple(radice(p) for p in {
        sys.prefix, sys.base_prefix, sys.exec_prefix, env.get("SystemRoot", r"C:\Windows"),
        join(env.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"),
        *filter(None, sys.path)} if p)
    ext_vietate = frozenset(e for e in env.get("UNO_BLACKLIST_EXTS", ".pem,.key,.pfx,.p12").split(",") if e)
    nomi_vietati = frozenset(n for n in env.get("UNO_BLACKLIST_NAMES", "").split(",") if n)
    blacklist_dirs = tuple(radice(d) for d in env.get("UNO_BLACKLIST_DIRS", "").split(pathsep) if d)
    # Sempre vietati: memoria nativa, processi, registro, raccolta di tutti gli oggetti vivi.
    prefissi_vietati = ("ctypes.", "_winapi.", "winreg.", "msvcrt.", "_posixsubprocess.")
    eventi_vietati = frozenset({
        "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile", "os.fork",
        "os.kill", "sys._current_frames", "sys._current_exceptions",
        "gc.get_objects", "gc.get_referrers", "gc.get_referents",
    })
    # Registro: solo lettura (dateutil legge il fuso orario), mai scrittura o registri remoti.
    registro_lettura = frozenset({"winreg.OpenKey/result", "winreg.EnumKey", "winreg.EnumValue", "winreg.QueryInfoKey",
                                  "winreg.QueryValue", "winreg.ExpandEnvironmentStrings", "winreg.PyHKEY.Detach",
                                  "winreg.QueryReflectionKey"})
    registro_scrittura = 0x0002 | 0x0004 | 0x0020 | 0x00010000 | 0x00040000 | 0x00080000  # SET/CREATE/LINK/DELETE/DAC/OWNER
    eventi_rete = frozenset({"socket.__new__", "socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg",
                             "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "urllib.Request"})

    def sensibile(norm):
        for part in path_cls(norm).parts:
            pl = part.lower().rstrip(". ")
            if pl == ".env" or pl.startswith(".env.") or pl in nomi_vietati:
                return True
        nome = basename(norm).lower().rstrip(". ")
        return nome.startswith(("id_rsa", "id_ed25519")) or splitext(nome)[1] in ext_vietate

    def dentro(p, radici):
        p = radice(p)
        return any(p == r or p.startswith(r + sep) for r in radici)

    def in_blacklist(p, allow_system_lib=False):
        if sensibile(normcase(abspath(expanduser(p)))) or sensibile(radice(p)):
            return True
        if allow_system_lib and dentro(p, lettura_libera):
            return False
        return dentro(p, blacklist_dirs)

    def percorso(x):
        return fsdecode(x) if isinstance(x, (str, bytes, PathLike)) else None

    def controlla(p, scrive, verbo=None):
        """Protetto -> vietato; sandbox/consentiti/librerie -> libero; altrimenti conferma."""
        if in_blacklist(p, allow_system_lib=not scrive):
            raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
        if dentro(p, (sandbox,) + consentiti) or (not scrive and dentro(p, lettura_libera)):
            return
        raise PermissionError(f"UNO_FUORI_SANDBOX|{verbo or ('scrivere' if scrive else 'leggere')}|{p}")

    def hook(evento, args):
        if evento == "open":
            p, modo, flag = percorso(args[0]), args[1], args[2] or 0
            if p is not None:
                controlla(p, any(c in modo for c in "wax+") if modo else bool(flag & scrittura_flag))
        elif evento in ("os.scandir", "os.listdir"):
            p = percorso(args[0]) if args else None
            controlla(p if p is not None else ".", False, "elencare")
        elif evento == "sqlite3.connect":
            p = percorso(args[0]) if args else None
            if p and p.startswith("file:"):
                raise PermissionError(f"UNO_VIETATO|database via URI non consentito|{p}")
            if p and p != ":memory:":
                controlla(p, True)
        elif evento == "os.truncate":
            p = percorso(args[0])
            if p is not None:
                controlla(p, True)
        elif evento in ("os.remove", "os.rmdir", "shutil.rmtree", "os.unlink"):
            p = percorso(args[0])
            if p is not None and in_blacklist(p):
                raise PermissionError(f"UNO_VIETATO|accesso a percorso protetto non consentito|{p}")
            if p is not None and not dentro(p, (sandbox,)):
                raise PermissionError(f"UNO_VIETATO|eliminare fuori dalla sandbox|{p}")
        elif evento in ("os.rename", "os.replace", "os.mkdir", "os.chmod", "os.utime", "shutil.copyfile",
                        "shutil.copytree", "shutil.move", "os.link", "os.symlink"):
            for x in args[:2]:
                p = percorso(x)
                if p is not None:
                    controlla(p, True, "modificare")
        elif evento in registro_lettura or (evento == "winreg.ConnectRegistry" and args[0] is None) or (
                evento == "winreg.OpenKey" and not (int(args[2] or 0) & registro_scrittura)):
            return
        elif evento in eventi_vietati or evento.startswith(prefissi_vietati):
            raise PermissionError(f"UNO_VIETATO|operazione di sistema non consentita ({evento})|")
        elif not allow_net and evento in eventi_rete:
            raise PermissionError(f"UNO_VIETATO|accesso alla rete non consentito|{evento}")

    return hook


def _isola_processo():
    """Job object di Windows con un solo processo: nessun programma figlio, nemmeno via ctypes."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class _Limiti(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    limiti = _Limiti(LimitFlags=0x00000008, ActiveProcessLimit=1)  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    ok = job and k32.SetInformationJobObject(wintypes.HANDLE(job), 2, ctypes.byref(limiti), ctypes.sizeof(limiti)) \
        and k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess()))
    if job:
        k32.CloseHandle(wintypes.HANDLE(job))  # il job resta finche' c'e' il processo; nessuno puo' piu' riaprirlo
    if not ok:
        raise SystemExit("UNO_VIETATO|isolamento del processo non riuscito|")


def main():
    """Legge lo script (prima dell'hook), isola il processo, installa l'hook ed esegue lo script."""
    script = os.path.abspath(sys.argv[1])
    with open(script, encoding="utf-8") as f:
        codice = f.read()
    _isola_processo()
    # Lo script non vede questo modulo: sys.modules['__main__'] e' un modulo vuoto.
    modulo = types.ModuleType("__main__")
    modulo.__file__ = script
    sys.modules["__main__"] = modulo
    compilato = compile(codice, script, "exec")
    sys.addaudithook(_crea_hook(dict(os.environ)))
    del codice
    exec(compilato, modulo.__dict__)


if __name__ == "__main__":
    main()
