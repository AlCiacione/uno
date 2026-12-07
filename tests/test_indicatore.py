"""Test Fase 1-2 per modello di stato, vista pura, disegno, sottotitoli e THINKING."""
import asyncio
from pathlib import Path
import queue
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from uno import config
from uno.audio.wakeword import WakeWordDetector
from uno.core import orchestrator, state
from uno.core.state import AgentPhase
from uno.llm import live
from uno.ui import disegno
from uno.ui.vista import Condizione, scegli_vista


def _c(codice: str, livello: str, testo: str, da_quando: float = 10.0, ora_testo: str = "12:00") -> Condizione:
    return Condizione(codice=codice, livello=livello, testo=testo, da_quando=da_quando, ora_testo=ora_testo)


def test_scegli_vista_regole_e_priorita():
    # Idle senza condizioni -> tutto spento/nascosto
    v = scegli_vista(AgentPhase.IDLE, [], False, "", 0.0, 0.0, False, 0.0, False, ora=20.0)
    assert v.bordo_stato == "spento" and v.isola is None

    # Priorita': WYHIWR batte errore, mic_off, avviso, sottotitolo
    conds = [
        _c("live_quota", "errore", "Quota Gemini finita", 18.0),
        _c("mic_off", "info", "Microfono spento", 18.0),
        _c("live_rete", "avviso", "Senza rete", 18.0),
    ]
    v = scegli_vista(AgentPhase.LISTENING, conds, True, "Ciao", 19.0, 0.0, False, 0.0, False, ora=20.0)
    assert v.bordo_stato == "ascolto"
    assert v.isola is not None and v.isola.icona == "conferma" and v.isola.testo == "Conferma richiesta"

    # Errore batte mic_off e avviso; esteso < 5s, compatto >= 5s
    v_ext = scegli_vista(AgentPhase.IDLE, conds, False, "", 0.0, 0.0, False, 0.0, False, ora=22.0)
    assert v_ext.isola.modo == "estesa" and "Quota Gemini finita" in v_ext.isola.testo
    v_cmp = scegli_vista(AgentPhase.IDLE, conds, False, "", 0.0, 0.0, False, 0.0, False, ora=23.1)
    assert v_cmp.isola.modo == "compatta"

    # mic_off batte avviso; esteso < 3s, compatto >= 3s
    conds_mo = [_c("mic_off", "info", "Microfono spento", 10.0), _c("live_rete", "avviso", "Senza rete", 10.0)]
    v_mo1 = scegli_vista(AgentPhase.IDLE, conds_mo, False, "", 0.0, 0.0, False, 0.0, False, ora=12.0)
    assert v_mo1.isola.icona == "mic_off" and v_mo1.isola.modo == "estesa"
    v_mo2 = scegli_vista(AgentPhase.IDLE, conds_mo, False, "", 0.0, 0.0, False, 0.0, False, ora=13.5)
    assert v_mo2.isola.icona == "mic_off" and v_mo2.isola.modo == "compatta"

    # Avviso batte sottotitolo; compatto >= 5s
    v_av = scegli_vista(
        AgentPhase.SPEAKING, [_c("aec_spento", "avviso", "AEC spento", 10.0)],
        False, "Parlo", 11.0, 0.0, False, 0.2, False, ora=15.5,
    )
    assert v_av.isola.modo == "compatta" and v_av.isola.colore == disegno.COLORI_DEFAULT["avviso"]


