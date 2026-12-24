"""Tool 'file', 'python' e 'conferma'. Dentro la sandbox tutto e' libero; fuori
(solo sotto la cartella utente) cercare ed elencare sono liberi, aprire,
scrivere, spostare e copiare chiedono conferma. Fuori dalla sandbox non si
elimina mai: 'elimina' sposta in DA_ELIMINARE_DIR, e Giacomo verifica.

La conferma e' un normale turno di conversazione, quindi funziona dal PC come
dal telefono: il tool mette l'operazione in attesa, Uno chiede, e 'conferma'
la esegue solo se l'ultimo messaggio VERO di Giacomo (non il modello) dice si'."""
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import time
import uuid

from .. import config
from ..agent.worker import termina_albero, worker
from ..core import security, state
from ..core.security import BLACKLISTED_EXTENSIONS, assert_path_allowed, blacklisted_dirs, is_path_blacklisted
from ..logging_setup import tools_logger

SANDBOX = os.path.realpath(config.SANDBOX_DIR)
HOME = os.path.realpath(os.path.expanduser("~"))


def _chiedi(cosa, esegui, tool_name="file", args=None, allow_always_binary=None, voice_summary=None, ui_only=False):
    """Registra una PendingAction WYHIWR in security e chiede conferma a Giacomo."""
    try:
        security.register_pending_action(
            tool_name,
            args if args is not None else {"cosa": cosa},
            cosa,
            esegui,
            tainted_warning=state.turno_tainted,
            taint_sources=state.taint_sources,
            allow_always_binary=allow_always_binary,
            voice_summary=voice_summary,
            ui_only=ui_only,
        )
    except security.PendingBusy as e:
        return (
            f"Bloccato: c'e' gia' una conferma aperta ({e}). "
            "Aspetta la risposta di Giacomo prima di chiederne un'altra."
        )
    if ui_only:
        return (
            "IN ATTESA DI CONFERMA: di' soltanto 'ti ho aperto la conferma sul popup'. "
            "Non ripetere il comando e non chiamare 'conferma' a voce."
        )
    return (
        "IN ATTESA DI CONFERMA: di' soltanto 'ti leggo la richiesta'. "
        "Non ripetere il comando: lo legge il sistema. Se risponde di si', chiama 'conferma'."
    )


def conferma():
    """Tool LLM: esegue l'operazione WYHIWR in attesa, solo se Giacomo ha detto si'."""
    ok, msg = security.confirm_pending_action(source="voice", user_text=state.testo_utente)
    if ok:
        tools_logger.info("[CONFERMA] operazione WYHIWR eseguita")
    return msg


# --- Percorsi -------------------------------------------------------------
# Cartelle note di Windows (seguono lo spostamento su OneDrive), chiamabili per nome.
_NOTE = {"desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "documenti": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
         "download": "374DE290-123F-4565-9164-39C4925E467B", "immagini": "33E28130-4E1E-4676-835A-98395C3BC3BB",
         "musica": "4BD8D571-6D19-48D3-BE97-422220080E43", "video": "18989B1D-99B5-455B-841C-AB7C74E4DDFC"}


def _cartella_nota(nome):
    """Percorso reale di una cartella nota (es. Documenti su OneDrive)."""
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(_NOTE[nome]).bytes_le)
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)):
        return os.path.join(HOME, nome.capitalize())
    try:
        return out.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def _dentro(p, radice):
    """True se p sta in radice o coincide."""
    p, radice = os.path.normcase(p), os.path.normcase(radice)
    return p == radice or p.startswith(radice + os.sep)


def _risolvi(percorso):
    """'Documenti/x', percorso assoluto o relativo (= sandbox) -> (percorso reale, dentro_sandbox).
    Solleva ValueError fuori dalla cartella utente."""
    percorso = (percorso or "").strip().strip('"')
    testa, _, resto = percorso.replace("\\", "/").partition("/")
    if testa.lower() in _NOTE:
        p = os.path.join(_cartella_nota(testa.lower()), resto)
    elif percorso.lower() in ("", "sandbox"):
        p = SANDBOX
    elif os.path.isabs(percorso):
        p = percorso
    else:
        p = os.path.join(SANDBOX, percorso)
    assert_path_allowed(p)
    p = assert_path_allowed(os.path.realpath(p))
    if not _dentro(p, HOME):
        raise ValueError(f"'{percorso}' e' fuori dalle cartelle consentite")
    return p, _dentro(p, SANDBOX)


