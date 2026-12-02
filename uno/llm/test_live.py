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

    # Configurazione Live: tutti i tool di UNO + pensaci_bene, ragionamento solo sui modelli che lo hanno.
    cfg = live._config()
    nomi = [f["name"] for f in cfg["tools"][0]["function_declarations"]]
    assert "pensaci_bene" in nomi and "get_weather" in nomi and "file" in nomi, nomi
    assert ("thinking_config" in cfg) == ("extended-thinking" in config.LIVE_MODEL)
    with patch.object(config, "GEMINI_API_KEY", None):
        assert not live.disponibile()
    with patch.object(config, "GEMINI_API_KEY", "x"):
        assert live.disponibile()
    print("ok")


if __name__ == "__main__":
    demo()
