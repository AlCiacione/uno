"""Test dei tool 'file', 'python' e 'conferma' su cartelle temporanee."""
import os

import pytest

from uno import config
from uno.core import state
from uno.tools import file_e_python as fp


def _risponde(testo):
    """Simula un nuovo messaggio di Giacomo (come fa query_llm_stream)."""
    state.turno_utente += 1
    state.testo_utente = testo
    state.turno_tainted = False


def test_file_paths_and_sandbox_crud(sandbox, tmp_path, monkeypatch):
    # Percorsi fuori dalla cartella utente bloccati; relativi = sandbox.
    assert fp.file("leggi", r"C:\Windows\win.ini").startswith("Errore file")
    assert fp._risolvi("a/b.txt") == (os.path.join(os.path.realpath(sandbox), "a", "b.txt"), True)

    # Sandbox: tutto libero, senza conferme.
    assert fp.file("scrivi", "note/a.txt", contenuto="ciao").startswith("Scritto")
    assert fp.file("aggiungi", "note/a.txt", contenuto=" mondo").startswith("Scritto")
    assert fp.file("leggi", "note/a.txt") == "ciao mondo"
    state.turno_tainted = False
    assert "note/" in fp.file("elenca")
    assert "a.txt" in fp.file("cerca", "", testo="A.TX")
    assert fp.file("copia", "note/a.txt", "b.txt").startswith("Copiato")
    assert fp.file("elimina", "b.txt").startswith("Eliminato")
    assert not (sandbox / "b.txt").exists()


def test_file_outside_sandbox_requires_confirmation_and_moves_to_trash(sandbox, tmp_path, monkeypatch):
    fuori = tmp_path / "fuori"
    cestino = tmp_path / "cestino"
    fuori.mkdir()

    monkeypatch.setattr(config, "DA_ELIMINARE_DIR", str(cestino))
    monkeypatch.setattr(fp.os, "startfile", lambda p: None, raising=False)

    f = fuori / "dati.txt"
    f.write_text("segreto", encoding="utf-8")

    assert fp.file("leggi", str(f)).startswith("IN ATTESA DI CONFERMA")
    assert "non ha ancora risposto" in fp.conferma()
    _risponde("no, lascia stare")
    assert "non ha confermato" in fp.conferma()
    assert fp.conferma().startswith("Nessuna operazione")

    fp.file("leggi", str(f))
    _risponde("Sì, vai.")
    assert fp.conferma() == "segreto"

    # Fuori non si elimina mai: si sposta nel cestino da verificare.
    assert fp.file("elimina", str(f)).startswith("IN ATTESA")
    _risponde("ok")
    assert "DA ELIMINARE" in fp.conferma()
    assert not f.exists() and len(list(cestino.iterdir())) == 1


@pytest.mark.slow
def test_python_runner_sandbox_matplotlib_and_restrictions(sandbox, tmp_path, monkeypatch):
    fuori = tmp_path / "fuori"
    fuori.mkdir()

    monkeypatch.setattr(fp.os, "startfile", lambda p: None, raising=False)

    assert fp.python("print(6 * 7)").strip() == "42"
    grafico = "import matplotlib.pyplot as plt\nplt.plot([1, 2, 3])\nplt.savefig('g.png')"
    assert "Aperti sul PC: g.png" in fp.python(grafico)
    assert fp.python("print(1)", librerie=["numpy; rm -rf"]).startswith("Errore")

    # Scrivere fuori: conferma, poi riesecuzione col percorso consentito.
    g = str(fuori / "out.txt").replace("\\", "/")
    assert fp.python(f"open('{g}', 'w').write('x')").startswith("IN ATTESA")
    _risponde("sì")
    fp.conferma()
    assert (fuori / "out.txt").exists()

    # Eliminare fuori e lanciare programmi: vietato anche con conferma.
    # Moduli fuori dal sottoinsieme libero: prima la conferma, poi il runner vieta comunque.
    for codice in (f"import os; os.remove('{g}')", "import subprocess; subprocess.run(['cmd', '/c', 'echo'])"):
        assert fp.python(codice).startswith("IN ATTESA")
        _risponde("sì")
        assert fp.conferma().startswith("Vietato")
    assert (fuori / "out.txt").exists()


def test_python_env_allowlist_hides_api_keys(sandbox, tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    monkeypatch.setenv("UNO_SERVER_TOKEN", "srv_secret")

    captured = {}

    class FakePopen:
        returncode = 0

        def __init__(self, _cmd, **kwargs):
            captured["env"] = kwargs["env"]

        def communicate(self, timeout=None):
            return "ok\n", ""

    monkeypatch.setattr(fp.subprocess, "Popen", FakePopen)
    assert fp.python("print('ok')") == "ok"
    env = captured["env"]
    assert "GEMINI_API_KEY" not in env
    assert "HF_TOKEN" not in env
    assert "UNO_SERVER_TOKEN" not in env
    assert not any(k.upper().endswith(("_KEY", "_TOKEN", "_ID")) for k in env)


def test_python_librerie_requires_single_confirmation_even_when_tainted(sandbox, tmp_path, monkeypatch):
    from uno.tools import dispatcher

    # Untainted: chiede conferma nominando la libreria nel riassunto WYHIWR.
    from uno.core import security
    state.turno_tainted = False
    res = fp.python("print(1)", librerie=["scipy"])
    assert res.startswith("IN ATTESA DI CONFERMA")
    assert "scipy" in security.get_pending_action().literal_summary

    # Tainted via dispatcher: una sola conferma, non doppia.
    security.clear_pending_actions()
    monkeypatch.setattr(fp, "_esegui_python", lambda _c, _cons, libs=(): f"eseguito:{libs}")
    state.turno_tainted = True
    res2 = dispatcher.esegui_tool_strutturato(
        {"function": {"name": "python", "arguments": '{"codice": "print(1)", "librerie": ["scipy"]}'}}
    )["result"]
    assert res2.startswith("IN ATTESA DI CONFERMA")
    assert "scipy" in security.get_pending_action().literal_summary
    _risponde("sì")
    assert fp.conferma() == "eseguito:['scipy']"


@pytest.mark.parametrize("target", ["", ".", "sandbox"])
def test_file_elimina_never_deletes_sandbox_root(sandbox, tmp_path, monkeypatch, target):
    (sandbox / "keep.txt").write_text("x", encoding="utf-8")
    state.turno_tainted = False

    res = fp.file("elimina", target)
    assert res.startswith("Errore")
    assert sandbox.exists() and (sandbox / "keep.txt").exists()


def test_file_protects_uno_critical_files_and_dot_env_suffix(sandbox, tmp_path):
    from uno.core import security

    (sandbox / "fake.env").write_text("SECRET=123\n", encoding="utf-8")
    assert fp.file("leggi", "fake.env").startswith("Errore file")

    proj = os.path.dirname(config.BASE_DIR)
    for target in (config.__file__, os.path.join(proj, ".git", "config"), config.SHELL_ALLOW_FILE):
        security.clear_pending_actions()
        state.turno_tainted = False
        res = fp.file("scrivi", target, contenuto="test")
        pend = security.get_pending_action()
        assert res.startswith("IN ATTESA DI CONFERMA"), target
        assert pend is not None and pend.ui_only is True, target
        assert "file protetto di UNO o .git" in pend.literal_summary, target
    security.clear_pending_actions()
