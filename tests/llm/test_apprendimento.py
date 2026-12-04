"""Test offline dell'apprendimento automatico della memoria."""
import types

from uno import config
from uno.llm import apprendimento as ap
from uno.tools.tools import memoria, memoria_fatti


def _risposta(testo):
    msg = types.SimpleNamespace(content=testo)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


def test_applica_removes_exact_matches_and_caps_additions(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MEMORIA_FILE", str(tmp_path / "memoria.json"))

    memoria("ricorda", "Usa Fluent 2024")
    ap.applica(
        {
            "rimuovi": ["Usa Fluent 2024", "inventato"],
            "stile": ["Preferisce risposte brevi"],
            "aggiungi": ["a", "b", "c", "d"],
        },
        memoria_fatti(),
    )
    assert memoria_fatti() == ["Preferisce risposte brevi", "a", "b", "c"]

    # JSON storto: niente danni.
    ap.applica({"aggiungi": "non una lista", "rimuovi": None}, memoria_fatti())
    assert len(memoria_fatti()) == 4

    # Rimozione esatta: non tocca fatti simili piu' lunghi.
    memoria("ricorda", "Preferisce risposte brevi con esempi")
    ap.applica({"rimuovi": ["Preferisce risposte brevi"]}, memoria_fatti())
    assert "Preferisce risposte brevi" not in memoria_fatti()
    assert "Preferisce risposte brevi con esempi" in memoria_fatti()


def test_rivedi_skips_short_turns_and_handles_invalid_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MEMORIA_FILE", str(tmp_path / "memoria.json"))

    chiamate = []
    finto = types.SimpleNamespace(
        chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(
                create=lambda **k: chiamate.append(k) or _risposta('{"aggiungi": ["Lavora su UNO"]}')
            )
        )
    )
    monkeypatch.setattr(ap.providers, "deepseek", finto)

    ap._turni[:] = [("ok", "Bene.")]
    ap._rivedi()
    assert not chiamate

    ap._turni[:] = [("Sto rifacendo la pipeline vocale del mio assistente", "Ottimo.")]
    ap._rivedi()
    assert len(chiamate) == 1 and not ap._turni
    assert "Lavora su UNO" in memoria_fatti()

    # Risposta non-JSON: logga e basta senza sollevare.
    finto.chat.completions.create = lambda **k: _risposta("boh")
    ap._turni[:] = [("Sto rifacendo la pipeline vocale del mio assistente", "Ottimo.")]
    ap._rivedi()
    assert not ap._turni


def test_registra_turno_rearms_timer(monkeypatch):
    monkeypatch.setattr(config, "APPRENDI_DOPO_SECONDI", 60)
    ap.registra_turno("uno", "x")
    primo = ap._timer
    ap.registra_turno("due", "y")
    assert primo.finished.is_set() and ap._timer is not primo
    ap._timer.cancel()
    ap._timer = None
    ap._turni.clear()


def test_flush_sincrono_runs_pending_review(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MEMORIA_FILE", str(tmp_path / "memoria.json"))
    finto = types.SimpleNamespace(
        chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(
                create=lambda **k: _risposta('{"aggiungi": ["Usa Python 3.12"]}')
            )
        )
    )
    monkeypatch.setattr(ap.providers, "deepseek", finto)
    ap.registra_turno("Sto scrivendo codice su Python 3.12 per il mio nuovo progetto", "Bene.")
    assert ap._timer is not None
    ap.flush_sincrono(timeout=2.0)
    assert ap._timer is None
    assert not ap._turni
    assert "Usa Python 3.12" in memoria_fatti()
