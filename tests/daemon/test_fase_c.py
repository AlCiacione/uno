"""Test Fase C: ContextWatcher (C1-C4), Live context (C2) e screenshot privacy (F4)."""
import ctypes
from types import SimpleNamespace as NS

import pytest

from uno import config
from uno.core import security, state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator
from uno.core.policy import Consegna, PolicyEngine
from uno.daemon import context_watcher as cw
from uno.daemon.context_watcher import (
    ContextWatcher,
    _classifica_attivita,
    _inattivo_secondi,
    _pulisci_titolo,
    _sanitizza_finestra,
    _schermo_bloccato,
    contesto_breve,
)
from uno.llm import live
from uno.tools import tools


# --- C1: Classificazione, GetTickCount 32-bit, CloseDesktop, Privacy, repr -

@pytest.mark.parametrize(
    ("kwargs", "atteso"),
    [
        (dict(bloccato=True, mic_in_use_by_others=True, is_fullscreen=True, proc_name="eldenring.exe", inattivo_s=999), "bloccato"),
        (dict(bloccato=False, mic_in_use_by_others=True, is_fullscreen=True, proc_name="zoom.exe", inattivo_s=999), "chiamata"),
        (dict(bloccato=False, mic_in_use_by_others=False, is_fullscreen=True, proc_name="eldenring.exe", inattivo_s=0), "gioco"),
        (dict(bloccato=False, mic_in_use_by_others=False, is_fullscreen=True, proc_name="vlc.exe", inattivo_s=0), "media"),
        (dict(bloccato=False, mic_in_use_by_others=False, is_fullscreen=False, proc_name="spotify.exe", inattivo_s=0), "media"),
        (dict(bloccato=False, mic_in_use_by_others=False, is_fullscreen=False, proc_name="code.exe", inattivo_s=350), "assente"),
        (dict(bloccato=False, mic_in_use_by_others=False, is_fullscreen=False, proc_name="code.exe", inattivo_s=10), "lavoro"),
    ],
)
def test_c1_classifica_attivita(kwargs, atteso):
    assert _classifica_attivita(**kwargs) == atteso


def test_c1_gettickcount_wraparound_32bit(monkeypatch):
    def _fake_get_last_input(ptr):
        lii = ctypes.cast(ptr, ctypes.POINTER(cw._LASTINPUTINFO)).contents
        lii.dwTime = 0xFFFFFF00  # poco prima del rollover a 49.7 giorni
        return 1

    monkeypatch.setattr(cw._user32, "GetLastInputInfo", _fake_get_last_input)
    monkeypatch.setattr(cw._kernel32, "GetTickCount", lambda: 0x000003E8)  # 1000 dopo il rollover -> +1256 ms
    assert _inattivo_secondi() == pytest.approx(1.256, abs=0.001)


def test_c1_schermo_bloccato_chiude_desktop_handle(monkeypatch):
    closed = []
    monkeypatch.setattr(cw._user32, "OpenInputDesktop", lambda _f, _i, _a: 12345)
    monkeypatch.setattr(cw._user32, "CloseDesktop", lambda h: closed.append(h) or 1)
    assert _schermo_bloccato("code.exe") is False
    assert closed == [12345]

    closed.clear()
    monkeypatch.setattr(cw._user32, "OpenInputDesktop", lambda _f, _i, _a: 0)
    assert _schermo_bloccato("code.exe") is True
    assert closed == []
    assert _schermo_bloccato("LockApp.exe") is True


def test_c1_privacy_e_repr_pc_state():
    assert _sanitizza_finestra("KeePassXC.exe", "Passwords.kdbx") == ("[privata]", "")
    assert _sanitizza_finestra("chrome.exe", "Intesa Sanpaolo - Accesso clienti") == ("[privata]", "")
    assert _sanitizza_finestra("chrome.exe", "Documentazione Python 3.12") == ("chrome", "")

    app, titolo = _sanitizza_finestra("Code.exe", "  [segreto] main.py\t<UNO> " + ("x" * 80))
    assert app == "code"
    assert len(titolo) <= 60
    assert not any(c in titolo for c in "[]{}<>\t\n")

    pc = state.PCState(app_attiva="code", titolo_attivo="mio_file_riservato.py")
    r = repr(pc)
    assert "mio_file_riservato.py" not in r
    assert "<redacted>" in r
    assert _pulisci_titolo("a\x00[b]c") == "a b c"


