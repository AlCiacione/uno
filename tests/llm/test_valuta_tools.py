"""Test offline per uno.valuta_tools: confronto chiamate e coerenza dei casi con gli schemi."""
from uno import valuta_tools as v


def test_casi_coerenti_con_gli_schemi():
    assert v.verifica_casi(v.carica_casi(), v._dichiarazioni()) == []


def test_matcher():
    assert v.valore_ok("timer", "Timer")
    assert v.valore_ok({"contiene": "milano"}, "Milano, IT")
    assert v.valore_ok({"contiene": "git"}, ["git", "status"])
    assert v.valore_ok({"regex": r"^0?8:00$"}, "08:00")
    assert v.valore_ok({"numero": 0.5}, "0,5")
    assert not v.valore_ok({"numero": 0.5}, "trenta secondi")
    assert v.valore_ok({"uno_di": ["a", "b"]}, "B")
    assert v.valore_ok({"assente": True}, None)
    assert not v.valore_ok({"contiene": "x"}, None)


def test_valuta():
    caso = {"atteso": [{"tool": "search_web", "args": {"query": {"contiene": "ps6"}}},
                       {"tool": "search_web", "args": {"query": {"contiene": "xbox"}}}]}
    cw = lambda q: {"tool": "search_web", "args": {"query": q}}  # noqa: E731
    assert v.valuta(caso, [cw("prezzo xbox"), cw("prezzo ps6")]) == (True, "")
    assert v.valuta(caso, [cw("prezzo xbox")]) == (False, "mancano chiamate")
    assert v.valuta(caso, [cw("a"), cw("b")]) == (False, "argomenti sbagliati")
    assert v.valuta({"atteso": []}, []) == (True, "")
    assert v.valuta({"atteso": []}, [cw("x")])[0] is False
    alt = {"atteso": [{"tool": ["wolfram_alpha", "python"]}]}
    assert v.valuta(alt, [{"tool": "python", "args": {}}]) == (True, "")
    assert v.valuta(alt, [{"tool": "calculate", "args": {}}]) == (False, "tool sbagliato")
    assert v.valuta({"atteso": [{"tool": "pc"}]}, [{"tool": "pc", "args": {}}] * 2) == (False, "chiamate in piu'")
