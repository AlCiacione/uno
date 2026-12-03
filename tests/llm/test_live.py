"""Test offline per uno.llm.live e uno.llm.pensa."""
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
    assert cfg.get("history_config") == {"initial_history_in_client_content": True}
    assert cfg.get("thinking_config") == {"thinking_level": config.LIVE_THINKING}

    cfg_res = live._config("hdl-123")
    assert cfg_res.get("session_resumption") == {"handle": "hdl-123"}
    assert "history_config" not in cfg_res

    monkeypatch.setattr(config, "LIVE_THINKING", None)
    assert "thinking_config" not in live._config(None)
    monkeypatch.setattr(config, "LIVE_THINKING", "")
    assert "thinking_config" not in live._config(None)

    monkeypatch.setattr(config, "LIVE_THINKING", "low")
    monkeypatch.setattr(config, "LIVE_MODEL", "gemini-3.8-live")
    assert "thinking_config" not in live._config(None)


def test_live_disponibile_checks_gemini_api_key(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", None)
    assert not live.disponibile()
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    assert live.disponibile()


def test_schermo_tool_sends_jpeg_to_live_and_taints_turn(monkeypatch):
    inviati = []
    state.turno_tainted = False

    monkeypatch.setattr(tools, "_cattura_schermo", lambda: b"jpeg-bytes")
    monkeypatch.setattr(live, "sessione_attiva", lambda: True)
    monkeypatch.setattr(live, "invia_immagine", lambda data: inviati.append(data) or True)

    ris = tools._schermo("che c'e'?")
    assert inviati == [b"jpeg-bytes"]
    assert state.turno_tainted is True
    assert "LIVE" in ris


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


def test_invia_immagine_without_session_or_empty_returns_false(monkeypatch):
    monkeypatch.setattr(live, "_sessione", None)
    assert live.invia_immagine(b"jpeg") is False

    monkeypatch.setattr(live, "_sessione", object())
    assert live.invia_immagine(b"") is False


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
