"""Terminale controllato 3-Tier (shell=False obbligatorio) + gestione task asincroni."""
import os

from .. import config
from ..agent.worker import worker
from ..core import security, state
from .file_e_python import _ENV_PERMESSE, _chiedi


def _solo_versione(argv: list[str]) -> bool:
    return len(argv) == 2 and argv[1] in ("--version", "-V", "-v", "version")


def _incornicia_output(out: str, label: str, *, esenta: bool = False) -> str:
    if esenta or not out or not out.strip():
        return out
    if out.startswith(("Operazione avviata in background", "Bloccato", "Errore", "IN ATTESA DI CONFERMA", "Vietato:")):
        return out
    return security.frame_untrusted(label, out)


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_PERMESSE}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def shell(argv, cwd="", background=False):
    """Tool LLM: esegue un comando come lista argv con shell=False e classificazione 3-Tier."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return "Errore: 'argv' deve essere una lista non vuota di argomenti stringhe."

    try:
        resolved_cwd = security.assert_path_allowed(cwd.strip()) if str(cwd or "").strip() else os.path.realpath(config.SANDBOX_DIR)
    except PermissionError as e:
        return f"Bloccato (Tier 2): {e}"
    if not os.path.isdir(resolved_cwd):
        return f"Errore: cartella di lavoro inesistente ({resolved_cwd})."

    decision = security.classify_shell_command(argv, tainted=state.turno_tainted, cwd=resolved_cwd)
    if decision.tier == 2 or not decision.allowed:
        return f"Bloccato (Tier 2): {decision.reason}"
    mostrato = " ".join(argv)
    if not security._ARGV0_CON_PERCORSO.search(argv[0]):
        # Per nome: si esegue il percorso assoluto trovato nel PATH, mai un omonimo nella cartella corrente.
        exe = security.resolve_executable(argv[0])
        if exe is None:
            return f"Errore: comando '{argv[0]}' non trovato nel PATH."
        argv = [exe, *argv[1:]]

    env = _clean_env()
    label = " ".join(mostrato.split()[:3])

    def _run():
        res = worker.run_command(
            argv,
            cwd=resolved_cwd,
            env=env,
            background=bool(background),
            label=label,
        )
        return _incornicia_output(res, "OUTPUT COMANDO NON FIDATO", esenta=_solo_versione(argv))

    if decision.needs_wyhiwr:
        return _chiedi(
            f"eseguire il comando: {mostrato}",
            _run,
            tool_name="shell",
            args={"argv": list(argv), "cwd": resolved_cwd},
            allow_always_binary=decision.allow_always_binary,
        )

    return _run()


def task(azione, task_id=""):
    """Tool LLM: ispeziona ('stato') o ferma ('annulla') i task in background."""
    az = str(azione or "").strip().lower()
    if az == "stato":
        res = worker.status(task_id)
        if res.startswith(("Nessun task", "Errore")) or "non trovato" in res:
            return res
        return security.frame_untrusted("OUTPUT TASK NON FIDATO", res)
    if az == "annulla":
        return worker.cancel(task_id)
    return "Errore: azione task deve essere 'stato' o 'annulla'."


SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Esegue un comando locale con lista argomenti esplicita (shell=False, 3-Tier). "
                           "Solo per comandi diretti senza operatori shell (niente bash/powershell/cmd).",
            "parameters": {
                "type": "object",
                "properties": {
                    "argv": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Lista argomenti esatta, es. ['git', 'status'].",
                    },
                    "cwd": {"type": "string", "description": "Cartella di lavoro opzionale."},
                    "background": {"type": "boolean", "description": "True per avviare subito in background."},
                },
                "required": ["argv"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task",
            "description": "Controlla lo stato o annulla un task lungo avviato in background.",
            "parameters": {
                "type": "object",
                "properties": {
                    "azione": {"type": "string", "enum": ["stato", "annulla"]},
                    "task_id": {"type": "string", "description": "ID del task (opzionale per stato)."},
                },
                "required": ["azione"],
            },
        },
    },
]

STRUMENTI = {"shell": shell, "task": task}
