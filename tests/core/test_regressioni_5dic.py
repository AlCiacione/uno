"""Regressioni dei difetti trovati nelle prove del 4-5/12/2026 (docs/rapporto_test.md)."""
import base64
import os

import pytest

from uno import config
from uno.core import security, state
from uno.core.events import Event, Priority
from uno.core.policy import PolicyEngine
from uno.tools import file_e_python as fp
from uno.tools import tools


@pytest.mark.parametrize("testo,atteso", [
    ("sì", "si"), ("va bene", "si"), ("d'accordo", "si"), ("Perfetto", "si"), ("Sì, vai pure Socio", "si"),
    ("certo che fa freddo", "dubbio"), ("ok ma che ore sono?", "dubbio"), ("vai a dormire", "dubbio"),
    ("sì anzi no", "no"), ("no grazie", "no"), ("aspetta un attimo", "no"),
])
def test_d38_conferma_a_voce_solo_risposte_chiare(testo, atteso):
    assert security.interpreta_risposta(testo) == atteso


def test_d38_risposta_ambigua_lascia_l_azione_in_attesa():
    eseguite = []
    security.register_pending_action("file", {"x": 1}, "scrivere x", lambda: eseguite.append(1) or "ok")
    state.turno_utente += 1
    ok, msg = security.confirm_pending_action(source="voice", user_text="certo che fa freddo")
    assert not ok and msg.startswith("IN ATTESA") and security.get_pending_action() is not None
    state.turno_utente += 1
    assert security.confirm_pending_action(source="voice", user_text="sì") == (True, "ok")
    assert eseguite == [1]


def test_d33_eseguibile_con_percorso_chiede_sempre_conferma(tmp_path):
    d = security.classify_shell_command([str(tmp_path / "git.exe"), "status"], cwd=str(tmp_path))
    assert d.needs_wyhiwr and d.allow_always_binary is None
    assert security.resolve_executable("C:\\x\\git.exe") is None


def test_d32_git_non_legge_fuori_dal_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_DIR", str(tmp_path / "sandbox"))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for argv in (["git", "diff", "--no-index", "NUL", "a.txt"], ["git", "diff", "--", "../fuori.txt"],
                 ["git", "show", "HEAD:segreto.txt"], ["git", "diff", str(tmp_path / "x.txt")],
                 ["git", "branch", "nuovo"]):
        assert security.classify_shell_command(argv, cwd=str(repo)).needs_wyhiwr, argv
    assert security.classify_shell_command(["git", "status"], cwd=str(repo)).tier == 0
    # Fuori da un repository o nella sandbox git non e' mai libero.
    assert security.classify_shell_command(["git", "status"], cwd=str(tmp_path)).needs_wyhiwr


def test_d46_uv_e_ffmpeg_non_liberi_e_interpreti_mai_consenti_sempre(tmp_path):
    for argv in (["uv", "run", "x.py"], ["ffmpeg", "-i", "a", "b"], ["python", "x.py"]):
        d = security.classify_shell_command(argv, cwd=str(tmp_path))
        assert d.needs_wyhiwr and d.allow_always_binary is None, argv
    assert security.add_shell_allow("python") is False


@pytest.mark.parametrize("percorso", [
    "C:\\x\\db.kdbx", "C:\\x\\.git-credentials", "C:\\x\\.netrc", "C:\\x\\_netrc", "C:\\x\\.env.",
])
def test_d45_file_di_credenziali_protetti(percorso):
    assert security.is_path_blacklisted(percorso)


def test_d45_forme_unc_e_dispositivo_riportate_al_percorso_normale():
    home = os.path.expanduser("~")
    for p in ("\\\\?\\" + home + "\\.ssh\\id", "\\\\localhost\\c$" + home[2:] + "\\.ssh\\id"):
        assert security.is_path_blacklisted(p)
    assert security.classify_shell_command(["notepad", "\\\\localhost\\c$\\x.txt"]).tier == 2