def test_scegli_vista_sottotitoli_fullscreen_e_bordo():
    # Sottotitolo resta visibile durante SPEAKING lungo anche con sottotitolo_ts vecchio
    v_sp = scegli_vista(AgentPhase.SPEAKING, [], False, "Risposta lunga", 10.0, 0.0, False, 0.2, False, ora=25.0)
    assert v_sp.isola is not None and v_sp.isola.testo == "Risposta lunga"

    # Dopo SPEAKING resta visibile fino a 2s da max(fine_parla_ts, sottotitolo_ts)
    v_ok = scegli_vista(AgentPhase.IDLE, [], False, "Risposta", 10.0, 20.0, False, 0.0, False, ora=21.9)
    assert v_ok.isola is not None
    v_scad = scegli_vista(AgentPhase.IDLE, [], False, "Risposta", 10.0, 20.0, False, 0.0, False, ora=22.1)
    assert v_scad.isola is None

    # Fullscreen nasconde sottotitoli ma lascia bordo ed errori
    v_fs = scegli_vista(AgentPhase.SPEAKING, [], False, "Risposta", 20.0, 0.0, False, 0.2, True, ora=20.5)
    assert v_fs.bordo_stato == "parla" and v_fs.isola is None
    v_fs_err = scegli_vista(
        AgentPhase.SPEAKING, [_c("live_rete", "avviso", "Senza rete", 20.0)],
        False, "Risposta", 20.0, 0.0, False, 0.2, True, ora=21.0,
    )
    assert v_fs_err.isola is not None

    # mic_assente spegne il bordo anche se phase != IDLE
    v_ma = scegli_vista(
        AgentPhase.LISTENING, [_c("mic_assente", "errore", "Microfono assente", 10.0)],
        False, "", 0.0, 0.0, False, 0.0, False, ora=11.0,
    )
    assert v_ma.bordo_stato == "spento"

    # tool_in_corso + tts_level ~ 0 durante SPEAKING -> bordo "pensa"
    v_tool = scegli_vista(AgentPhase.SPEAKING, [], False, "", 0.0, 0.0, True, 0.0, False, ora=10.0)
    assert v_tool.bordo_stato == "pensa"
    v_tool_voce = scegli_vista(AgentPhase.SPEAKING, [], False, "", 0.0, 0.0, True, 0.2, False, ora=10.0)
    assert v_tool_voce.bordo_stato == "parla"

    # isola_in_ascolto opzionale
    v_asc = scegli_vista(
        AgentPhase.LISTENING, [], False, "", 0.0, 0.0, False, 0.0, False, ora=10.0,
        testo_utente="apri il browser", isola_in_ascolto=True,
    )
    assert v_asc.isola is not None and v_asc.isola.testo == "apri il browser"


def test_condizioni_thread_safe():
    state.segnala("live_rete", "Senza rete", "avviso")
    t0 = dict(state.condizioni)["live_rete"][2]
    time.sleep(0.01)
    # Segnalazione identica preserva da_quando originale
    state.segnala("live_rete", "Senza rete", "avviso")
    assert dict(state.condizioni)["live_rete"][2] == t0

    errors = []

    def _worker(idx: int):
        try:
            for i in range(40):
                cod = f"c_{idx % 3}_{i % 2}"
                state.segnala(cod, f"Testo {i % 2}", "avviso")
                state.condizioni_attive()
                if i % 3 == 0:
                    state.risolvi(cod)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(k,)) for k in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    state.pulisci_condizioni()
    assert state.condizioni_attive() == []


def test_disegno_invarianti_e_bordi_lisci():
    for st in ("spento", "ascolto", "parla"):
        img = disegno.bordo(st, 0.4, 0.5, 640, 1.0)
        assert img.shape == (14, 640, 4) and img.dtype == np.uint8
        assert np.all(img[:, :, :3] <= img[:, :, 3:4])

    for var in ("A", "B", "C"):
        b1 = disegno.bordo("pensa", 0.5, 0.0, 640, 1.5, variante_pensa=var)
        b2 = disegno.bordo("pensa", 0.5, 0.0, 640, 1.5, variante_pensa=var)
        assert b1.shape == (21, 640, 4) and b1.dtype == np.uint8
        assert np.all(b1[:, :, :3] <= b1[:, :, 3:4])
        assert np.array_equal(b1, b2)

    for vista in (
        disegno.VistaIsola("compatta", "pensa", "#4FC3FF"),
        disegno.VistaIsola("estesa", "parla", "#3D7BFF", "Ciao Socio"),
        disegno.VistaIsola("estesa", "mic_off", "#FF3B30", "Microfono spento"),
        disegno.VistaIsola("estesa", "conferma", "#FFB300", "Conferma richiesta"),
    ):
        im1 = disegno.isola(vista, 0.25, 0.6, 1.0)
        im2 = disegno.isola(vista, 0.25, 0.6, 1.0)
        assert im1.dtype == np.uint8 and im1.ndim == 3 and im1.shape[2] == 4
        assert np.all(im1[:, :, :3] <= im1[:, :, 3:4])
        assert np.array_equal(im1, im2)
        alpha = im1[:, :, 3]
        assert np.any((alpha >= 10) & (alpha <= 245))