def _nome(p):
    """Percorso leggibile: relativo alla sandbox o alla home."""
    for radice, etichetta in ((SANDBOX, "sandbox"), (HOME, "~")):
        if _dentro(p, radice):
            return os.path.join(etichetta, os.path.relpath(p, radice)).rstrip("\\.")
    return p


# --- Tool 'file' ------------------------------------------------------------
def _elimina_fuori(p):
    """Mai eliminare fuori dalla sandbox: sposta in DA_ELIMINARE_DIR (nome con data)."""
    cartella = config.DA_ELIMINARE_DIR or os.path.join(_cartella_nota("desktop"), "DA ELIMINARE")
    os.makedirs(cartella, exist_ok=True)
    dest = os.path.join(cartella, time.strftime("%Y%m%d-%H%M%S_") + os.path.basename(p))
    shutil.move(p, dest)
    return f"Spostato in DA ELIMINARE: {_nome(p)}. Lo cancelli tu dopo averlo verificato."


def _esegui(azione, p, d, contenuto):
    """Esegue un'azione gia' autorizzata. p, d: percorsi reali (d solo per sposta/copia)."""
    if azione == "leggi":
        state.mark_tainted(f"file:{os.path.basename(p)}")
        with open(p, encoding="utf-8", errors="replace") as f:
            testo = f.read(config.MAX_TOOL_OUTPUT_CHARS + 1)
        state.record_local_read(testo)
        return testo[:config.MAX_TOOL_OUTPUT_CHARS] + ("\n[TRONCATO]" if len(testo) > config.MAX_TOOL_OUTPUT_CHARS else "")
    if azione in ("scrivi", "aggiungi"):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if azione == "scrivi" and os.path.exists(p) and not _dentro(p, SANDBOX):
            cartella = config.DA_ELIMINARE_DIR or os.path.join(_cartella_nota("desktop"), "DA ELIMINARE")
            os.makedirs(cartella, exist_ok=True)
            bak = os.path.join(cartella, f"{os.path.basename(p)}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
            shutil.copy2(p, bak)
        with open(p, "w" if azione == "scrivi" else "a", encoding="utf-8") as f:
            f.write(contenuto)
        return f"Scritto {_nome(p)}."
    if azione == "crea_cartella":
        os.makedirs(p, exist_ok=True)
        return f"Cartella {_nome(p)} pronta."
    if azione in ("sposta", "copia"):
        if os.path.isdir(d):
            d = os.path.join(d, os.path.basename(p))
        if os.path.exists(d):
            return f"Errore: {_nome(d)} esiste gia'."
        if azione == "sposta":
            shutil.move(p, d)
        elif os.path.isdir(p):
            shutil.copytree(p, d)
        else:
            shutil.copy2(p, d)
        return f"{'Spostato' if azione == 'sposta' else 'Copiato'} {_nome(p)} in {_nome(d)}."
    if azione == "elimina":
        if os.path.normcase(p) == os.path.normcase(SANDBOX):
            return "Errore: non elimino la sandbox intera."
        if not _dentro(p, SANDBOX):
            return _elimina_fuori(p)
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        return f"Eliminato {_nome(p)}."
    return f"Errore: azione '{azione}' sconosciuta."


def _elenca(p):
    """Contenuto di una cartella: cartelle con '/' finale, al massimo 60 voci."""
    voci = sorted(
        (e for e in os.scandir(p) if not is_path_blacklisted(e.path)),
        key=lambda e: (not e.is_dir(), e.name.lower()),
    )
    nomi = [e.name + ("/" if e.is_dir() else "") for e in voci[:60]]
    return f"{_nome(p)}: " + (", ".join(nomi) or "vuota") + (f" (e altre {len(voci) - 60})" if len(voci) > 60 else "")


_SALTA = {"appdata", ".git", ".venv", "node_modules", "__pycache__", "$recycle.bin"}


def _cerca(p, testo):
    """Nomi che contengono 'testo' sotto p: al massimo 30 risultati e 3 secondi."""
    testo, trovati, fine = testo.lower(), [], time.monotonic() + 3
    for radice, cartelle, files in os.walk(p):
        cartelle[:] = [
            c for c in cartelle
            if c.lower() not in _SALTA and not is_path_blacklisted(os.path.join(radice, c))
        ]
        visibili = [n for n in cartelle + files if not is_path_blacklisted(os.path.join(radice, n))]
        trovati += [_nome(os.path.join(radice, n)) for n in visibili if testo in n.lower()]
        if len(trovati) >= 30 or time.monotonic() > fine:
            break
    return ("Trovati: " + "; ".join(trovati[:30])) if trovati else f"Nessun nome con '{testo}' in {_nome(p)}."


def _e_file_critico_uno(p: str) -> bool:
    """True se p e' dentro .git o coincide con un file di configurazione/stato critico di UNO."""
    norm = os.path.normcase(os.path.realpath(p))
    parts = {part.lower() for part in norm.replace("/", "\\").split("\\") if part}
    if ".git" in parts:
        return True
    critici = (
        getattr(config, "__file__", None),
        getattr(config, "SHELL_ALLOW_FILE", None),
        getattr(config, "MEMORIA_FILE", None),
        getattr(config, "PROMEMORIA_FILE", None),
        getattr(config, "CONSUMI_FILE", None),
    )
    for c in critici:
        if c and norm == os.path.normcase(os.path.realpath(c)):
            return True
    return False


def file(azione, percorso="", destinazione="", contenuto="", testo=""):
    """Tool LLM: file e cartelle. Percorsi relativi = sandbox; 'Documenti/...',
    'Desktop/...', 'Download/...' o assoluti sotto la cartella utente."""
    try:
        p, p_sandbox = _risolvi(percorso)
        if azione == "elenca":
            res = _elenca(p)
            return res if p_sandbox else security.frame_untrusted("ELENCO FILE NON FIDATO", res)
        if azione == "cerca":
            res = _cerca(p, testo or os.path.basename(percorso))
            return res if p_sandbox else security.frame_untrusted("ELENCO FILE NON FIDATO", res)
        if azione not in ("leggi", "scrivi", "aggiungi", "crea_cartella", "sposta", "copia", "elimina"):
            return f"Errore: azione '{azione}' sconosciuta."
        if azione not in ("scrivi", "aggiungi", "crea_cartella") and not os.path.exists(p):
            return f"Errore: {_nome(p)} non esiste."
        d, d_sandbox = _risolvi(destinazione) if azione in ("sposta", "copia") else (None, True)
        critico = azione in ("scrivi", "aggiungi", "sposta", "copia", "elimina") and (
            _e_file_critico_uno(p) or (bool(d) and _e_file_critico_uno(d))
        )
        if p_sandbox and d_sandbox and not critico and not (state.turno_tainted and azione != "leggi"):
            return _esegui(azione, p, d, contenuto)
        elimina_label = "eliminare" if p_sandbox else "spostare in DA ELIMINARE"
        verbo = {"elimina": elimina_label, "leggi": "aprire", "crea_cartella": "creare la cartella",
                 "scrivi": "scrivere", "aggiungi": "aggiungere testo a", "sposta": "spostare",
                 "copia": "copiare"}.get(azione, azione)
        cosa = f"{verbo} {_nome(p)}" + (f" in {_nome(d)}" if d else "")
        args = {"azione": azione, "percorso": p, "destinazione": d or ""}
        voice_summary = None
        ui_only = critico
        if critico:
            cosa = "[ATTENZIONE: file protetto di UNO o .git] " + cosa
        if azione in ("scrivi", "aggiungi"):
            esiste = os.path.exists(p)
            anteprima = contenuto[:1500]
            cosa += (
                f" ({len(contenuto)} caratteri"
                f"{', SOVRASCRIVE il file esistente' if esiste and azione == 'scrivi' else ''})"
                f": «{anteprima}{'…' if len(contenuto) > 1500 else ''}»"
            )
            voice_summary = f"{verbo} {_nome(p)} ({len(contenuto)} caratteri)"
            ui_only = ui_only or len(contenuto) > 200 or "\n" in contenuto
            args["contenuto_len"] = len(contenuto)
            args["contenuto_sha256"] = hashlib.sha256(contenuto.encode("utf-8")).hexdigest()
        return _chiedi(
            cosa,
            lambda: _esegui(azione, p, d, contenuto),
            tool_name="file",
            args=args,
            voice_summary=voice_summary,
            ui_only=ui_only,
        )
    except Exception as e:
        return f"Errore file: {e}"


# --- Tool 'python' ------------------------------------------------------------
_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "python_runner.py")
_UV = shutil.which("uv") or os.path.expanduser(r"~\.local\bin\uv.exe")
_LIBRERIA_OK = re.compile(r"^[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,\-]+\])?([<>=!~]=?[A-Za-z0-9_.*]+)?$")
_IMMAGINI = (".png", ".jpg", ".jpeg", ".svg", ".pdf")
_ENV_PERMESSE = {
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH",
}
# Script liberi (senza conferma): solo questi moduli e niente introspezione.
# Tutto il resto si esegue dopo che Giacomo ha visto e confermato lo script.
# Esclusi apposta string, operator, functools, typing e dataclasses: offrono accesso agli
# attributi per nome costruito a runtime (Formatter.get_field, attrgetter) o valutano stringhe.
_MODULI_LIBERI = frozenset({
    "math", "cmath", "statistics", "random", "decimal", "fractions", "datetime", "time", "calendar",
    "json", "csv", "re", "textwrap", "itertools", "collections", "numbers", "enum", "heapq", "bisect",
    "copy", "pprint", "pathlib", "numpy", "matplotlib", "mpl_toolkits",
})
_NOMI_VIETATI = frozenset({
    "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals",
    "vars", "breakpoint", "input", "help", "memoryview",
})
_ATTRIBUTI_VIETATI = frozenset({
    "ctypeslib", "ctypes", "f2py", "distutils", "testing", "lib", "system",
    "popen", "spawn", "import_module", "exec_module", "format_map",
    # moduli di sistema raggiungibili come attributo di un modulo libero (pathlib.os, matplotlib.sys...)
    "os", "sys", "builtins", "subprocess", "importlib", "shutil", "socket", "io", "codecs", "gc", "inspect",
})
_DUNDER_OK = frozenset({"__name__", "__file__", "__main__"})


