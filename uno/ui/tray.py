"""Icona nell'area di notifica (tray) di Windows con menu e tooltip di stato."""
from datetime import datetime, timedelta
from functools import lru_cache
import os
import time

from PIL import Image, ImageDraw
import pystray

from .. import config
from ..core import state
from ..core.events import Priority
from ..core.state import AgentPhase
from ..logging_setup import logger
from .vista import Condizione

_FASE_LABEL = {
    AgentPhase.IDLE: "A riposo",
    AgentPhase.LISTENING: "In ascolto",
    AgentPhase.THINKING: "Sto pensando",
    AgentPhase.SPEAKING: "Parla",
    AgentPhase.CONFIRMING: "Conferma richiesta",
}


@lru_cache(maxsize=8)
def disegna_icona_tray(chiave: str) -> Image.Image:
    """Disegna l'icona tray 32x32 RGBA (3x supersampling -> LANCZOS)."""
    ss = 3
    s = 32 * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    grigio = (0x8E, 0x8E, 0x93, 255)
    rosso = (0xFF, 0x3B, 0x30, 255)
    arancio = (0xFF, 0x98, 0x00, 255)

    pad = 5 * ss
    col = rosso if chiave == "mic_off" else grigio
    d.ellipse([pad, pad, s - pad, s - pad], outline=col, width=3 * ss)

    if chiave in ("muto", "mic_off"):
        off = 7 * ss
        d.line([off, s - off, s - off, off], fill=col, width=3 * ss)
    elif chiave in ("errore", "avviso"):
        bcol = rosso if chiave == "errore" else arancio
        r = 5 * ss
        cx, cy = s - 7 * ss, 7 * ss
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=bcol)

    return img.resize((32, 32), Image.Resampling.LANCZOS)


def chiave_icona(muted: bool, mic_off: bool, mic_assente: bool, condizioni: list[Condizione]) -> str:
    """Determina la variante grafica dell'icona tray."""
    if mic_off or mic_assente:
        return "mic_off"
    if any(c.livello == "errore" for c in condizioni):
        return "errore"
    if muted:
        return "muto"
    if any(c.livello == "avviso" for c in condizioni):
        return "avviso"
    return "riposo"


def componi_tooltip(
    phase: AgentPhase,
    muted: bool,
    mic_off: bool,
    mic_assente: bool,
    condizioni: list[Condizione],
    *,
    dnd_attivo: bool = False,
) -> str:
    """Costruisce il tooltip tray troncato entro il limite Win32 (120 char)."""
    parti: list[str] = []
    visti: set[str] = set()
    for c in condizioni:
        if c.codice in visti:
            continue
        visti.add(c.codice)
        voce = f"{c.testo} ({c.ora_testo})" if c.ora_testo else c.testo
        parti.append(voce)
    if mic_assente and "mic_assente" not in visti:
        parti.append("Microfono assente")
    if mic_off and "mic_off" not in visti:
        parti.append("Microfono spento")
    if muted:
        parti.append("Muto")
    if dnd_attivo:
        parti.append("Non disturbare")
    if not parti:
        stato_txt = _FASE_LABEL.get(phase, "")
        testo = f"UNO · {stato_txt}" if stato_txt else "UNO"
    else:
        testo = "UNO · " + "; ".join(parti)
    if len(testo) > 120:
        return testo[:119] + "…"
    return testo


def _toggle_muto(_icon=None, _item=None) -> None:
    state.muted = not state.muted


def _toggle_mic(_icon=None, _item=None) -> None:
    if state.event_bus is not None:
        state.event_bus.emit_threadsafe(Priority.USER_VOICE, "mic_toggle", source="tray")
    else:
        state.mic_off = not state.mic_off


def _dnd_ora(_icon=None, _item=None) -> None:
    state.dnd_fino_a = time.time() + 3600.0


def _dnd_domani(_icon=None, _item=None) -> None:
    ora = datetime.now()
    domani = (ora + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    if ora.hour < 8:
        domani = ora.replace(hour=8, minute=0, second=0, microsecond=0)
    state.dnd_fino_a = domani.timestamp()


def _dnd_togli(_icon=None, _item=None) -> None:
    state.dnd_fino_a = None


def _ferma_tutto(_icon=None, _item=None) -> None:
    from ..core.orchestrator import richiedi_arresto_emergenza

    richiedi_arresto_emergenza(state.event_bus)


class TrayIcon:
    """Gestisce l'icona di sistema pystray su thread separato."""

    def __init__(self, ui_app) -> None:
        self._ui = ui_app
        self._last_key: str | None = None
        self._last_tip: str | None = None
        self._stopped = False

        menu = pystray.Menu(
            pystray.MenuItem(
                "Muto",
                _toggle_muto,
                checked=lambda _item: bool(state.muted),
            ),
            pystray.MenuItem(
                "Microfono spento",
                _toggle_mic,
                checked=lambda _item: bool(state.mic_off),
            ),
            pystray.MenuItem(
                "Non disturbare",
                pystray.Menu(
                    pystray.MenuItem("1 ora", _dnd_ora),
                    pystray.MenuItem("Fino a domani mattina", _dnd_domani),
                    pystray.MenuItem("Togli", _dnd_togli),
                ),
                checked=lambda _item: bool(state.dnd_fino_a and time.time() < state.dnd_fino_a),
            ),
            pystray.MenuItem(
                "Microfono…",
                lambda _i, _it: self._ui.esegui_su_ui(self._ui._apri_scelta_microfono),
            ),
            pystray.MenuItem(
                "Ultimo turno…",
                lambda _i, _it: self._ui.esegui_su_ui(self._ui._apri_ultimo_turno),
            ),
            pystray.MenuItem(
                "Ferma tutto",
                _ferma_tutto,
            ),
            pystray.MenuItem(
                "Comandi consentiti…",
                lambda _i, _it: self._ui.esegui_su_ui(self._ui._apri_comandi_consentiti),
            ),
            pystray.MenuItem(
                "Apri log",
                lambda _i, _it: os.startfile(config.LOG_DIR),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Riavvia",
                lambda _i, _it: self._ui.esegui_su_ui(self._ui._riavvia),
            ),
            pystray.MenuItem(
                "Esci",
                lambda _i, _it: self._ui.esegui_su_ui(self._ui._quit),
            ),
        )
        self._icon = pystray.Icon("UNO", disegna_icona_tray("riposo"), "UNO", menu=menu)

    def start(self) -> None:
        try:
            self._icon.run_detached()
        except Exception as e:
            logger.warning(f"[UI] avvio tray fallito: {e}")

    def aggiorna(self, phase: AgentPhase, condizioni: list[Condizione]) -> None:
        if self._stopped:
            return
        key = chiave_icona(state.muted, state.mic_off, state.mic_assente, condizioni)
        dnd = bool(state.dnd_fino_a and time.time() < state.dnd_fino_a)
        tip = componi_tooltip(phase, state.muted, state.mic_off, state.mic_assente, condizioni, dnd_attivo=dnd)
        if key != self._last_key:
            try:
                self._icon.icon = disegna_icona_tray(key)
                self._last_key = key
            except Exception:
                pass
        if tip != self._last_tip:
            try:
                self._icon.title = tip
                self._last_tip = tip
            except Exception:
                pass

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self._icon.stop()
        except Exception:
            pass
