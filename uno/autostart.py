"""Gestione avvio automatico con Windows via Registro HKCU (F84)."""
import os
import sys
import winreg

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "UNO"


def comando_avvio(repo_root: str | None = None) -> str:
    """Costruisce la riga di comando quotata per pythonw.exe + uno_avvio.pyw."""
    root = os.path.abspath(repo_root or os.path.dirname(os.path.dirname(__file__)))
    venv_pyw = os.path.join(root, ".venv", "Scripts", "pythonw.exe")
    if os.path.isfile(venv_pyw):
        pythonw = venv_pyw
    else:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        cand = os.path.join(exe_dir, "pythonw.exe")
        pythonw = cand if os.path.isfile(cand) else os.path.abspath(sys.executable)
    script = os.path.join(root, "uno_avvio.pyw")
    return f'"{pythonw}" "{script}"'


def attiva(repo_root: str | None = None) -> str:
    """Registra UNO in HKCU\\...\\Run con entrambi i percorsi tra virgolette."""
    cmd = comando_avvio(repo_root)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
        winreg.SetValueEx(k, _VALUE_NAME, 0, winreg.REG_SZ, cmd)
    return cmd


def disattiva() -> bool:
    """Rimuove UNO da HKCU\\...\\Run. Ritorna True se rimosso, False se assente."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, _VALUE_NAME)
        return True
    except FileNotFoundError:
        return False


def stato() -> str | None:
    """Ritorna il comando registrato in HKCU\\...\\Run oppure None se disattivo."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, _VALUE_NAME)
            return str(val)
    except FileNotFoundError:
        return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    azione = (args[0] if args else "stato").strip().lower()
    if azione == "on":
        print(f"Avvio automatico attivo: {attiva()}")
        return 0
    if azione == "off":
        print("Avvio automatico disattivato." if disattiva() else "Avvio automatico non era attivo.")
        return 0
    if azione == "stato":
        cur = stato()
        print(f"Attivo: {cur}" if cur else "Disattivo.")
        return 0
    print("Uso: uno-autostart [on|off|stato]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