def _motivo_conferma(codice):
    """'' se lo script sta nel sottoinsieme libero; altrimenti perche' serve la conferma."""
    import ast
    try:
        albero = ast.parse(codice)
    except SyntaxError:
        return ""  # non parte nemmeno: l'errore torna al modello
    moduli = {(a.asname or a.name).split(".")[0] for n in ast.walk(albero)
              if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    for n in ast.walk(albero):
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)):
            radice = n
            while isinstance(radice, ast.Attribute):
                radice = radice.value
            if isinstance(radice, ast.Name) and radice.id in moduli:
                return f"modifica il modulo {radice.id}"
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            if isinstance(n, ast.ImportFrom) and (n.level or not n.module):
                return "usa un import relativo"
            nomi = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module]
            for nome in nomi:
                parti = nome.split(".")
                if parti[0] not in _MODULI_LIBERI or any(x.startswith("_") or x in _ATTRIBUTI_VIETATI for x in parti[1:]):
                    return f"usa il modulo {nome}"
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    if a.name.startswith("_") or a.name in _ATTRIBUTI_VIETATI:
                        return f"importa {a.name}"
        elif isinstance(n, ast.Name) and ((n.id.startswith("__") and n.id not in _DUNDER_OK) or n.id in _NOMI_VIETATI):
            return f"usa {n.id}"
        elif isinstance(n, ast.keyword) and n.arg == "allow_pickle":
            return "carica dati pickle"
        elif isinstance(n, ast.Attribute) and (n.attr.startswith("_") or n.attr in _ATTRIBUTI_VIETATI):
            return f"usa .{n.attr}"
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and "__" in n.value and n.value not in _DUNDER_OK:
            return "contiene nomi interni"
    return ""


