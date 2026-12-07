"""Test Fase D: proattivita' (D1 finestra 0-token, D2 notifiche, D3 download, D4 policy/DND, D5 batteria/rete)."""
from datetime import datetime
import sqlite3
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from uno import config
from uno.audio import vad
from uno.core import state
from uno.core.events import Event, EventBus, Priority
from uno.core.orchestrator import Orchestrator
from uno.core.policy import Consegna, PolicyEngine
from uno.daemon import context_watcher as cw
from uno.daemon import notifications as notif
from uno.daemon.context_watcher import ContextWatcher
from uno.daemon.file_watcher import FileWatcher
from uno.daemon.notifications import NotificationsWatcher
from uno.llm import live
from uno.tools import tools
from uno.ui import tray


# --- D1: Annunci in Live + finestra risposta 0-token -----------------------

async def test_d1_annuncio_in_live_senza_taint_e_finestra_risposta_zitta(monkeypatch):
    monkeypatch.setattr(config, "PROACTIVE_REPLY_WINDOW_SECONDS", 0.05)
    prepara_calls = []
    monkeypatch.setattr(live, "prepara", lambda: prepara_calls.append(True))
    monkeypatch.setattr(vad, "_vad_score", lambda _c: 0.01)

    spoken = []
    orch = Orchestrator(
        bus=EventBus(None),
        policy=PolicyEngine(cooldown_seconds=0),
        speak_fn=spoken.append,
    )
    ev = Event(
        Priority.PROACTIVE_URGENT,
        "proactive_notice",
        {"text": "File scaricato: archivio.zip"},
        source="file_watcher",
    )
    await orch._do_proactive(ev, ev.payload["text"])
    time.sleep(0.15)  # attende fine finestra silenziosa

    assert spoken == ["File scaricato: archivio.zip"]
    assert len(live._contesto_pendente) == 1
    assert "[ANNUNCIO DI UNO, già detto a voce]" in live._contesto_pendente[0]
    assert "ANNUNCIO ESTERNO" in live._contesto_pendente[0]
    assert state.turno_tainted is False
    assert prepara_calls == []


async def test_d1_barge_in_durante_annuncio_non_apre_finestra(monkeypatch):
    monkeypatch.setattr(config, "PROACTIVE_REPLY_WINDOW_SECONDS", 1.0)
    win_calls = []

    def _speak_con_barge(_text):
        state.stop_event.set()  # simula barge-in mentre UNO sta parlando

    orch = Orchestrator(
        bus=EventBus(None),
        policy=PolicyEngine(cooldown_seconds=0),
        speak_fn=_speak_con_barge,
    )
    monkeypatch.setattr(orch, "_avvia_finestra_risposta", lambda: win_calls.append(True))
    ev = Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Timer scaduto"}, source="timer")
    await orch._do_proactive(ev, "Timer scaduto")

    assert win_calls == []


# --- D2: Notifiche chat XML (bytes/str, badge/tile, malformato, raggruppamento) ---

def _crea_wpn_toast_db(db_path, rows):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE NotificationHandler (RecordId INTEGER PRIMARY KEY, PrimaryId TEXT)")
        conn.execute(
            "CREATE TABLE Notification (Id INTEGER PRIMARY KEY, HandlerId INTEGER, ArrivalTime INTEGER, Type TEXT, Payload BLOB)"
        )
        conn.execute("INSERT INTO NotificationHandler VALUES (1, '5319275A.WhatsAppDesktop_123!App')")
        for nid, ts, typ, payload in rows:
            conn.execute("INSERT INTO Notification VALUES (?, 1, ?, ?, ?)", (nid, ts, typ, payload))
        conn.commit()
    finally:
        conn.close()


