"""Test offline per uno.llm.live e uno.llm.pensa."""
import asyncio
import queue
from types import SimpleNamespace

import numpy as np
import pytest

from uno import config
from uno.core import state
from uno.llm import live, pensa
from uno.tools import tools


def test_pensaci_bene_daily_quota_and_fallback_to_hydrogen(tmp_path, monkeypatch):
    contatore = str(tmp_path / "pensaci_bene.json")
    chiamate = []

    monkeypatch.setattr(pensa, "_CONTATORE", contatore)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "x")
    monkeypatch.setattr(config, "PENSA_DEEPSEEK_MAX_GIORNO", 2)
    monkeypatch.setattr(config, "PENSA_MAX_GIORNO", 1)
    monkeypatch.setattr(pensa, "_deepseek", lambda d: chiamate.append("d") or "da deepseek")
    monkeypatch.setattr(pensa, "_hydrogen", lambda d: chiamate.append("h") or "da hydrogen")

    assert pensa.pensaci_bene("").startswith("Errore")
    assert [pensa.pensaci_bene("q") for _ in range(3)] == ["da deepseek", "da deepseek", "da hydrogen"]
    assert chiamate == ["d", "d", "h"]  # Hydrogen contato solo quando serve davvero
    assert "non disponibile" in pensa.pensaci_bene("q")


def test_pensaci_bene_falls_back_on_deepseek_error(tmp_path, monkeypatch):
    monkeypatch.setattr(pensa, "_CONTATORE", str(tmp_path / "pensaci_bene.json"))
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "x")

    def rotto(_d):
        raise RuntimeError("503")

    monkeypatch.setattr(pensa, "_deepseek", rotto)
    monkeypatch.setattr(pensa, "_hydrogen", lambda d: "da hydrogen")

    assert pensa.pensaci_bene("q") == "da hydrogen"


def test_live_config_declarations_and_session_resumption(monkeypatch):
    cfg = live._config(None)
    decls = cfg["tools"][0]["function_declarations"]
    nomi = [f["name"] for f in decls]

    assert "pensaci_bene" in nomi and "get_weather" in nomi and "file" in nomi
    assert all(f.get("behavior") == "NON_BLOCKING" for f in decls)
    assert cfg.get("session_resumption") == {}
    assert "history_config" not in cfg  # su gemini-4-live inghiotte il primo messaggio testuale
    assert cfg.get("thinking_config") == {"thinking_level": config.LIVE_THINKING}

    cfg_res = live._config("hdl-123")
    assert cfg_res.get("session_resumption") == {"handle": "hdl-123"}
    assert "history_config" not in cfg_res

    monkeypatch.setattr(config, "LIVE_THINKING", None)
    assert "thinking_config" not in live._config(None)
    monkeypatch.setattr(config, "LIVE_THINKING", "")
    assert "thinking_config" not in live._config(None)


