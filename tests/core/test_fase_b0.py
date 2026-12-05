"""Test per la Fase B0: metriche.jsonl, costi/tetti, classifica_errore, AEC e calibra_aec."""
import asyncio
import json
import logging
import queue
import socket
import time
from types import SimpleNamespace

import numpy as np
import pytest

from uno import config, costi, metriche
from uno.audio import calibra_aec
from uno.audio.aec import WebRTCAEC
from uno.core import orchestrator, state
from uno.llm import live


# ---------------------------------------------------------------------------
# G1: costi e tetti giornalieri
# ---------------------------------------------------------------------------
def test_costi_conta_caps_80pct_warning_and_day_rollover(monkeypatch):
    monkeypatch.setattr(config, "TETTI_GIORNO", {"tavily": 5, "live_tokens": 100})
    warns = []

    # 1..3 sotto l'80% (4)
    for _ in range(3):
        assert costi.conta("tavily", giorno="2026-12-05", on_warn=lambda v, p: warns.append((v, p))) is True
    assert warns == []

    # 4 = 80%: un solo avviso
    assert costi.conta("tavily", giorno="2026-12-05", on_warn=lambda v, p: warns.append((v, p))) is True
    assert warns == [("tavily", 80)]

    # 5 = 100% ancora consentita la quinta chiamata, poi la sesta e' bloccata (avviso non ripetuto)
    assert costi.conta("tavily", giorno="2026-12-05", on_warn=lambda v, p: warns.append((v, p))) is True
    assert costi.conta("tavily", giorno="2026-12-05", on_warn=lambda v, p: warns.append((v, p))) is False
    assert warns == [("tavily", 80)]

    # Cambio giorno: riparte da zero
    assert costi.conta("tavily", giorno="2026-12-06") is True
    storico = costi.leggi_consumi(giorni=30)
    assert storico["2026-12-05"]["tavily"] == 5
    assert storico["2026-12-06"]["tavily"] == 1


# ---------------------------------------------------------------------------
# B1: metriche.jsonl riepilogo e --costi
# ---------------------------------------------------------------------------
def test_metriche_riepilogo_and_cli(tmp_path, monkeypatch, capsys):
    mfile = tmp_path / "metriche.jsonl"
    now = time.time()
    righe = [
        {"t": now, "tipo": "turno", "fine_parlato_a_primo_audio": 0.4, "tool": []},
        {"t": now, "tipo": "turno", "fine_parlato_a_primo_audio": 1.2, "tool": []},
        {"t": now, "tipo": "turno", "fine_parlato_a_primo_audio": 2.5, "tool": ["search_web"]},
        {"t": now, "tipo": "barge_in", "vero": True},
        {"t": now, "tipo": "barge_in", "vero": False},
        {"t": now, "tipo": "wakeword", "seguito_da_parlato": True},
        {"t": now, "tipo": "wakeword", "seguito_da_parlato": False},
        {"t": now, "tipo": "aec_errore", "op": "capture"},
        {"t": now, "tipo": "annuncio", "fonte": "promemoria", "consegna": "voce"},
        {"t": now, "tipo": "annuncio", "fonte": "download", "consegna": "coda"},
        {"t": now, "tipo": "annuncio", "fonte": "chat", "scaduto": True},
        {"t": now, "tipo": "live_sessione", "durata": 12.0, "token_totali": 1500},
    ]
    mfile.write_text("\n".join(json.dumps(r) for r in righe) + "\n{riga rotta\n", encoding="utf-8")

    ev = metriche.carica_eventi(str(mfile))
    rep = metriche.riepilogo(ev)
    assert rep["turni"] == 3
    assert rep["latenza_senza_tool_p50"] == 0.4
    assert rep["latenza_senza_tool_p95"] == 1.2
    assert rep["latenza_con_tool_p50"] == 2.5
    assert rep["barge_in_tot"] == 2 and rep["barge_in_veri"] == 1 and rep["barge_in_falsi"] == 1
    assert rep["wakeword_tot"] == 2 and rep["wakeword_vere"] == 1
    assert rep["aec_errori"] == 1
    assert rep["annunci"]["promemoria"]["detti"] == 1
    assert rep["annunci"]["download"]["rimandati"] == 1
    assert rep["annunci"]["chat"]["scaduti"] == 1
    assert rep["live_token_totali"] == 1500

    monkeypatch.setattr(config, "LOG_FILE_METRICHE", str(mfile))
    assert metriche.main([]) == 0
    out = capsys.readouterr().out
    assert "Turni: 3" in out and "token totali=1500" in out

    costi.conta("tavily", 2)
    assert metriche.main(["--costi"]) == 0
    out_c = capsys.readouterr().out
    assert "tavily=2" in out_c