def test_d2_wpn_blob_xml_toast_badge_e_malformato(tmp_path, monkeypatch):
    db_file = tmp_path / "wpndatabase.db"
    xml_ok = b"<toast><visual><binding><text>Marco Rossi</text><text>Ciao come va?</text></binding></visual></toast>"
    xml_bad = "<toast><visual><text>Rotto"
    _crea_wpn_toast_db(
        db_file,
        [
            (1, 100, "badge", b"<badge value='3'/>"),
            (2, 110, "tile", b"<tile><visual><text>Ignora</text></visual></tile>"),
            (3, 120, "toast", xml_ok),
            (4, 130, "toast", xml_bad),
        ],
    )
    monkeypatch.setattr(notif, "_wpn_db_path", lambda: str(db_file))

    max_ts, items = notif._read_wpndatabase_since(50)
    assert max_ts == 130
    assert items == [("WhatsApp", "Marco Rossi"), ("WhatsApp", "")]


def test_d2_raggruppamento_20s_e_cooldown_per_fonte():
    w = NotificationsWatcher(bus=None, whitelist=["WhatsApp"])
    # Primo messaggio emesso subito
    first = w._process_item("WhatsApp", "Marco", now=100.0)
    assert len(first) == 1 and "Marco" in first[0][2]

    # Tre messaggi successivi nella finestra -> raggruppati dopo 20 s
    assert w._process_item("WhatsApp", "Marco", now=105.0) == []
    assert w._process_item("WhatsApp", "Marco", now=110.0) == []
    assert w._process_item("WhatsApp", "Marco", now=115.0) == []
    assert w._flush_groups(now=120.0) == []
    flushed = w._flush_groups(now=125.0)
    assert flushed == [("WhatsApp", "notif:whatsapp", "WhatsApp: 3 messaggi da Marco.")]

    # Cooldown indipendente per fonte: "chat" usata non blocca "download"
    pol = PolicyEngine(cooldown_seconds=1800)
    pol.record_spoken(Priority.PROACTIVE_INFO, now=1000.0, fonte="chat")
    assert pol.come_consegnare(Priority.PROACTIVE_INFO, now=1010.0, fonte="chat") == Consegna.CODA
    assert pol.come_consegnare(Priority.PROACTIVE_INFO, now=1010.0, fonte="download") == Consegna.VOCE


# --- D3: Download (soglia 1 MB, .crdownload, sostituzione, pruning) ------

def test_d3_download_soglia_temp_sostituzione_e_pruning(tmp_path):
    dirs = [str(tmp_path)]
    w = FileWatcher(bus=None, watched_dirs=dirs)  # usa config.WATCHED_MIN_BYTES (1_000_000)

    piccolo = tmp_path / "nota.txt"
    piccolo.write_bytes(b"ciao")
    temp = tmp_path / "archivio.zip.crdownload"
    temp.write_bytes(b"x" * 1_200_000)
    assert w._scan_once(dirs) == []

    # Rinominato in .zip finale >= 1 MB -> richiede 2 scan stabili -> 1 solo avviso
    finale = tmp_path / "archivio.zip"
    temp.rename(finale)
    assert w._scan_once(dirs) == []
    ready = w._scan_once(dirs)
    assert len(ready) == 1
    assert "Download finito: archivio.zip, 1 megabyte." == ready[0][1]

    # Sostituzione file con dimensione diversa -> riannunciato
    finale.write_bytes(b"y" * 2_000_000)
    assert w._scan_once(dirs) == []
    ready2 = w._scan_once(dirs)
    assert len(ready2) == 1 and "2 megabyte" in ready2[0][1]

    # Rimozione -> potato da _announced e _seen_sizes
    finale.unlink()
    assert w._scan_once(dirs) == []
    assert str(finale) not in w._seen_sizes
    assert not any(path == str(finale) for path, _, _ in w._announced)


# --- D4: Riepiloghi, perse_recenti, DND notturno e DND manuale -------------

