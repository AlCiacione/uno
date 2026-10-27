"""Self-check offline del retry sugli errori a meta' stream (nessuna rete).

`python -m uno.llm.test_groq_client` dalla root del progetto.
"""
import os
import time
import types
from unittest.mock import patch

os.environ.setdefault("GROQ_API_KEY", "test-offline")

import httpx2
from openai import APIError

import uno.llm.groq_client as gc

gc.logger.disabled = True  # ponytail: niente warning di retry nei log reali


def _parse_error():
    """L'errore harmony di gpt-oss-120b su Groq, che arriva a meta' stream."""
    return APIError("Parsing failed. The model generated output that could not be parsed.",
                    httpx2.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
                    body=None)


def _chunk(text):
    delta = types.SimpleNamespace(content=text, tool_calls=None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta)])


def _fake_stream(chunks, boom_at):
    """Genera i chunk e poi solleva l'errore di parsing all'indice 'boom_at'."""
    def gen():
        for i, chunk in enumerate(chunks):
            yield chunk
            if i == boom_at:
                raise _parse_error()
    return gen()


def _run(fake_create):
    with patch.object(gc, "_create_completion", fake_create):
        return list(gc._stream_and_speak(object(), "m", {}, use_tools=True))


def demo():
    calls = []

    def first_fails(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return _fake_stream([_chunk("Ciao")], boom_at=0)  # niente ancora flush-ato
        return _fake_stream([_chunk("Questa e' la risposta completa.")], boom_at=None)

    out = _run(first_fails)
    assert len(calls) == 2, calls  # ha ritentato una volta
    assert calls[0]["tools"] is not None, "prima chiamata con tool"
    assert calls[1]["tools"] is None, "il retry deve disattivare i tool"
    assert any("risposta" in s for s in out), out

    # Se l'audio e' gia' uscito, NON si ritenta (si duplicherebbe): l'errore risale.
    calls.clear()

    def fails_after_speaking(**kwargs):
        calls.append(kwargs)
        # punto seguito da spazio = flush a meta' stream, audio gia' emesso
        return _fake_stream([_chunk("Questa frase viene detta per intero. E poi")], boom_at=0)

    try:
        _run(fails_after_speaking)
    except APIError:
        pass
    else:
        raise AssertionError("dopo aver parlato l'errore deve risalire, non ritentare")
    assert len(calls) == 1, "niente retry dopo aver emesso audio"

    _demo_riserva()
    _demo_deepseek_giu()
    print("ok")


def _demo_deepseek_giu():
    """DeepSeek senza credito (402) o in timeout: la richiesta va a Groq."""
    def client(fn):
        return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=fn)))

    def rifiuta(**k):
        raise APIError("Insufficient Balance", httpx2.Request("POST", "https://api.deepseek.com"), body=None)

    usati = []
    groq = client(lambda **k: usati.append(k["model"]) or "risposta groq")
    deepseek = client(rifiuta)
    with patch.object(gc.providers, "groq", groq), patch.object(gc.providers, "deepseek", deepseek):
        assert gc._create_completion(client=deepseek, extra_body={}, model="deepseek-flash", messages=[]) == "risposta groq"
        assert usati == [gc.config.GROQ_MODEL], usati
        # Senza DeepSeek configurato, il provider scelto e' Groq anche se LLM_PROVIDER dice deepseek.
        with patch.object(gc.providers, "deepseek", None), patch.object(gc.config, "LLM_PROVIDER", "deepseek"):
            assert gc._select_provider("ciao")[0] is groq


class _Lento:
    """Stream finto: attende 'ritardo' prima del primo chunk; registra la close()."""

    def __init__(self, testo, ritardo=0.0, errore=False):
        self.testo, self.ritardo, self.errore, self.chiuso = testo, ritardo, errore, False

    def __iter__(self):
        yield types.SimpleNamespace(choices=[types.SimpleNamespace(
            delta=types.SimpleNamespace(content=None, tool_calls=None))])  # solo 'role': non decide
        time.sleep(self.ritardo)
        if self.errore:
            raise _parse_error()
        if not self.chiuso:
            yield _chunk(self.testo)

    def close(self):
        self.chiuso = True


def _demo_riserva():
    """Gara principale/riserva con LLM_RISERVA_DOPO a 0,1 s."""
    def gara(p, r):
        out = list(gc._stream_con_riserva(lambda: p, lambda: r))
        return "".join(c.choices[0].delta.content or "" for c in out)

    with patch.object(gc.config, "LLM_RISERVA_DOPO", 0.1):
        p, r = _Lento("principale"), _Lento("riserva")
        assert gara(p, r) == "principale"            # risponde subito: la riserva non parte
        p, r = _Lento("principale", ritardo=0.5), _Lento("riserva")
        assert gara(p, r) == "riserva" and p.chiuso  # in coda: vince la riserva, la principale si chiude
        p, r = _Lento("principale", errore=True, ritardo=0.3), _Lento("riserva", ritardo=0.05)
        assert gara(p, r) == "riserva"               # errore della principale assorbito dalla riserva
        p, r = _Lento("p", errore=True, ritardo=0.3), _Lento("r", errore=True, ritardo=0.3)
        try:
            gara(p, r)
        except APIError:
            pass
        else:
            raise AssertionError("se falliscono entrambe l'errore deve risalire")


if __name__ == "__main__":
    demo()
