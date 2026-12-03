"""Test offline per uno.daemon.notifications."""
import asyncio
import sqlite3

import pytest

from uno.core.events import EventBus, Priority
from uno.daemon import notifications as notif
from uno.daemon.notifications import NotificationsWatcher, is_app_whitelisted


@pytest.mark.parametrize(
    ("app_name", "whitelist", "expected"),
    [
        ("WhatsApp", [], False),
        ("WhatsApp.Desktop", ["WhatsApp", "Telegram"], True),
        ("  telegram  ", ["  WhatsApp ", "TELEGRAM"], True),
        ("Spotify", ["WhatsApp", "Telegram"], False),
        ("", ["WhatsApp"], False),
    ],
)
def test_is_app_whitelisted(app_name, whitelist, expected):
    assert is_app_whitelisted(app_name, whitelist) is expected


def _create_wpn_db(db_path, rows):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE NotificationHandler (RecordId INTEGER PRIMARY KEY, PrimaryId TEXT)"
        )
        conn.execute(
            "CREATE TABLE Notification (Id INTEGER PRIMARY KEY, HandlerId INTEGER, ArrivalTime INTEGER, Payload TEXT)"
        )
        handlers = {}
        for idx, (nid, handler_name, arrival, payload) in enumerate(rows, start=1):
            if handler_name not in handlers:
                hid = len(handlers) + 1
                handlers[handler_name] = hid
                conn.execute("INSERT INTO NotificationHandler VALUES (?, ?)", (hid, handler_name))
            conn.execute(
                "INSERT INTO Notification VALUES (?, ?, ?, ?)",
                (nid, handlers[handler_name], arrival, payload),
            )
        conn.commit()
    finally:
        conn.close()


def test_read_wpndatabase_since_reads_sqlite_and_advances_cursor(tmp_path, monkeypatch):
    db_file = tmp_path / "wpndatabase.db"
    _create_wpn_db(
        db_file,
        [
            (1, "WhatsApp", 100, "old"),
            (2, "Telegram", 200, "new1"),
            (3, "Spotify", 250, "new2"),
        ],
    )
    monkeypatch.setattr(notif, "_wpn_db_path", lambda: str(db_file))

    max_ts, items = notif._read_wpndatabase_since(100)
    assert max_ts == 250
    assert [app for app, _ in items] == ["Telegram", "Spotify"]

    # Nessuna nuova notifica oltre 250.
    max_ts2, items2 = notif._read_wpndatabase_since(max_ts)
    assert max_ts2 == 250
    assert items2 == []


async def test_notifications_watcher_filters_by_whitelist_and_ignores_old(tmp_path, monkeypatch):
    db_file = tmp_path / "wpndatabase.db"
    _create_wpn_db(db_file, [(1, "WhatsApp", 100, "vecchia")])
    monkeypatch.setattr(notif, "_wpn_db_path", lambda: str(db_file))

    bus = EventBus(asyncio.get_running_loop())
    watcher = NotificationsWatcher(bus=bus, whitelist=["WhatsApp"], poll_seconds=0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))

    try:
        # Attende che il cursore iniziale (100) venga acquisito.
        await asyncio.sleep(0.06)
        assert bus.qsize() == 0

        # Inserisce una notifica non whitelisted e una whitelisted.
        conn = sqlite3.connect(db_file)
        try:
            conn.execute("INSERT INTO NotificationHandler VALUES (99, 'Spotify')")
            conn.execute("INSERT INTO Notification VALUES (2, 99, 200, 'skip')")
            conn.execute("INSERT INTO Notification VALUES (3, 1, 210, 'msg')")
            conn.commit()
        finally:
            conn.close()

        ev = await asyncio.wait_for(bus.get(), timeout=1.0)
        assert ev.kind == "proactive_notice"
        assert ev.priority == Priority.PROACTIVE_INFO
        assert ev.source == "notifications"
        assert "WhatsApp" in ev.payload["text"]
        assert bus.qsize() == 0
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=1.0)


async def test_notifications_watcher_skips_unchanged_db_and_survives_errors(tmp_path, monkeypatch):
    db_file = tmp_path / "wpndatabase.db"
    _create_wpn_db(db_file, [(1, "WhatsApp", 100, "vecchia")])
    monkeypatch.setattr(notif, "_wpn_db_path", lambda: str(db_file))

    calls = 0
    real_read = notif._read_wpndatabase_since
    fail_once = {"done": False}
    sig_val = [(1, 1)]
    monkeypatch.setattr(notif, "_wpn_signature", lambda _p: sig_val[0])

    def wrapped_read(since):
        nonlocal calls
        calls += 1
        if calls == 2 and not fail_once["done"]:
            fail_once["done"] = True
            raise PermissionError("file locked")
        return real_read(since)

    monkeypatch.setattr(notif, "_read_wpndatabase_since", wrapped_read)

    bus = EventBus(asyncio.get_running_loop())
    watcher = NotificationsWatcher(bus=bus, whitelist=["WhatsApp"], poll_seconds=0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(watcher.run(stop))

    try:
        await asyncio.sleep(0.06)
        conn = sqlite3.connect(db_file)
        try:
            conn.execute("INSERT INTO Notification VALUES (2, 1, 200, 'msg')")
            conn.commit()
        finally:
            conn.close()

        # Prima lettura fallisce (PermissionError), la seconda con firma nuova legge e recupera.
        sig_val[0] = (2, 2)
        ev = await asyncio.wait_for(bus.get(), timeout=1.0)
        assert "WhatsApp" in ev.payload["text"]
        assert fail_once["done"] is True
        # Poll successivi con firma invariata non devono rileggere il DB.
        calls_before = calls
        await asyncio.sleep(0.06)
        assert calls == calls_before
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=1.0)