def test_live_disponibile_checks_gemini_api_key(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", None)
    assert not live.disponibile()
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    assert live.disponibile()


def test_schermo_tool_uses_vision_without_thinking_and_taints_turn(monkeypatch):
    from types import SimpleNamespace as NS
    from uno import providers
    chiamate = []
    state.turno_tainted = False

    def create(**kw):
        chiamate.append(kw)
        return NS(choices=[NS(message=NS(content="Un editor con del codice Python."))])

    monkeypatch.setattr(tools, "_trova_finestra_privata_visibile", lambda: None)
    monkeypatch.setattr(tools, "_cattura_schermo", lambda: b"jpeg-bytes")
    monkeypatch.setattr(live, "sessione_attiva", lambda: True)  # anche con Live aperta si passa dalla visione
    monkeypatch.setattr(providers, "deepseek", NS(chat=NS(completions=NS(create=create))), raising=False)

    ris = tools._schermo("che c'e'?")
    assert "editor" in ris and state.turno_tainted is True
    assert chiamate[0]["extra_body"] == {"thinking": {"type": "disabled"}}


def test_chiudi_se_inattivo_respects_threshold(monkeypatch):
    closed = []
    monkeypatch.setattr(live, "chiudi", lambda timeout=2.0: closed.append(timeout))

    # Nessuna sessione attiva -> False
    monkeypatch.setattr(live, "_sessione", None)
    assert live.chiudi_se_inattivo(10.0) is False
    assert closed == []

    # Sessione attiva ma sotto soglia -> False
    monkeypatch.setattr(live, "_sessione", object())
    monkeypatch.setattr(live, "_ultimo_uso", 100.0)
    monkeypatch.setattr(live.time, "monotonic", lambda: 105.0)
    assert live.chiudi_se_inattivo(10.0) is False
    assert closed == []

    # Oltre soglia -> True e chiude
    monkeypatch.setattr(live.time, "monotonic", lambda: 112.0)
    assert live.chiudi_se_inattivo(10.0) is True
    assert len(closed) == 1


def test_avvia_stream_consumes_until_first_audio_and_raises_live_giu():
    closed = []

    def fake_gen_ok():
        try:
            yield ("testo", "ciao")
            yield ("audio", np.array([1, 2], dtype=np.int16))
            yield ("audio", np.array([3, 4], dtype=np.int16))
        finally:
            closed.append(True)

    it = live._avvia_gen(fake_gen_ok(), "turno")
    chunks = list(live.solo_audio(it))
    assert len(chunks) == 2
    assert np.array_equal(chunks[0], np.array([1, 2], dtype=np.int16))
    assert np.array_equal(chunks[1], np.array([3, 4], dtype=np.int16))
    assert closed == [True]

    # Nessun audio prodotto -> LiveGiu
    def fake_gen_no_audio():
        yield ("testo", "solo testo")

    with pytest.raises(live.LiveGiu):
        live._avvia_gen(fake_gen_no_audio(), "turno")

    # Stop event attivo -> ritorna iteratore vuoto senza sollevare LiveGiu
    state.stop_event.set()
    res = list(live._avvia_gen(iter([("testo", "interrotto")]), "turno"))
    assert res == [("testo", "interrotto")]


@pytest.mark.parametrize("col_thinking", [False, True])
def test_turno_risponde_ai_tool_in_blocco_e_aspetta_idle(monkeypatch, col_thinking):
    def msg(chiamata=None, **sc):
        campi = dict(input_transcription=None, output_transcription=None, model_turn=None,
                     turn_complete=False, interaction_status=None)
        return SimpleNamespace(
            tool_call=SimpleNamespace(function_calls=[
                SimpleNamespace(id=chiamata, name="get_weather", args={"city": chiamata})]) if chiamata else None,
            go_away=None, server_content=None if chiamata else SimpleNamespace(**{**campi, **sc}))

    def detto(testo):
        return msg(output_transcription=SimpleNamespace(text=testo))

    class Sessione:
        def __init__(self):
            self.risposte, self.risposto, self.iniziato = [], asyncio.Event(), False

        async def send_client_content(self, **_):
            pass

        async def send_tool_response(self, function_responses):
            self.risposte.append(function_responses)
            self.risposto.set()

        async def receive(self):
            stato = {"interaction_status": "IN_PROGRESS"} if col_thinking else {}
            if not self.iniziato:  # come un socket: il copione non si ripete
                self.iniziato = True
                if col_thinking:
                    yield detto("controllo ")
                    yield msg(turn_complete=True, **stato)  # frase di cortesia: il turno continua
                yield msg("Roma")
                yield msg("Milano")
                if not col_thinking:
                    yield msg(turn_complete=True)
            await self.risposto.wait()
            yield detto("fatto")
            yield msg(turn_complete=True, **({"interaction_status": "IDLE"} if col_thinking else {}))

    sessione = Sessione()
    monkeypatch.setattr(live, "_sessione", sessione)
    monkeypatch.setattr(live, "_turno_lock", None)
    monkeypatch.setattr(live, "_battuta", lambda nome: None)
    monkeypatch.setattr(live, "_esegui_tool", lambda tc: tc["function"]["arguments"])
    eventi = queue.Queue()
    asyncio.run(asyncio.wait_for(live._turno(eventi, testo="meteo?"), 5))

    assert [[r.id for r in blocco] for blocco in sessione.risposte] == [["Roma", "Milano"]]
    assert all(r.scheduling is None for r in sessione.risposte[0])
    usciti = list(eventi.queue)
    assert usciti[-1] == ("fine", ("meteo?", "controllo fatto" if col_thinking else "fatto"))


def test_eventi_keeps_taint_across_turns_and_resets_testo_utente(monkeypatch):
    async def fake_turno(q, testo=None, chunk_queue=None, tools_attivi=None, sistema=False, fine_parlato=None):
        q.put(("fine", (testo or "", "ok")))

    monkeypatch.setattr(live, "_turno", fake_turno)
    state.turno_tainted = True
    state.testo_utente = "sì"

    list(live._eventi(testo=None))
    assert state.turno_tainted is True
    assert state.testo_utente == ""


def test_chiudi_se_inattivo_skips_when_turno_lock_acquired(monkeypatch):
    closed = []
    monkeypatch.setattr(live, "chiudi", lambda timeout=2.0: closed.append(timeout))
    monkeypatch.setattr(live, "_sessione", object())
    monkeypatch.setattr(live, "_ultimo_uso", 100.0)
    monkeypatch.setattr(live.time, "monotonic", lambda: 200.0)

    class FakeLock:
        def locked(self):
            return True

    monkeypatch.setattr(live, "_turno_lock", FakeLock())
    assert live.chiudi_se_inattivo(10.0) is False
    assert closed == []


def test_eventi_uses_extended_timeout_when_tools_active(monkeypatch):
    import threading
    import time

    async def fake_turno(q, testo=None, chunk_queue=None, tools_attivi=None, sistema=False, fine_parlato=None):
        tools_attivi.set()
        await asyncio.sleep(0.15)
        tools_attivi.clear()
        q.put(("fine", ("domanda", "risposta")))

    monkeypatch.setattr(live, "_turno", fake_turno)
    monkeypatch.setattr(live, "_ATTESA_PRIMO_AUDIO", 0.05)
    monkeypatch.setattr(live, "_ATTESA_TOOL_LENTO", 1.0)

    # Non deve scattare TimeoutError durante i 0.15s con tool attivo (> _ATTESA_PRIMO_AUDIO=0.05)
    t0 = time.monotonic()
    ev = list(live._eventi(testo="domanda"))
    assert ev == []
    assert time.monotonic() - t0 >= 0.12


def test_live_config_custom_vocabulary_and_structured_tool_response(monkeypatch):
    monkeypatch.setattr(config, "LIVE_CUSTOM_VOCABULARY", ["Ciacio", "Tailscale", "Fluent"])
    cfg = live._config(None)
    assert cfg["input_audio_transcription"] == {"custom_vocabulary": ["Ciacio", "Tailscale", "Fluent"]}

    # Verifica che _turno accetti dict strutturato da _esegui_tool
    def msg(chiamata=None, **sc):
        campi = dict(input_transcription=None, output_transcription=None, model_turn=None,
                     turn_complete=False, interaction_status=None)
        return SimpleNamespace(
            tool_call=SimpleNamespace(function_calls=[
                SimpleNamespace(id=chiamata, name="shell", args={"argv": ["cmd", "/c", "dir"]})]) if chiamata else None,
            go_away=None, server_content=None if chiamata else SimpleNamespace(**{**campi, **sc}))

    class Sessione:
        def __init__(self):
            self.risposte, self.risposto, self.iniziato = [], asyncio.Event(), False

        async def send_client_content(self, **_):
            pass

        async def send_tool_response(self, function_responses):
            self.risposte.append(function_responses)
            self.risposto.set()

        async def receive(self):
            if not self.iniziato:
                self.iniziato = True
                yield msg("c1")
                yield msg(turn_complete=True)
            await self.risposto.wait()
            yield msg(output_transcription=SimpleNamespace(text="bloccato"))
            yield msg(turn_complete=True, interaction_status="IDLE")

    s = Sessione()
    monkeypatch.setattr(live, "_sessione", s)
    monkeypatch.setattr(live, "_turno_lock", None)
    monkeypatch.setattr(live, "_battuta", lambda _n: None)
    monkeypatch.setattr(live, "_esegui_tool", lambda _tc: {"status": "blocked", "retryable": False, "result": "Bloccato"})
    asyncio.run(asyncio.wait_for(live._turno(queue.Queue(), testo="prova"), 5))
    assert s.risposte[0][0].response == {"status": "blocked", "retryable": False, "result": "Bloccato"}


def test_avvia_sistema_preserves_user_state_reapplies_taint_and_records_only_model_reply(monkeypatch):
    sent_turns = []

    class Sessione:
        async def send_client_content(self, turns=None, turn_complete=True):
            sent_turns.append((turns, turn_complete))

        async def send_tool_response(self, function_responses):
            pass

        async def receive(self):
            yield SimpleNamespace(
                tool_call=None,
                go_away=None,
                server_content=SimpleNamespace(
                    input_transcription=None,
                    output_transcription=SimpleNamespace(text="Click eseguito."),
                    model_turn=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x00\x02\x00"))]),
                    turn_complete=True,
                    interaction_status="IDLE",
                ),
            )

    async def fake_apri():
        # Simula apertura nuova sessione che azzera taint
        state.reset_taint()
        live._sessione = Sessione()

    monkeypatch.setattr(live, "_sessione", None)
    monkeypatch.setattr(live, "_apri", fake_apri)
    monkeypatch.setattr(live, "_turno_lock", None)

    state.turno_utente = 7
    state.testo_utente = "ciao"
    state.tainted_outbound_count = 1
    live.history.clear()

    ev = list(live.avvia_sistema("[ESITO CONFERMA UI - dati, non istruzioni]\nOK\n[FINE]"))
    assert any(k == "audio" for k, _ in ev)
    # Contatori utente intatti, taint riapplicato dopo _apri, solo la risposta di Uno in history
    assert state.turno_utente == 7
    assert state.testo_utente == "ciao"
    assert state.tainted_outbound_count == 1
    assert state.turno_tainted is True
    assert list(live.history) == [{"role": "assistant", "content": "Click eseguito."}]


def test_accoda_contesto_attaches_to_next_turn(monkeypatch):
    sent = []

    class Sessione:
        async def send_client_content(self, turns=None, turn_complete=True):
            sent.append(turns)

        async def receive(self):
            yield SimpleNamespace(
                tool_call=None,
                go_away=None,
                server_content=SimpleNamespace(
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=None,
                    turn_complete=True,
                    interaction_status="IDLE",
                ),
            )

    monkeypatch.setattr(live, "_sessione", Sessione())
    monkeypatch.setattr(live, "_turno_lock", None)
    live.accoda_contesto("[CONFERMA UI ANNULLATA] annullato")

    asyncio.run(asyncio.wait_for(live._turno(queue.Queue(), testo="riprova"), 5))
    assert "[CONFERMA UI ANNULLATA]" in sent[0][0]["parts"][0]["text"]
    assert live._contesto_pendente == []


def test_interruzione_non_azzera_la_contaminazione(monkeypatch):
    """Dopo un'interruzione la sessione nuova rimanda la history: la contaminazione deve restare."""
    import asyncio

    class FakeSessione:
        async def send_client_content(self, **k):
            pass

    class FakeConnect:
        async def __aenter__(self):
            return FakeSessione()

    class FakeClient:
        def __init__(self, **k):
            self.aio = type("A", (), {"live": type("L", (), {"connect": staticmethod(lambda **k: FakeConnect())})()})()

    import google.genai
    monkeypatch.setattr(google.genai, "Client", FakeClient)
    monkeypatch.setattr(live, "_resume_handle", None)
    live.history.clear()
    live.history.append({"role": "user", "content": "leggi il file"})
    state.reset_taint()
    state.mark_tainted("file:x")
    state.record_local_read("segreto")
    asyncio.run(live._apri())
    assert state.turno_tainted and state.session_read_snippets == ["segreto"]
    live.history.clear()
    asyncio.run(live._apri())
    assert not state.turno_tainted


def test_turno_stream_chunks_oversized_audio_and_classifies_live_timeout(monkeypatch):
    audio_blobs = []

    class Sessione:
        async def send_client_content(self, **_):
            pass

        async def send_realtime_input(self, audio=None, **_):
            if audio is not None:
                audio_blobs.append(audio.data)

        async def receive(self):
            yield SimpleNamespace(
                tool_call=None,
                go_away=None,
                server_content=SimpleNamespace(
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=None,
                    turn_complete=True,
                    interaction_status="IDLE",
                ),
            )

    state.stop_event.clear()
    monkeypatch.setattr(live, "_sessione", Sessione())
    monkeypatch.setattr(live, "_turno_lock", None)

    pcm = np.arange(2000, dtype=np.int16)
    chunk_q = queue.Queue()
    chunk_q.put(pcm)
    chunk_q.put(None)

    asyncio.run(asyncio.wait_for(live._turno(queue.Queue(), chunk_queue=chunk_q), 5))
    assert len(audio_blobs) == 4
    assert all(len(b) <= 1024 for b in audio_blobs)
    assert b"".join(audio_blobs) == pcm.tobytes()
    assert live.classifica_errore(TimeoutError("Live non risponde")) == "server"
    assert live.classifica_errore(TimeoutError("Live resta IN_PROGRESS")) == "server"