# --- C2: contesto_breve e invio differenziale su Live ---------------------

def test_c2_contesto_breve_e_invio_solo_al_cambio():
    assert contesto_breve(state.PCState()) == ""

    state.pc_state = state.PCState(
        app_attiva="code",
        titolo_attivo="orchestrator.py",
        attivita="lavoro",
        inattivo_s=130.0,
        cpu_pct=85.4,
        updated_at=1.0,
    )
    meta1 = live._componi_meta_turno()
    assert "[CONTESTO PC] app: code (orchestrator.py) · attività: lavoro · inattivo da 2 min · CPU 85%" in meta1

    # Turno identico: NON deve ripetere [CONTESTO PC]
    meta2 = live._componi_meta_turno()
    assert "[CONTESTO PC]" not in meta2

    # Cambio app a privata -> reinviato come [privata]
    state.pc_state = state.PCState(app_attiva="[privata]", attivita="lavoro", updated_at=2.0)
    meta3 = live._componi_meta_turno()
    assert "[CONTESTO PC] app: [privata] · attività: lavoro" in meta3


# --- C3: Transizioni, DND schermo bloccato e conferma vocale rifiutata ----

def test_c3_transizioni_emesse_una_sola_volta():
    w = ContextWatcher(bus=None)
    assert w._check_transitions(state.PCState(attivita="lavoro", inattivo_s=5.0, updated_at=1.0)) == []

    # Assenza breve (< 600s) -> nessuna emissione al ritorno
    assert w._check_transitions(state.PCState(attivita="assente", inattivo_s=400.0, updated_at=2.0)) == []
    assert w._check_transitions(state.PCState(attivita="lavoro", inattivo_s=1.0, updated_at=3.0)) == []

    # Assenza > 600s -> utente_tornato emesso una sola volta
    assert w._check_transitions(state.PCState(attivita="assente", inattivo_s=650.0, updated_at=4.0)) == []
    assert w._check_transitions(state.PCState(attivita="lavoro", inattivo_s=1.0, updated_at=5.0)) == ["utente_tornato"]
    assert w._check_transitions(state.PCState(attivita="lavoro", inattivo_s=2.0, updated_at=6.0)) == []

    # Schermo bloccato -> sbloccato, fine fullscreen, fine chiamata
    assert w._check_transitions(state.PCState(attivita="bloccato", is_fullscreen=True, mic_in_use_by_others=True, updated_at=7.0)) == []
    evs = w._check_transitions(state.PCState(attivita="lavoro", is_fullscreen=False, mic_in_use_by_others=False, updated_at=8.0))
    assert evs == ["schermo_sbloccato", "fine_fullscreen", "fine_chiamata"]


async def test_c3_orchestrator_rilascia_coda_senza_spammare_live():
    policy = PolicyEngine(release_stable_seconds=60.0)
    state.pc_state = state.PCState(attivita="lavoro", updated_at=1.0)
    policy.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Download pronto"}))
    spoken = []
    orch = Orchestrator(bus=EventBus(), policy=policy, speak_fn=spoken.append)

    await orch._handle_context_transition("utente_tornato")

    assert spoken == ["Bentornato. Download pronto"]
    assert policy.deferred_count() == 0
    assert live._contesto_pendente == []


def test_c3_schermo_bloccato_dnd_e_conferma_vocale_rifiutata():
    policy = PolicyEngine()
    pc_lock = state.PCState(attivita="bloccato", updated_at=1.0)
    assert policy.is_dnd_active(pc_state=pc_lock) is True
    assert policy.come_consegnare(Priority.PROACTIVE_URGENT, pc_state=pc_lock) == Consegna.CODA
    policy.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Sveglia"}))
    assert policy.peek_deferred_ready(pc_state=pc_lock, forza=True) is None

    state.pc_state = pc_lock
    state.turno_utente = 0
    act = security.register_pending_action(
        "shell", {"comando": "dir"}, "eseguo dir", lambda: "ok", ttl=60.0
    )
    state.turno_utente = 1
    ok, msg = security.confirm_pending_action(
        act.sha256_hash, action_id=act.action_id, source="voice", user_text="sì"
    )
    assert ok is False
    assert "bloccato" in msg.lower()


# --- C4: Processi lunghi + WER senza leggere Report.wer ---------------------

