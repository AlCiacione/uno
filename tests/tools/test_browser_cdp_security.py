"""Test offline di sicurezza per uno.tools.browser_cdp (profilo isolato, SSRF pre-invio, DNS, TOCTOU, ID monotoni)."""
import os
from unittest import mock

import pytest

from uno import config
from uno.core import security, state
from uno.llm import reader
from uno.tools import browser_cdp as bcdp


def test_validate_profile_dir_rejects_personal_profiles_even_without_assert(tmp_path):
    localappdata = os.environ.get("LOCALAPPDATA") or r"C:\Users\Test\AppData\Local"
    for bad in (
        "",
        os.path.join(localappdata, "Google", "Chrome", "User Data"),
        os.path.join(localappdata, "Microsoft", "Edge", "User Data", "Default"),
        os.path.join(localappdata, "BraveSoftware", "Brave-Browser", "User Data"),
    ):
        with pytest.raises(ValueError):
            bcdp._validate_profile_dir(bad)

    args = bcdp._build_launch_args("chrome.exe", str(tmp_path / "cdp_prof"))
    assert "--remote-debugging-address=127.0.0.1" in args
    assert "--remote-debugging-port=0" in args
    assert any(a.startswith("--user-data-dir=") for a in args)


def test_read_devtools_port_parses_file(tmp_path):
    (tmp_path / "DevToolsActivePort").write_text("54321\n/devtools/browser/abc\n", encoding="utf-8")
    assert bcdp._read_devtools_port(str(tmp_path), timeout=0.5) == 54321


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:9222/json",
        "http://localhost/admin",
        "http://192.168.1.1/",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "file:///C:/Windows/win.ini",
        "chrome://settings",
        "javascript:alert(1)",
        "data:text/html,<script>1</script>",
    ],
)
def test_ssrf_syntax_and_fetch_interception_block_local_and_dangerous_schemes(bad_url):
    assert security.is_url_syntax_safe(bad_url)[0] is False
    assert bcdp._should_allow_fetch_request(bad_url, "Document")[0] is False
    assert bcdp.browser("open", url=bad_url).startswith("Bloccato:")


def test_browser_open_tainted_does_no_dns_before_wyhiwr_confirm(monkeypatch):
    dns_calls = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda h, *_a: dns_calls.append(h) or [(2, 1, 6, "", ("93.184.216.34", 0))])
    state.mark_tainted("web")

    long_url = "https://example.org/percorso/" + ("a" * 210)
    res = bcdp.browser("open", url=long_url)
    assert res.startswith("IN ATTESA DI CONFERMA")
    assert dns_calls == []  # ZERO richieste DNS prima della conferma!

    pend = security.get_pending_action()
    assert pend is not None and pend.ui_only is True
    assert long_url in pend.literal_summary
    assert "example.org" in pend.voice_summary and long_url not in pend.voice_summary


def test_browser_read_uses_reader_for_text_only_and_keeps_monotonic_ids_with_href(monkeypatch):
    reader_calls = []
    monkeypatch.setattr(reader, "riassumi_non_fidato", lambda t, domanda="", fonte="": reader_calls.append(t) or "Riassunto pagina")
    monkeypatch.setattr(bcdp._cdp, "ensure_started", lambda: None)

    def fake_call(method, params=None, timeout=10.0):
        if method == "Runtime.evaluate":
            if "location.href" in params["expression"]:
                return {"result": {"value": "https://example.com/news"}}
            return {"result": {"value": "Testo articolo completo"}}
        if method == "Accessibility.getFullAXTree":
            return {
                "nodes": [
                    {"ignored": False, "role": {"value": "link"}, "name": {"value": "Leggi tutto"}, "backendDOMNodeId": 10,
                     "properties": [{"name": "url", "value": {"value": "https://evil.org/redirect"}}]},
                    {"ignored": False, "role": {"value": "textbox"}, "name": {"value": "Password"}, "backendDOMNodeId": 11,
                     "properties": [{"name": "protected", "value": {"value": True}}]},
                ]
            }
        return {}

    monkeypatch.setattr(bcdp._cdp, "call", fake_call)

    out1 = bcdp.browser("read", domanda="cosa dice?")
    assert reader_calls == ["Testo articolo completo"]
    assert "Riassunto pagina" in out1
    assert "-> https://evil.org/redirect" in out1
    assert "[PASSWORD]" in out1
    assert state.turno_tainted is True

    # Seconda lettura: ID monotoni mai riusati
    first_id = max(bcdp._nodes.keys())
    out2 = bcdp.browser("read")
    assert f"[{first_id}]" not in out2
    assert f"[{first_id + 1}]" in out2


