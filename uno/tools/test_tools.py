"""Self-check minimo: `python -m uno.tools.test_tools` dalla root del progetto."""
from uno.tools.tools import calculate, run_sandbox_terminal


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
    print("ok")


if __name__ == "__main__":
    demo()