def test_d4_ordine_riepilogo_overflow_e_tool_avvisi():
    pol = PolicyEngine(cooldown_seconds=0, release_stable_seconds=0)
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Download A", "key": "d1"}, source="file_watcher"), now=1.0, fonte="download")
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Chat B", "key": "c1"}, source="notifications"), now=2.0, fonte="chat")
    pol.defer(Event(Priority.WORKER_RESULT, "worker_result", {"text": "Worker C", "key": "w1"}), now=3.0)
    pol.defer(Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": "Urgente D", "key": "u1"}), now=4.0)
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Extra E", "key": "e1"}), now=5.0)
    pol.defer(Event(Priority.PROACTIVE_INFO, "proactive_notice", {"text": "Extra F", "key": "e2"}), now=6.0)

    res = pol.peek_deferred_ready(now=10.0, forza=True)
    assert res is not None
    items, summary, _ = res
    assert [it.text for it in items[:4]] == ["Urgente D", "Worker C", "Chat B", "Download A"]
    assert "e altre 2 cose: chiedimi 'cosa mi sono perso'" in summary

    pol.commit_deferred(items, record=False, now=10.0)
    state.policy_ref = pol
    out = tools.avvisi("recenti")
    assert "Extra E" in out and "Extra F" in out


@pytest.mark.parametrize(
    ("hour", "minute", "atteso"),
    [(23, 45, True), (2, 0, True), (7, 59, True), (8, 0, False), (14, 0, False)],
)
def test_d4_dnd_orari_mezzanotte_e_manuale(monkeypatch, hour, minute, atteso):
    monkeypatch.setattr(config, "DND_ORARI", [("23:30", "08:00")])
    pol = PolicyEngine()
    dt = datetime(2026, 12, 7, hour, minute)
    assert pol.is_dnd_active(now_dt=dt) is atteso

    # DND manuale -> urgente diventa SUONO_E_CODA, tooltip segnala, minuti=0 toglie
    monkeypatch.setattr(config, "DND_ORARI", [])
    assert "attivo" in tools.non_disturbare(30)
    assert pol.come_consegnare(Priority.PROACTIVE_URGENT, now_dt=datetime(2026, 12, 7, 14, 0)) == Consegna.SUONO_E_CODA
    tip = tray.componi_tooltip(state.AgentPhase.IDLE, False, False, False, [], dnd_attivo=True)
    assert "Non disturbare" in tip
    assert "disattivato" in tools.non_disturbare(0)
    assert state.dnd_fino_a is None


# --- D5: Batteria e rete ---------------------------------------------------

def test_d5_batteria_desktop_scarica_singola_e_rete(monkeypatch):
    w = ContextWatcher(bus=None)
    monkeypatch.setattr(cw.psutil, "sensors_battery", lambda: None)
    assert w._check_battery() == []  # desktop

    bat = [NS(percent=12, power_plugged=False)]
    monkeypatch.setattr(cw.psutil, "sensors_battery", lambda: bat[0])
    assert len(w._check_battery()) == 1
    assert w._check_battery() == []  # niente spam
    bat[0] = NS(percent=35, power_plugged=False)
    assert w._check_battery() == []  # riarmata
    bat[0] = NS(percent=10, power_plugged=False)
    assert len(w._check_battery()) == 1

    # Rete NON deve girare dentro snapshot_pc_state()
    probe_calls = []
    monkeypatch.setattr(cw, "_probe_rete", lambda: probe_calls.append(True) or True)
    monkeypatch.setattr(cw, "_finestra_attiva", lambda: (0, "", "", False))
    monkeypatch.setattr(cw, "_is_mic_in_use_by_others", lambda: False)
    cw.snapshot_pc_state()
    assert probe_calls == []

    # Offline >= 60s -> avviso + state.rete_ok=False; rientro dopo >5 min -> avviso
    net_state = [False]
    monkeypatch.setattr(cw, "_probe_rete", lambda: net_state[0])
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(live, "_chiave_errata", False)
    assert w._check_network(now=100.0) == []
    assert state.rete_ok is False
    assert live.motivo_non_disponibile() == "Sono senza rete."
    down = w._check_network(now=165.0)
    assert down == [("sys_net_down", "Sono offline.")]

    net_state[0] = True
    back = w._check_network(now=500.0)
    assert state.rete_ok is True
    assert back == [("sys_net_back", "Rete tornata.")]
