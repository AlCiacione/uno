"""Self-check offline dell'apprendimento automatico della memoria (nessuna rete).

`python -m uno.llm.test_apprendimento` dalla root del progetto.
"""
import logging
import os
import tempfile
import types
from unittest.mock import patch

os.environ.setdefault("GROQ_API_KEY", "test-offline")
logging.disable(logging.CRITICAL)  # ponytail: niente righe di test nei log reali

from uno import config
from uno.llm import apprendimento as ap
from uno.tools.tools import memoria, memoria_fatti


def _risposta(testo):
    msg = types.SimpleNamespace(content=testo)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


def demo():
    reale, tmp = config.MEMORIA_FILE, tempfile.mkdtemp()
    config.MEMORIA_FILE = os.path.join(tmp, "memoria.json")
    try:
        memoria("ricorda", "Usa Fluent 2024")
        # Rimozione solo di fatti citati alla lettera; aggiunte con tetto.
        ap.applica({"rimuovi": ["Usa Fluent 2024", "inventato"], "stile": ["Preferisce risposte brevi"],
                    "aggiungi": ["a", "b", "c", "d"]}, memoria_fatti())
        assert memoria_fatti() == ["Preferisce risposte brevi", "a", "b", "c"]  # tetto 4, stile per primo
        ap.applica({"aggiungi": "non una lista", "rimuovi": None}, memoria_fatti())  # JSON storto: niente danni
        assert len(memoria_fatti()) == 4

        # Poco parlato -> nessuna chiamata al modello.
        chiamate = []
        finto = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(
            create=lambda **k: chiamate.append(k) or _risposta('{"aggiungi": ["Lavora su UNO"]}'))))
        with patch.object(ap.providers, "deepseek", finto):
            ap._turni[:] = [("ok", "Bene.")]
            ap._rivedi()
            assert not chiamate
            ap._turni[:] = [("Sto rifacendo la pipeline vocale del mio assistente", "Ottimo.")]
            ap._rivedi()
            assert len(chiamate) == 1 and not ap._turni
            assert "Lavora su UNO" in memoria_fatti()
            # Risposta non-JSON: logga e basta.
            finto.chat.completions.create = lambda **k: _risposta("boh")
            ap._turni[:] = [("Sto rifacendo la pipeline vocale del mio assistente", "Ottimo.")]
            ap._rivedi()
        # Il timer si riarma a ogni turno: una sola revisione per conversazione.
        with patch.object(config, "APPRENDI_DOPO_SECONDI", 60):
            ap.registra_turno("uno", "x")
            primo = ap._timer
            ap.registra_turno("due", "y")
            assert primo.finished.is_set() and ap._timer is not primo
            ap._timer.cancel()
            ap._turni.clear()
    finally:
        config.MEMORIA_FILE = reale
    print("ok")


if __name__ == "__main__":
    demo()
