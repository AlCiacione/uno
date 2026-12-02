"""Self-check offline del motore Live (nessuna rete): `python -m uno.llm.test_live`."""
import logging
import os
import tempfile
from unittest.mock import patch

os.environ.setdefault("GROQ_API_KEY", "test-offline")
logging.disable(logging.CRITICAL)

from uno import config  # noqa: E402
from uno.llm import live, pensa  # noqa: E402


def demo():
    # pensaci_bene: DeepSeek 4.1 Flash finche' c'e' tetto, poi Hydrogen, poi un messaggio onesto.
    tmp = os.path.join(tempfile.mkdtemp(), "pensaci_bene.json")
    chiamate = []
    with patch.object(pensa, "_CONTATORE", tmp), \
            patch.object(config, "GEMINI_API_KEY", "x"), patch.object(config, "DEEPSEEK_API_KEY", "x"), \
            patch.object(config, "PENSA_DEEPSEEK_MAX_GIORNO", 2), patch.object(config, "PENSA_MAX_GIORNO", 1), \
            patch.object(pensa, "_deepseek", lambda d: chiamate.append("d") or "da deepseek"), \
            patch.object(pensa, "_hydrogen", lambda d: chiamate.append("h") or "da hydrogen"):
        assert pensa.pensaci_bene("").startswith("Errore")
        assert [pensa.pensaci_bene("q") for _ in range(4)] == ["da deepseek", "da deepseek", "da hydrogen",
                                                             pensa.pensaci_bene("q")]
        assert chiamate == ["d", "d", "h"], chiamate  # Hydrogen contato solo quando serve davvero
        assert "non disponibile" in pensa.pensaci_bene("q")

    # DeepSeek che fallisce: ripiega su Hydrogen nello stesso turno.
    tmp = os.path.join(tempfile.mkdtemp(), "pensaci_bene.json")

    def rotto(_d):
        raise RuntimeError("503")
    with patch.object(pensa, "_CONTATORE", tmp), \
            patch.object(config, "GEMINI_API_KEY", "x"), patch.object(config, "DEEPSEEK_API_KEY", "x"), \
            patch.object(pensa, "_deepseek", rotto), patch.object(pensa, "_hydrogen", lambda d: "da hydrogen"):
        assert pensa.pensaci_bene("q") == "da hydrogen"

    # Configurazione Live: tutti i tool di UNO + pensaci_bene, NON_BLOCKING, session_resumption e history_config.
    cfg = live._config(None)
    decls = cfg["tools"][0]["function_declarations"]
    nomi = [f["name"] for f in decls]
    assert "pensaci_bene" in nomi and "get_weather" in nomi and "file" in nomi, nomi
    assert all(f.get("behavior") == "NON_BLOCKING" for f in decls), decls
    assert cfg.get("session_resumption") == {}
    assert cfg.get("history_config") == {"initial_history_in_client_content": True}
    assert ("thinking_config" in cfg) == ("extended-thinking" in config.LIVE_MODEL)

    cfg_res = live._config("hdl-123")
    assert cfg_res.get("session_resumption") == {"handle": "hdl-123"}
    assert "history_config" not in cfg_res

    with patch.object(config, "GEMINI_API_KEY", None):
        assert not live.disponibile()
    with patch.object(config, "GEMINI_API_KEY", "x"):
        assert live.disponibile()

    # Schermo diretto in Live: invia JPEG senza chiamare DeepSeek e imposta turno_tainted.
    from uno.core import state
    from uno.tools import tools
    inviati = []
    state.turno_tainted = False
    with patch.object(tools, "_cattura_schermo", lambda: b"jpeg-bytes"), \
            patch.object(live, "sessione_attiva", lambda: True), \
            patch.object(live, "invia_immagine", lambda data: inviati.append(data) or True):
        ris = tools._schermo("che c'è?")
    assert inviati == [b"jpeg-bytes"] and state.turno_tainted is True and "LIVE" in ris
    print("ok")


if __name__ == "__main__":
    demo()
