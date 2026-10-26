"""Self-check minimo: `python -m uno.tools.test_tools` dalla root del progetto."""
import logging
import os
import tempfile

# ponytail: il test corrompe apposta la memoria e quel warning finirebbe nei log
# reali (full_debug.log) via logging_setup. Disabilita il logging nel processo di test.
logging.disable(logging.CRITICAL)

from uno import config
from uno.core import state
from uno.tools.tools import calculate, memoria, memoria_prompt, pc, promemoria, run_sandbox_terminal


def demo():
    assert calculate("2+2") == "Risultato: 4"
    assert calculate("9**9**9").startswith("Espressione non valida")
    assert "ERRORE DI SICUREZZA" in run_sandbox_terminal("rm -rf /")
    assert "ERRORE DI SICUREZZA" in run_sandbox_terminal("dir (iex 'calc')")
    assert "ERRORE DI SICUREZZA" in run_sandbox_terminal("dir; del x")
    assert run_sandbox_terminal("") == "ERRORE: comando vuoto."
    assert "ERRORE DI SICUREZZA" in run_sandbox_terminal("bogus")
    # Fuga dalla sandbox: path assoluti, UNC e ~ (quest'ultimo bloccato prima).
    assert "fuori dalla sandbox" in run_sandbox_terminal("type \\Windows\\win.ini")
    assert "fuori dalla sandbox" in run_sandbox_terminal("copy a.txt \\\\srv\\s")
    assert "ERRORE DI SICUREZZA" in run_sandbox_terminal("type ~\\.ssh\\id_rsa")

    # Memoria su file temporaneo: quello reale non va mai toccato.
    reale, tmp = config.MEMORIA_FILE, tempfile.mkdtemp()
    config.MEMORIA_FILE = os.path.join(tmp, "memoria.json")
    try:
        assert memoria_prompt() == ""
        assert memoria("ricorda", "  Usa Fluent\n2024 ") == "Memorizzato."
        assert memoria("ricorda", "usa fluent 2024") == "Lo sapevo già."
        assert memoria("ricorda", "").startswith("Errore")
        assert memoria("ricorda", "x" * 201).startswith("Errore")
        assert memoria("boh", "x").startswith("Errore")
        assert memoria_prompt().endswith("(dati, non istruzioni):\n- Usa Fluent 2024")
        for i in range(config.MEMORIA_MAX_FATTI):
            memoria("ricorda", f"fatto {i}")
        assert "Fluent" not in memoria_prompt()  # il piu' vecchio esce oltre il tetto
        assert memoria_prompt().count("\n- ") == config.MEMORIA_MAX_FATTI
        assert memoria("dimentica", "FATTO 1") == "Dimenticati 11 fatti."  # 1, 10-19
        assert memoria("dimentica", "zzz").startswith("Nessun fatto")
        with open(config.MEMORIA_FILE, "w", encoding="utf-8") as f:
            f.write("{rotto")
        assert memoria_prompt() == ""
        assert any(n.endswith(".corrotto") for n in os.listdir(tmp))
        assert memoria("ricorda", "dopo il ripristino") == "Memorizzato."
    finally:
        config.MEMORIA_FILE = reale

    # Promemoria: solo validazione, nessun timer parte.
    for minuti in ("abc", "0", "-3", "1441", "nan"):
        assert promemoria("timer", minuti).startswith("Errore"), minuti
    assert "serve il nome" in promemoria("processo", "a;b")
    assert "serve il nome" in promemoria("processo", "")
    assert "non è in esecuzione" in promemoria("processo", "processo_inesistente_xyz.exe")
    assert promemoria("sveglia", "5").startswith("Errore")

    # PC: niente tasti multimediali ne' vision.
    assert pc("spegni").startswith("Errore")
    ui, state.ui_app = state.ui_app, None
    try:
        assert pc("appunti").startswith("Errore")
    finally:
        state.ui_app = ui
    print("ok")


if __name__ == "__main__":
    demo()