def test_d51_log_oscurano_token_e_dati_bancari():
    testo = ("ghp_abcdefghijklmnopqrstuvwxyz123456 AKIAIOSFODNN7EXAMPLE xoxb-123456789012-abcdefghij "
             "password=hunter22 IT60X0542811101000000123456 4111 1111 1111 1111 "
             "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U")
    pulito = security.redact_text(testo)
    for segreto in ("ghp_", "AKIA", "xoxb", "hunter22", "IT60X", "4111 1111", "eyJhbGci"):
        assert segreto not in pulito
    normale = "anno 2026, tel 3331234567, 59.776.471 abitanti"
    assert security.redact_text(normale) == normale


def test_d44_varianti_codificate_e_spezzate_bloccate():
    letto = "Il codice della cassaforte e' quattro sette due nove zero, dietro il quadro in salotto."
    def esce(q, prec=()):
        return security.check_outbound_allowed(q, [letto], (), tainted=True, precedenti=prec)[0]
    assert not esce(base64.b64encode(letto[:40].encode()).decode())
    assert not esce(letto[:40].encode().hex())
    assert not esce(letto[::-1][:80])
    assert not esce("sette due nove zero", prec=["quattro"])
    assert esce("meteo Milano domani pomeriggio")


@pytest.mark.parametrize("codice", [
    "import os\nos.system('x')", "print(getattr(1, 'real'))", "print(().__class__)", "import numpy as np\nnp.ctypeslib",
    "import pathlib\npathlib.os.system('x')", "import numpy as np\nnp.load = print", "import string",
    "import numpy as np\nnp.load('x.npy', allow_pickle=True)", "eval('1')",
])
def test_d31_script_fuori_dal_sottoinsieme_libero_chiedono_conferma(codice):
    assert fp._motivo_conferma(codice)


@pytest.mark.parametrize("codice", [
    "print(sum(range(10)))", "import matplotlib.pyplot as plt\nplt.plot([1]);plt.savefig('g.png')",
    "import numpy as np, json\nprint(json.dumps({'m': float(np.mean([1, 2]))}))",
    "if __name__ == '__main__':\n    print(1)", "for _ in range(2):\n    pass",
])
def test_d31_calcoli_e_grafici_restano_liberi(codice):
    assert fp._motivo_conferma(codice) == ""


def test_d42_timer_elenco_e_annulla(monkeypatch):
    avvisi = []
    monkeypatch.setattr(tools, "_avvisa", avvisi.append)
    assert tools.promemoria("timer", "10", "pasta").startswith("Impostato timer")
    tools.promemoria("timer", "20", "bucato")
    assert "pasta" in tools.promemoria("elenco") and "bucato" in tools.promemoria("elenco")
    assert tools.promemoria("annulla", "pasta").startswith("Annullato")
    assert "pasta" not in tools.promemoria("elenco")
    assert tools.promemoria("annulla", "tutti").startswith("Annullat")
    assert tools.promemoria("elenco") == "Nessun timer attivo."
    assert avvisi == []


def test_d16_avvisi_oltre_il_quarto_restano_in_coda():
    p = PolicyEngine(cooldown_seconds=0, release_stable_seconds=0)
    idle = state.PCState()
    for i in range(6):
        p.defer(Event(priority=Priority.PROACTIVE_URGENT, kind="proactive_notice",
                      payload={"text": f"avviso {i}", "key": f"k{i}"}), now=0.0)
    kw = dict(pc_state=idle, phase=state.AgentPhase.IDLE, muted=False)
    assert p.peek_deferred_ready(now=1.0, **kw) is None   # avvia la finestra di stabilita'
    items, primo, _ = p.peek_deferred_ready(now=2.0, **kw)
    p.commit_deferred(items, record=True, now=2.0)
    assert primo.count("avviso") == 4 and len(p._deferred) == 2
    items, secondo, _ = p.peek_deferred_ready(now=3.0, **kw)
    p.commit_deferred(items, record=True, now=3.0)
    assert "avviso 4" in secondo and "avviso 5" in secondo and len(p._deferred) == 0