# ---------------------------------------------------------------------------
# B1 AEC: logging errore esplicito, auto-disabilitazione >10%, reset()
# ---------------------------------------------------------------------------
def test_aec_error_logging_auto_disable_and_reset(caplog):
    aec_inst = WebRTCAEC(enabled=False)

    class BrokenAPM:
        def process_reverse_stream(self, _f):
            raise RuntimeError("boom reverse")
        def set_stream_delay_ms(self, _d):
            pass
        def process_stream(self, _f):
            raise ValueError("boom capture")

    class FakeRTC:
        AudioFrame = staticmethod(lambda **kw: SimpleNamespace(**kw))
        @staticmethod
        def AudioProcessingModule(**_kw):
            return BrokenAPM()

    aec_inst._rtc = FakeRTC()
    aec_inst._apm = BrokenAPM()
    aec_inst.enabled = True

    frame = np.zeros(160, dtype=np.int16)
    with caplog.at_level(logging.WARNING, logger="uno.full"):
        for i in range(25):
            if i == 24:
                aec_inst._win_start -= 11.0  # simula fine finestra 10 s
            out = aec_inst.process_capture_16k(frame)
            assert np.array_equal(out, frame)

    assert aec_inst.enabled is False
    msgs = "\n".join(r.getMessage() for r in caplog.records)
    assert "ValueError" in msgs and "boom capture" in msgs
    assert "AEC disattivato" in msgs

    assert aec_inst.reset() is True
    assert aec_inst.enabled is True
    assert aec_inst._err_count == 0


# ---------------------------------------------------------------------------
# B1 calibra_aec: calcola_blocco_vad produce esatti 512 campioni float32
# ---------------------------------------------------------------------------
def test_calibra_aec_calcola_blocco_vad():
    frames = [np.ones(160, dtype=np.int16) * i for i in range(1, 4)]
    assert calibra_aec.calcola_blocco_vad(frames) is None
    frames.append(np.ones(160, dtype=np.int16) * 4)
    blk = calibra_aec.calcola_blocco_vad(frames)
    assert blk is not None and len(blk) == 512 and blk.dtype == np.float32


# ---------------------------------------------------------------------------
# G2 + G1 Live: classifica_errore, retry gating e usage_metadata
# ---------------------------------------------------------------------------
def _exc(**kw):
    class _E(Exception):
        def __init__(self):
            super().__init__(kw.get("msg", ""))
            for k, v in kw.items():
                setattr(self, k, v)
    return _E()


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (socket.gaierror("getaddrinfo failed"), "rete"),
        (ConnectionError("reset by peer"), "rete"),
        (TimeoutError("timed out"), "rete"),
        (_exc(status_code=401, msg="Unauthorized"), "chiave"),
        (_exc(msg="1008 policy violation"), "chiave"),
        (RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"), "quota"),
        (_exc(code=1011, msg="internal"), "server"),
        (RuntimeError("503 Service Unavailable"), "server"),
        (RuntimeError("errore sconosciuto strano"), "altro"),
    ],
)
def test_g2_classifica_errore_and_wrapped_cause(exc, expected):
    assert live.classifica_errore(exc) == expected
    wrapped = live.LiveGiu("fallito")
    wrapped.__cause__ = exc
    assert live.classifica_errore(wrapped) == expected


def test_g2_orchestrator_stops_retry_on_quota_and_retries_on_network(monkeypatch):
    said = []
    monkeypatch.setattr("uno.core.orchestrator.tts.say", said.append)
    monkeypatch.setattr("uno.core.orchestrator.tts.wait_idle", lambda timeout=0.5: True)
    monkeypatch.setattr("uno.core.orchestrator.tts.drain_pending", lambda: None)
    monkeypatch.setattr("uno.core.orchestrator.earcon.play", lambda _n: None)
    monkeypatch.setattr("uno.core.orchestrator.live.prepara", lambda: None)
    monkeypatch.setattr("uno.core.orchestrator.vad.stream_utterance_with_vad", lambda **_kw: True)
    monkeypatch.setattr(state.tts_queue, "put", lambda item, **_kw: item[2].set() if item[2] is not None else None)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")

    def raise_net(_cq):
        err = live.LiveGiu("offline")
        err.tipo = "rete"
        raise err

    monkeypatch.setattr("uno.core.orchestrator.live.avvia_stream", raise_net)
    assert orchestrator.run_interaction_cycle(bip=False) is True
    assert said[-1] == "Sono senza rete."

    def raise_quota(_cq):
        live._quota_fino_a = time.monotonic() + 600
        err = live.LiveGiu("429")
        err.tipo = "quota"
        raise err

    monkeypatch.setattr("uno.core.orchestrator.live.avvia_stream", raise_quota)
    assert orchestrator.run_interaction_cycle(bip=False) is False
    assert said[-1] == "Ho finito la quota di Gemini per ora."


def test_g1_live_turno_counts_usage_metadata_tokens(monkeypatch):
    monkeypatch.setattr(live, "_battuta", lambda _n: None)
    monkeypatch.setattr(live, "_turno_lock", None)

    def msg(**kw):
        sc_fields = dict(input_transcription=None, output_transcription=None, model_turn=None,
                         turn_complete=kw.get("turn_complete", False), interaction_status=None)
        return SimpleNamespace(
            tool_call=None,
            tool_call_cancellation=None,
            session_resumption_update=None,
            go_away=None,
            usage_metadata=kw.get("usage_metadata"),
            server_content=SimpleNamespace(**sc_fields),
        )

    class FakeSess:
        async def send_client_content(self, **_):
            pass

        async def receive(self):
            yield msg(usage_metadata=SimpleNamespace(total_token_count=320))
            yield msg(turn_complete=True, usage_metadata=SimpleNamespace(total_token_count=450))

    monkeypatch.setattr(live, "_sessione", FakeSess())
    q = queue.Queue()
    asyncio.run(asyncio.wait_for(live._turno(q, testo="ciao"), 5))
    storico = costi.leggi_consumi(giorni=1)
    assert sum(v.get("live_tokens", 0) for v in storico.values()) == 450
