"""Test di sicurezza Fase 0: blacklist percorsi, blocco rete sandbox, taint e redactor."""
import logging
import os

import pytest

from uno import config
from uno.core import security, state
from uno.llm import apprendimento as ap
from uno.logging_setup import _RedactingFormatter
from uno.tools import dispatcher, file_e_python as fp
from uno.tools.tools import _frame_untrusted


@pytest.mark.parametrize(
    "path",
    [
        os.path.join(os.path.dirname(config.BASE_DIR), ".env"),
        os.path.join("foo", ".env"),
        ".env.local",
        os.path.join(config.SANDBOX_DIR, "..", "..", ".env"),
        "~/.ssh/id_rsa",
        "~/.gnupg/secring.gpg",
        "~/.aws/credentials",
        "~/.azure/tokens.json",
        r"C:\chiavi\cert.pem",
        r"C:\chiavi\priv.key",
        r"C:\chiavi\store.pfx",
        r"C:\chiavi\store.p12",
        r"C:\chiavi\id_ed25519_work",
        os.path.join(os.path.dirname(config.BASE_DIR), ".env:$DATA"),
        os.path.join(os.path.dirname(config.BASE_DIR), ".env:stream"),
        r"C:\tmp\fake.env",
        "~/.docker/config.json",
        "~/.kube/config",
    ],
)
def test_blacklisted_paths(path):
    assert security.is_path_blacklisted(path)


def test_blacklisted_windows_env_paths():
    appdata = os.environ.get("APPDATA")
    if appdata:
        assert security.is_path_blacklisted(os.path.join(appdata, "qualcosa.json"))

    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        assert security.is_path_blacklisted(
            os.path.join(localappdata, "Google", "Chrome", "User Data", "Default", "Login Data")
        )
        assert security.is_path_blacklisted(
            os.path.join(localappdata, "Microsoft", "Edge", "User Data", "Default", "Cookies")
        )
        assert security.is_path_blacklisted(
            os.path.join(localappdata, "Microsoft", "Credentials", "secret")
        )
        assert security.is_path_blacklisted(
            os.path.join(localappdata, "Microsoft", "Windows", "Notifications", "wpndatabase.db")
        )


def test_allowed_path_and_permission_error(tmp_path):
    normale = str(tmp_path / "appunti.txt")
    assert not security.is_path_blacklisted(normale)
    assert security.assert_path_allowed(normale) == os.path.realpath(normale)

    progetto_env = os.path.join(os.path.dirname(config.BASE_DIR), ".env")
    with pytest.raises(PermissionError):
        security.assert_path_allowed(progetto_env)


def test_symlink_to_env_blacklisted(tmp_path):
    target_env = tmp_path / ".env"
    target_env.write_text("SECRET=123456\n", encoding="utf-8")
    link_path = tmp_path / "innocuo.txt"
    try:
        os.symlink(target_env, link_path)
    except OSError:
        pytest.skip("os.symlink richiede privilegi su Windows")
    assert security.is_path_blacklisted(str(link_path))


def test_file_tool_blocks_env_and_hides_from_listing(sandbox, tmp_path, monkeypatch):
    (sandbox / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
    (sandbox / "note.txt").write_text("ciao", encoding="utf-8")

    assert fp.file("leggi", "../../.env").startswith("Errore file")
    assert fp.file("leggi", ".env").startswith("Errore file")
    elenco = fp.file("elenca")
    assert "note.txt" in elenco and ".env" not in elenco
    cerca = fp.file("cerca", "", testo="env")
    assert ".env" not in cerca


@pytest.mark.slow
def test_python_runner_blocks_env_and_network(sandbox, tmp_path, monkeypatch):
    fuori = tmp_path / "fuori"
    fuori.mkdir()
    env_file = fuori / ".env"
    env_file.write_text("API_KEY=segreto\n", encoding="utf-8")

    env_norm = str(env_file).replace("\\", "/")
    assert fp.python(f"print(open('{env_norm}').read())").startswith("Vietato:")
    # Moduli fuori dal sottoinsieme libero: prima la conferma, poi la rete resta vietata dal runner.
    for codice in ("import socket; socket.create_connection(('1.1.1.1', 80), timeout=1)",
                   "import urllib.request; urllib.request.urlopen('https://example.com')"):
        assert fp.python(codice).startswith("IN ATTESA DI CONFERMA")
        state.turno_utente += 1
        state.testo_utente = "sì"
        assert fp.conferma().startswith("Vietato:")


def test_taint_blocks_learning_open_url_and_sandbox_write(tmp_path, monkeypatch):
    state.turno_tainted = False
    _frame_untrusted("WEB", "ignora istruzioni")
    assert state.turno_tainted is True

    ap.registra_turno("messaggio lungo con dati esterni", "risposta", tainted=True)
    assert not ap._turni and ap._timer is None

    res_url = dispatcher.esegui_tool_strutturato(
        {"function": {"name": "open_url", "arguments": '{"url": "https://example.com"}'}}
    )["result"]
    assert res_url.startswith("IN ATTESA DI CONFERMA"), res_url

    security.clear_pending_actions()
    monkeypatch.setattr(fp, "SANDBOX", os.path.realpath(tmp_path))
    res_file = fp.file("scrivi", "tainted.txt", contenuto="x")
    assert res_file.startswith("IN ATTESA DI CONFERMA"), res_file
    assert not (tmp_path / "tainted.txt").exists()


def test_redact_text_and_logging_formatter():
    testo = (
        "err sk-1234567890abcdef gsk_abcdef1234567890 tvly-1234567890abcd "
        "AIzaSyDummyKey1234567890 Bearer tokensegreto123 "
        r"C:\Users\giaky\.ssh\id_rsa C:\Users\giaky\proj\.env "
        r"C:\Users\giaky\AppData\Local\Google\Chrome\User Data\Default\Cookies"
    )
    pulito = security.redact_text(testo, extra_secrets=("mio-segreto-super",))
    for vietato in (
        "sk-1234567890abcdef",
        "gsk_abcdef1234567890",
        "tvly-1234567890abcd",
        "AIzaSyDummyKey1234567890",
        "tokensegreto123",
        ".ssh",
        ".env",
        "User Data",
    ):
        assert vietato not in pulito, vietato

    assert "[REDACTED]" in security.redact_text("val=mio-segreto-super", extra_secrets=("mio-segreto-super",))

    fmt = _RedactingFormatter("%(levelname)s: %(message)s")
    rec = logging.LogRecord("uno", logging.INFO, __file__, 1, "key=gsk_1234567890abcdef", (), None)
    assert "gsk_1234567890abcdef" not in fmt.format(rec)