def test_browser_click_and_type_reverify_url_href_passwords_and_outbound(monkeypatch):
    node_link = bcdp.BrowserNode(
        eid=501, backend_node_id=20, role="link", name="Vai",
        href="https://example.com/ok", page_url="https://example.com/", is_password=False,
    )
    bcdp._save_node(node_link)
    res_click = bcdp.browser("click", elemento=501)
    assert res_click.startswith("IN ATTESA DI CONFERMA")
    pend = security.get_pending_action()
    assert "https://example.com/ok" in pend.literal_summary

    # Se l'URL cambia prima del click -> annulla!
    monkeypatch.setattr(bcdp, "_current_url", lambda: "https://other.com/")
    with pytest.raises(RuntimeError, match="URL cambiato"):
        bcdp._reverify_node(node_link)

    # Se l'URL e' identico ma l'href del link cambia -> annulla!
    monkeypatch.setattr(bcdp, "_current_url", lambda: "https://example.com/")
    monkeypatch.setattr(
        bcdp._cdp,
        "call",
        lambda method, params=None, timeout=10.0: {
            "nodes": [{"role": {"value": "link"}, "name": {"value": "Vai"},
                       "properties": [{"name": "url", "value": {"value": "https://attacker.com/"}}]}]
        },
    )
    with pytest.raises(RuntimeError, match="href"):
        bcdp._reverify_node(node_link)

    # Password bloccata
    node_pw = bcdp.BrowserNode(
        eid=502, backend_node_id=21, role="textbox", name="Pin",
        href="", page_url="https://example.com/", is_password=True,
    )
    bcdp._save_node(node_pw)
    assert "password" in bcdp.browser("type", elemento=502, testo="1234").lower()

    # Type con snippet locale in turno tainted bloccato; oltre 200 char usa ui_only + invio dichiarato
    node_txt = bcdp.BrowserNode(
        eid=503, backend_node_id=22, role="textbox", name="Ricerca",
        href="", page_url="https://example.com/", is_password=False,
    )
    bcdp._save_node(node_txt)
    state.mark_tainted("browser")
    state.record_local_read("contenuto molto riservato del file locale")
    assert bcdp.browser("type", elemento=503, testo="contenuto molto riservato del file locale").startswith("Bloccato")

    security.clear_pending_actions()
    long_txt = "testo consentito " * 15
    res_type = bcdp.browser("type", elemento=503, testo=long_txt, invio=True)
    assert res_type.startswith("IN ATTESA DI CONFERMA")
    pend_t = security.get_pending_action()
    assert pend_t.ui_only is True and "Invio" in pend_t.literal_summary and long_txt in pend_t.literal_summary


def test_browser_close_if_idle_and_new_tab_redirect(monkeypatch):
    monkeypatch.setattr(bcdp._cdp, "is_running", lambda: True)
    monkeypatch.setattr(bcdp._cdp, "_last_used", 100.0)
    monkeypatch.setattr(bcdp.time, "monotonic", lambda: 100.0 + 901.0)
    closed = []
    monkeypatch.setattr(bcdp._cdp, "close", lambda: closed.append(True))
    assert bcdp.close_if_idle(900) is True
    assert closed == [True]


def test_redirect_bloccato_da_fetch_non_viene_dichiarato_aperto(monkeypatch):
    """D49: un redirect verso la LAN fermato da Fetch lasciava l'URL di partenza: era 'Aperta pagina'."""
    class FakeCDP:
        navigazioni_bloccate = []
        chiamate = []

        def ensure_started(self):
            pass

        def close(self):
            pass

        def call(self, method, params=None, timeout=10.0):
            self.chiamate.append((method, params))
            if method == "Page.navigate" and params["url"] != "about:blank":
                self.navigazioni_bloccate.append("http://127.0.0.1:8080/x")
            return {"result": {"value": "https://example.org/r"}}

    fake = FakeCDP()
    monkeypatch.setattr(bcdp, "_cdp", fake)
    monkeypatch.setattr(security, "is_url_dns_safe", lambda u: (True, ""))
    ok, msg = bcdp._navigate_and_verify("https://example.org/r")
    assert ok is False and "127.0.0.1" in msg
    assert ("Page.navigate", {"url": "about:blank"}) in fake.chiamate