def test_c4_processi_lunghi_durata_pid_riuso_e_wer(monkeypatch, tmp_path):
    wer = tmp_path / "ReportArchive"
    wer.mkdir()
    (wer / "NonCritical_Update_001").mkdir()

    procs = []
    monkeypatch.setattr(cw.psutil, "process_iter", lambda _attrs=None: procs)
    w = ContextWatcher(bus=None)
    w._wer_dir = str(wer)

    # Fluent vive per 180s poi sparisce -> 1 avviso normale
    procs[:] = [NS(info={"pid": 100, "name": "fluent.exe", "create_time": 1.0})]
    assert w._check_long_processes(now=100.0) == []
    assert w._check_long_processes(now=105.0) == []  # throttled < 10s
    procs[:] = []
    alerts = w._check_long_processes(now=280.0)
    assert len(alerts) == 1
    assert "Fluent ha finito dopo 3 minuti" in alerts[0][1]

    # Blender vive solo 30s -> 0 avvisi
    procs[:] = [NS(info={"pid": 200, "name": "blender.exe", "create_time": 2.0})]
    assert w._check_long_processes(now=300.0) == []
    procs[:] = []
    assert w._check_long_processes(now=330.0) == []

    # PID riusato con create_time diverso riparte da zero
    procs[:] = [NS(info={"pid": 300, "name": "matlab.exe", "create_time": 10.0})]
    assert w._check_long_processes(now=400.0) == []
    procs[:] = [NS(info={"pid": 300, "name": "matlab.exe", "create_time": 20.0})]
    alerts_reuse = w._check_long_processes(now=550.0)  # (300, 10.0) chiuso >120s, (300, 20.0) nuovo a 0s
    assert len(alerts_reuse) == 1 and "Matlab ha finito" in alerts_reuse[0][1]
    procs[:] = []
    assert w._check_long_processes(now=580.0) == []  # 580-550 = 30s < 120s -> nessun falso positivo

    # Crash WER (cartella AppCrash_fluent... non leggibile interna, ma solo os.listdir)
    procs[:] = [NS(info={"pid": 400, "name": "fluent.exe", "create_time": 30.0})]
    assert w._check_long_processes(now=600.0) == []
    (wer / "NonCritical_Update_999").mkdir()
    (wer / "AppCrash_fluent.exe_abc123").mkdir()
    procs[:] = []
    crash_alerts = w._check_long_processes(now=780.0)
    assert len(crash_alerts) == 1
    assert "modo anomalo" in crash_alerts[0][1]


# --- F4: Screenshot bloccato solo se app privata non cloaked e' visibile ---

def test_f4_screenshot_blocca_finestra_privata_visibile_e_ignora_cloaked(monkeypatch):
    from uno import providers

    called = []
    monkeypatch.setattr(tools, "_cattura_schermo", lambda: called.append(True) or b"jpg")
    monkeypatch.setattr(providers, "deepseek", None, raising=False)

    # Password manager visibile -> bloccato prima della cattura
    monkeypatch.setattr(tools, "_finestre_visibili", lambda: [("chrome.exe", "Docs"), ("keepassxc.exe", "Vault")])
    res = tools._schermo("vedi?")
    assert res.startswith("Bloccato:") and not called

    # Titolo sensibile (.env / InPrivate / UAC consent) -> bloccato
    monkeypatch.setattr(tools, "_finestre_visibili", lambda: [("code.exe", ".env - Progetto")])
    assert tools._schermo("vedi?").startswith("Bloccato:")

    # "Comandi consentiti" e Chrome normale -> consentiti
    monkeypatch.setattr(tools, "_finestre_visibili", lambda: [("tk.exe", "Comandi consentiti"), ("chrome.exe", "Python")])
    res_ok = tools._schermo("vedi?")
    assert called and not res_ok.startswith("Bloccato:")

    # Finestra cloaked su altro desktop virtuale -> _e_finestra_visibile_non_cloaked ritorna False
    import ctypes as ct

    monkeypatch.setattr(ct.windll.user32, "IsWindowVisible", lambda _h: 1)
    monkeypatch.setattr(ct.windll.user32, "IsIconic", lambda _h: 0)

    def _fake_dwm(_h, _attr, pval, _sz):
        ct.cast(pval, ct.POINTER(ct.c_uint)).contents.value = 1  # DWM_CLOAKED_SHELL
        return 0

    monkeypatch.setattr(ct.windll.dwmapi, "DwmGetWindowAttribute", _fake_dwm)
    assert tools._e_finestra_visibile_non_cloaked(999) is False