def test_solo_audio_aggiorna_sottotitolo_e_azzera_al_turno_nuovo():
    pcm1 = np.array([10, 20], dtype=np.int16)
    pcm2 = np.array([30, 40], dtype=np.int16)

    ev1 = (x for x in [("testo", "Ciao "), ("audio", pcm1), ("testo", "Giacomo."), ("audio", pcm2)])
    out1 = list(live.solo_audio(ev1))
    assert len(out1) == 2 and np.array_equal(out1[0], pcm1) and np.array_equal(out1[1], pcm2)
    assert state.sottotitolo == "Ciao Giacomo."
    assert state.sottotitolo_ts > 0.0

    # Nuovo turno senza testo ancora arrivato: sottotitolo precedente resta visibile finche' non arriva il primo testo
    ev2 = (x for x in [("audio", pcm1), ("testo", "Nuova risposta.")])
    gen2 = live.solo_audio(ev2)
    assert np.array_equal(next(gen2), pcm1)
    assert state.sottotitolo == "Ciao Giacomo."
    assert list(gen2) == []
    assert state.sottotitolo == "Nuova risposta."


def test_run_interaction_cycle_thinking_solo_su_parlato(monkeypatch):
    fasi = []
    monkeypatch.setattr(orchestrator.tts, "wait_idle", lambda timeout=0.5: None)
    monkeypatch.setattr(orchestrator.tts, "drain_pending", lambda: None)
    monkeypatch.setattr(orchestrator.tts, "say", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator.earcon, "play", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator.live, "prepara", lambda: None)
    monkeypatch.setattr(orchestrator.live, "disponibile", lambda: True)

    # Caso 1: parlato rilevato -> THINKING prima del primo audio -> SPEAKING
    def fake_vad_parlato(**kwargs):
        kwargs["on_chunk"](np.zeros(160, dtype=np.int16))
        return True

    def fake_avvia_stream(_q):
        fasi.append(state.phase)
        return iter([("audio", np.zeros(160, dtype=np.int16))])

    monkeypatch.setattr(orchestrator.vad, "stream_utterance_with_vad", fake_vad_parlato)
    monkeypatch.setattr(orchestrator.live, "avvia_stream", fake_avvia_stream)
    orchestrator.run_interaction_cycle(bip=False)
    assert fasi == [AgentPhase.THINKING]

    # Caso 2: silenzio (spoke_flag=False) -> nessun THINKING
    fasi.clear()
    monkeypatch.setattr(orchestrator.vad, "stream_utterance_with_vad", lambda **kw: False)
    monkeypatch.setattr(orchestrator.live, "avvia_stream", lambda _q: (_ for _ in ()).throw(live.LiveGiu("nessun audio")))
    orchestrator.run_interaction_cycle(bip=False)
    assert AgentPhase.THINKING not in fasi and state.phase == AgentPhase.IDLE

    # Caso 3: interruzione (stop_event) -> nessun THINKING
    def fake_vad_stop(**kwargs):
        state.stop_event.set()
        return True

    fasi.clear()
    monkeypatch.setattr(orchestrator.vad, "stream_utterance_with_vad", fake_vad_stop)
    monkeypatch.setattr(orchestrator.live, "avvia_stream", lambda _q: (fasi.append(state.phase), iter([]))[1])
    orchestrator.run_interaction_cycle(bip=False)
    assert AgentPhase.THINKING not in fasi


def test_turno_tool_in_corso_senza_toccare_phase(monkeypatch, FakeLiveSession, live_msg):
    class FakeToolSess(FakeLiveSession):
        async def receive(self):
            if not self.iniziato:
                self.iniziato = True
                yield live_msg(calls=[SimpleNamespace(id="c1", name="orologio", args={})])
                yield live_msg(turn_complete=True)
            await self.risposto.wait()
            yield live_msg(
                model_turn=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x00" * 40))]),
                turn_complete=True,
            )

    sess = FakeToolSess()
    stati_durante_tool = []

    def fake_esegui(_tc):
        stati_durante_tool.append((state.tool_in_corso, state.phase))
        return {"status": "ok", "retryable": False, "result": "12:00"}

    monkeypatch.setattr(live, "_sessione", sess)
    monkeypatch.setattr(live, "_turno_lock", None)
    monkeypatch.setattr(live, "_esegui_tool", fake_esegui)
    monkeypatch.setattr(live, "_battuta", lambda _n: None)

    state.phase = AgentPhase.SPEAKING
    q = queue.Queue()
    asyncio.run(asyncio.wait_for(live._turno(q, testo="che ore sono"), 5))
    assert stati_durante_tool == [(True, AgentPhase.SPEAKING)]
    assert state.tool_in_corso is False
    assert state.phase == AgentPhase.SPEAKING


