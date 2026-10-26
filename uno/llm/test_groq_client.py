"""Self-check offline del retry sugli errori a meta' stream (nessuna rete).

`python -m uno.llm.test_groq_client` dalla root del progetto.
"""
import os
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

    print("ok")


if __name__ == "__main__":
    demo()
