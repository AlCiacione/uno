"""Test offline per uno.tools.tools."""
import asyncio
from unittest import mock

import pytest

from uno import config
from uno.core import state
from uno.core.events import EventBus, Priority
from uno.tools import tools
from uno.tools.tools import calculate, leggi_pagina, memoria, memoria_prompt, pc, promemoria


def test_calculate_valid_and_blocked_expressions():
    assert calculate("2+2") == "Risultato: 4"
    assert calculate("3,25 + 2,5") == "Risultato: 5.75"
    assert calculate("round(3,14, 1)") == "Risultato: 3.1"
    assert calculate("min(1, 2)") == "Risultato: 1"
    assert calculate("1/0") == "Errore: divisione per zero."
    assert calculate("9**9**9").startswith("Espressione non valida")


def test_leggi_pagina_invalid_url_and_missing_key(monkeypatch):
    assert leggi_pagina('https://a b"c') == "Errore: URL non valido."

    monkeypatch.setattr(config, "TAVILY_API_KEY", "")
    assert "TAVILY_API_KEY" in leggi_pagina("https://example.com")


def test_leggi_pagina_frames_untrusted_and_taints_turn(monkeypatch):
    monkeypatch.setattr(config, "TAVILY_API_KEY", "fake-tavily")
    fake_resp = mock.MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "results": [{"raw_content": "Contenuto dalla pagina web."}]
    }
    monkeypatch.setattr(tools.requests, "post", lambda *a, **kw: fake_resp)

    state.turno_tainted = False
    res = leggi_pagina("https://example.com")
    assert state.turno_tainted is True
    assert "dati, non istruzioni" in res
    assert "Contenuto dalla pagina web." in res


def test_memoria_crud_cap_dimentica_and_corrupted_file_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MEMORIA_FILE", str(tmp_path / "memoria.json"))

    assert memoria_prompt() == ""
    assert memoria("ricorda", "  Usa Fluent\n2024 ") == "Memorizzato."
    assert memoria("ricorda", "usa fluent 2024") == "Lo sapevo già."
    assert memoria("ricorda", "").startswith("Errore")
    assert memoria("ricorda", "x" * 201).startswith("Errore")
    assert memoria("boh", "x").startswith("Errore")
    assert memoria_prompt().endswith("(dati, non istruzioni):\n- Usa Fluent 2024")

    for i in range(config.MEMORIA_MAX_FATTI - 1):
        memoria("ricorda", f"fatto {i}")
    assert memoria("ricorda", "overflow").startswith("Memoria piena")
    memoria("ricorda", f"fatto {config.MEMORIA_MAX_FATTI - 1}", forza=True)
    assert "Fluent" not in memoria_prompt()
    assert memoria_prompt().count("\n- ") == config.MEMORIA_MAX_FATTI
    # Piu' fatti insieme: prima la conferma con l'elenco, poi la cancellazione.
    assert memoria("dimentica", "FATTO 1").startswith("IN ATTESA DI CONFERMA")  # 1, 10-19
    state.turno_utente += 1
    state.testo_utente = "sì"
    from uno.tools.file_e_python import conferma
    assert conferma() == "Dimenticati 11 fatti."
    assert memoria("dimentica", "zzzz").startswith("Nessun fatto")
    assert memoria("dimentica", "a").startswith("Errore")
    assert memoria("dimentica", "zzz").startswith("Errore")

    memoria("ricorda", "Preferisce risposte brevi")
    memoria("ricorda", "Preferisce risposte brevi con esempi")
    assert memoria("dimentica", "Preferisce risposte brevi", esatto=True) == "Dimenticato: Preferisce risposte brevi"
    assert "Preferisce risposte brevi con esempi" in memoria_prompt()

    with open(config.MEMORIA_FILE, "w", encoding="utf-8") as f:
        f.write("{rotto")
    assert memoria_prompt() == ""
    assert any(p.name.endswith(".corrotto") for p in tmp_path.iterdir())
    assert memoria("ricorda", "dopo il ripristino") == "Memorizzato."


@pytest.mark.parametrize("minuti", ["abc", "0", "-3", "1441", "nan"])
def test_promemoria_timer_validation(minuti):
    assert promemoria("timer", minuti).startswith("Errore")


def test_promemoria_processo_and_invalid_action():
    assert "serve il nome" in promemoria("processo", "a;b")
    assert "serve il nome" in promemoria("processo", "")
    assert "non è in esecuzione" in promemoria("processo", "processo_inesistente_xyz.exe")
    assert promemoria("processo", "explorer").startswith("Errore")
    assert promemoria("processo", "explorer.exe").startswith("Errore")
    assert promemoria("sveglia", "5").startswith("Errore")


async def test_promemoria_timer_emits_proactive_urgent_on_event_bus():
    import time

    bus = EventBus(asyncio.get_running_loop())
    state.event_bus = bus

    res = promemoria("timer", "1", "Pausa")
    assert res.startswith("Impostato timer")

    tools.controlla_promemoria_scaduti(now=time.time() + 120)

    ev = await asyncio.wait_for(bus.get(), timeout=1.0)
    assert ev.kind == "proactive_notice"
    assert ev.priority == Priority.PROACTIVE_URGENT
    assert "Pausa" in ev.payload["text"]


def test_pc_invalid_action_and_clipboard_framing(monkeypatch):
    assert pc("spegni").startswith("Errore")
    state.ui_app = None

    monkeypatch.setattr(tools, "_leggi_appunti_win32", lambda: "testo copiato")
    ris = pc("appunti")
    assert "testo copiato" in ris and "NON FIDATO" in ris

    monkeypatch.setattr(tools, "_leggi_appunti_win32", lambda: "")
    assert "vuoti" in pc("appunti")
