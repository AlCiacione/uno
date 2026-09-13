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
    print("ok")


if __name__ == "__main__":
    demo()
