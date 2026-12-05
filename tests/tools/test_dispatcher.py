"""Test offline per uno.tools.dispatcher."""
import pytest

from uno import config
from uno.core import state
from uno.tools import dispatcher


@pytest.mark.parametrize(
    ("raw_args", "expected"),
    [
        ('{"expression": "2+2"}', {"expression": "2+2"}),
        ("", {}),
        ("   ", {}),
        ("{json rotto", {}),
        ({"a": 1}, {"a": 1}),
        (None, {}),
        (42, {}),
    ],
)
def test_parse_tool_args(raw_args, expected):
    assert dispatcher.parse_tool_args(raw_args) == expected


def test_esegui_tool_unknown_tool_returns_friendly_message():
    res = dispatcher.esegui_tool_strutturato({"function": {"name": "non_esiste", "arguments": "{}"}})["result"]
    assert "non_esiste" in res and "sconosciuto" in res


def test_esegui_tool_catches_tool_exception_without_crashing(monkeypatch):
    def boom(**_kw):
        raise RuntimeError("esplosione controllata")

    monkeypatch.setitem(dispatcher.AVAILABLE_TOOLS, "boom_test", boom)
    res = dispatcher.esegui_tool_strutturato({"function": {"name": "boom_test", "arguments": "{}"}})["result"]
    assert res == "Errore in boom_test: esplosione controllata"


def test_esegui_tool_truncates_output_to_limit(monkeypatch):
    monkeypatch.setattr(config, "MAX_TOOL_OUTPUT_CHARS", 20)
    monkeypatch.setitem(dispatcher.AVAILABLE_TOOLS, "lungo_test", lambda: "x" * 100)
    res = dispatcher.esegui_tool_strutturato({"function": {"name": "lungo_test", "arguments": "{}"}})["result"]
    assert len(res) == 20


def test_esegui_tool_taint_gated_requires_confirmation_only_for_risky_tools(monkeypatch):
    chiedi_calls = []
    monkeypatch.setattr(
        dispatcher,
        "_chiedi",
        lambda desc, fn, **_kw: chiedi_calls.append(desc) or "IN ATTESA DI CONFERMA",
    )
    monkeypatch.setitem(dispatcher.AVAILABLE_TOOLS, "open_app", lambda app="": f"aperto {app}")

    state.turno_tainted = True

    # Tool taint-gated: passa da _chiedi.
    res_app = dispatcher.esegui_tool_strutturato(
        {"function": {"name": "open_app", "arguments": '{"app": "notepad"}'}}
    )["result"]
    assert res_app == "IN ATTESA DI CONFERMA"
    assert len(chiedi_calls) == 1 and "notepad" in chiedi_calls[0]

    # Tool sicuro (calculate): eseguito direttamente senza _chiedi.
    res_calc = dispatcher.esegui_tool_strutturato(
        {"function": {"name": "calculate", "arguments": '{"expression": "2+3"}'}}
    )["result"]
    assert res_calc == "Risultato: 5"
    assert len(chiedi_calls) == 1

    # Tool memoria su turno tainted: passa da _chiedi.
    res_mem = dispatcher.esegui_tool_strutturato(
        {"function": {"name": "memoria", "arguments": '{"azione": "ricorda", "fatto": "test"}'}}
    )["result"]
    assert res_mem == "IN ATTESA DI CONFERMA"
    assert len(chiedi_calls) == 2 and "ricordare" in chiedi_calls[1]