def test_wakeword_mancante_segnala_condizione(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WAKEWORD_ENABLED", True)
    det = WakeWordDetector(model_path=str(tmp_path / "missing.onnx"), models_dir=str(tmp_path))
    assert det.available is False
    attive = {c: (lv, txt) for c, lv, txt, _, _ in state.condizioni_attive()}
    assert "wakeword_ko" in attive and attive["wakeword_ko"][0] == "avviso"


def test_status_ui_ciclo_vita_overlay(monkeypatch):
    from uno.ui.status_ui import StatusUI

    ui = StatusUI(on_quit=lambda: None, avvia_tray=False)
    try:
        state.phase = AgentPhase.LISTENING
        state.mic_level = 0.4
        ui._tick()
        assert ui._ov_bordo._visibile is True

        state.phase = AgentPhase.SPEAKING
        state.sottotitolo = "Prova sottotitolo"
        state.sottotitolo_ts = time.monotonic()
        ui._tick()
        assert ui._ov_isola._visibile is True

        chiamato = []
        ui.esegui_su_ui(lambda: chiamato.append(True))
        ui._tick()
        assert chiamato == [True]
    finally:
        ui.request_quit()
        ui._tick()
        assert ui._ov_bordo.hwnd is None and ui._ov_isola.hwnd is None


def test_tray_toggle_mic_tooltip_e_icone(monkeypatch):
    from uno.core.events import Priority
    from uno.ui import tray

    emessi = []
    fake_bus = SimpleNamespace(emit_threadsafe=lambda prio, kind, source="": emessi.append((prio, kind, source)))
    monkeypatch.setattr(state, "event_bus", fake_bus)
    tray._toggle_mic()
    assert emessi == [(Priority.USER_VOICE, "mic_toggle", "tray")]

    monkeypatch.setattr(state, "event_bus", None)
    state.mic_off = False
    tray._toggle_mic()
    assert state.mic_off is True

    # Priorita' chiave icona e dimensioni 32x32 RGBA
    assert tray.chiave_icona(True, True, False, []) == "mic_off"
    assert tray.chiave_icona(True, False, False, [_c("live_quota", "errore", "Quota")]) == "errore"
    assert tray.chiave_icona(True, False, False, [_c("live_rete", "avviso", "Rete")]) == "muto"
    assert tray.chiave_icona(False, False, False, [_c("live_rete", "avviso", "Rete")]) == "avviso"
    assert tray.chiave_icona(False, False, False, []) == "riposo"
    for k in ("riposo", "muto", "mic_off", "errore", "avviso"):
        im = tray.disegna_icona_tray(k)
        assert im.size == (32, 32) and im.mode == "RGBA"

    # Tooltip con condizione + troncamento <= 120 caratteri
    tip = tray.componi_tooltip(AgentPhase.IDLE, False, False, False, [_c("live_quota", "errore", "Quota Gemini finita", ora_testo="14:32")])
    assert tip == "UNO · Quota Gemini finita (14:32)"
    tip_lungo = tray.componi_tooltip(
        AgentPhase.IDLE, True, True, True,
        [_c(f"c{i}", "avviso", "Descrizione condizione molto lunga " * 2, ora_testo="12:00") for i in range(4)],
    )
    assert len(tip_lungo) <= 120 and tip_lungo.endswith("…")


def test_nessun_riferimento_set_status_in_uno():
    root = Path(__file__).resolve().parent.parent / "uno"
    vietati = ("set_status", "poll_status", "UI_COLOR_", "UI_SIZE", "UI_PULSE_GAIN")
    trovati = []
    for py in root.rglob("*.py"):
        txt = py.read_text(encoding="utf-8", errors="ignore")
        if any(tok in txt for tok in vietati):
            trovati.append(str(py))
    assert trovati == []