_termina_albero = termina_albero


def _esegui_python(codice, consentiti, librerie=()):
    """Scrive lo script nella sandbox e lo esegue col runner dentro un ambiente
    temporaneo di uv (nulla si installa nel sistema ne' nell'ambiente di UNO); se
    tocca file fuori dalla sandbox mette in attesa di conferma e riesegue col
    percorso consentito."""
    nascosti = os.path.join(SANDBOX, ".script")
    os.makedirs(nascosti, exist_ok=True)
    script = os.path.join(nascosti, f"script_{uuid.uuid4().hex[:8]}.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(codice)
    prima = {n: os.path.getmtime(os.path.join(SANDBOX, n)) for n in os.listdir(SANDBOX)}
    tmp = os.path.join(SANDBOX, ".tmp")
    os.makedirs(tmp, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_PERMESSE}
    env |= {"UNO_SANDBOX": SANDBOX, "UNO_CONSENTITI": os.pathsep.join(consentiti),
            "UNO_ALLOW_NET": "0",
            "UNO_BLACKLIST_DIRS": os.pathsep.join(blacklisted_dirs()),
            "UNO_BLACKLIST_EXTS": ",".join(sorted(BLACKLISTED_EXTENSIONS)),
            "UNO_BLACKLIST_NAMES": ",".join(sorted(security.BLACKLISTED_NAMES)),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": os.path.join(SANDBOX, ".matplotlib"),
            "TEMP": tmp, "TMP": tmp, "PYTHONIOENCODING": "utf-8"}
    con = [a for lib in (*config.PYTHON_LIBRERIE_BASE, *librerie) for a in ("--with", lib)]
    comando = [_UV, "run", "-q", "--no-project", "--python", config.PYTHON_VERSIONE, *con,
               "python", "-I", _RUNNER, script]
    proc = None
    try:
        proc = subprocess.Popen(comando, cwd=SANDBOX, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        worker.register_proc(proc)
        try:
            stdout, stderr = proc.communicate(timeout=config.PYTHON_TIMEOUT)
        except subprocess.TimeoutExpired:
            _termina_albero(proc)
            proc.communicate()
            return f"Errore: script interrotto dopo {config.PYTHON_TIMEOUT} secondi."
    finally:
        if proc is not None:
            worker.unregister_proc(proc)
        try:
            os.remove(script)
        except OSError:
            pass
    tools_logger.info(f"[PYTHON] uscita={proc.returncode} stdout={len(stdout)}c stderr={len(stderr)}c")
    # L'ultima occorrenza: la traccia d'errore riporta anche la riga di codice del runner.
    fuori = ([None] + list(re.finditer(r"UNO_FUORI_SANDBOX\|(\w+)\|(.+)", stderr)))[-1]
    if fuori:
        verbo, percorso = fuori.group(1), fuori.group(2).strip()
        if not _dentro(os.path.realpath(percorso), HOME):
            return f"Vietato: lo script voleva {verbo} {percorso}, fuori dalla cartella utente."
        return _chiedi(
            f"lasciare che lo script possa {verbo} {_nome(percorso)}",
            lambda: _esegui_python(codice, consentiti + [percorso], librerie),
            tool_name="python",
            args={"codice": codice, "consentiti": consentiti + [percorso], "librerie": list(librerie)},
        )
    vietato = ([None] + list(re.finditer(r"UNO_VIETATO\|([^|{}]+)\|", stderr)))[-1]
    if vietato:
        motivo = vietato.group(1)
        if "eliminare" in motivo:
            return f"Vietato: {motivo}. Per togliere file usa il tool 'file' con 'elimina'."
        return f"Vietato: {motivo}."
    nuove = [n for n in os.listdir(SANDBOX) if n.lower().endswith(_IMMAGINI)
             and os.path.getmtime(os.path.join(SANDBOX, n)) != prima.get(n)]
    for n in nuove:
        os.startfile(os.path.join(SANDBOX, n))  # i grafici si aprono sullo schermo del PC
    uscita = stdout.strip()
    if consentiti:  # ha letto file di Giacomo: come il tool 'file', la sessione e' contaminata
        state.mark_tainted("python:file")
        state.record_local_read(uscita)
    if proc.returncode:
        uscita = f"Errore python (codice {proc.returncode}):\n{stderr[-1500:].strip()}" + (f"\nOutput:\n{uscita}" if uscita else "")
    if nuove:
        uscita += f"\nAperti sul PC: {', '.join(nuove)}."
    return (uscita or "Eseguito, nessun output.")[:config.MAX_TOOL_OUTPUT_CHARS]


def python(codice, librerie=None, background=False):
    """Tool LLM: esegue un piccolo script Python nella sandbox (grafici, calcoli, automazioni)."""
    if isinstance(librerie, str):  # il modello a volte passa "numpy, scipy" invece di una lista
        librerie = re.split(r"[\s,;]+", librerie)
    librerie = [str(x).strip() for x in (librerie or []) if str(x).strip()]
    sbagliate = [x for x in librerie if not _LIBRERIA_OK.match(x)]
    if sbagliate:
        return f"Errore: nomi di libreria non validi: {sbagliate}."
    codice = str(codice or "")
    run_fn = (
        (lambda: worker.run_callable("python", lambda: _esegui_python(codice, [], librerie), background=True))
        if background
        else (lambda: _esegui_python(codice, [], librerie))
    )
    motivo = _motivo_conferma(codice)
    if librerie or motivo:
        righe = codice.strip().splitlines()
        anteprima = " / ".join(r.strip() for r in righe[:6] if r.strip())[:300]
        perche = ", ".join(x for x in (f"installa {', '.join(librerie)}" if librerie else "", motivo) if x)
        return _chiedi(
            f"eseguire uno script Python ({len(righe)} righe, {perche}): {anteprima}",
            run_fn,
            tool_name="python",
            args={"codice": codice, "librerie": librerie, "background": bool(background)},
            voice_summary=f"eseguire uno script Python che {perche}",
        )
    try:
        return run_fn()
    except Exception as e:
        return f"Errore python: {e}"


# --- Schema per l'LLM -----------------------------------------------------
SCHEMA = [
    {"type": "function", "function": {
        "name": "file",
        "description": "File e cartelle. Percorsi relativi = sandbox (libera); 'Documenti/...', 'Desktop/...', "
                       "'Download/...' o assoluti = cartelle di Giacomo (aprire, scrivere, spostare chiede conferma; "
                       "'elimina' li sposta in DA ELIMINARE, mai cancellati).",
        "parameters": {"type": "object", "properties": {
            "azione": {"type": "string", "enum": ["elenca", "cerca", "leggi", "scrivi", "aggiungi",
                                                  "crea_cartella", "sposta", "copia", "elimina"]},
            "percorso": {"type": "string"},
            "destinazione": {"type": "string", "description": "Per sposta e copia."},
            "contenuto": {"type": "string", "description": "Per scrivi e aggiungi."},
            "testo": {"type": "string", "description": "Per cerca: parte del nome."},
        }, "required": ["azione"]}}},
    {"type": "function", "function": {
        "name": "python",
        "description": "Esegue un breve script Python nella sandbox: grafici (matplotlib, salva in png: si "
                       "aprono sul PC), calcoli, piccole automazioni. numpy e matplotlib ci sono gia'.",
        "parameters": {"type": "object", "properties": {
            "codice": {"type": "string"},
            "librerie": {"type": "array", "items": {"type": "string"}, "description": "Altre librerie pip, se servono."},
            "background": {"type": "boolean", "description": "True per avviare subito in background."},
        }, "required": ["codice"]}}},
    {"type": "function", "function": {
        "name": "conferma",
        "description": "Esegue l'operazione in attesa, solo dopo che Giacomo ha risposto si'.",
        "parameters": {"type": "object", "properties": {}}}},
]
STRUMENTI = {"file": file, "python": python, "conferma": conferma}
