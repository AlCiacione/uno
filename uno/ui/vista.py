"""Funzione pura di scelta vista (regole priorita' di bordo luminoso e isola)."""
from dataclasses import dataclass

from ..core.state import AgentPhase
from .disegno import COLORI_DEFAULT, VistaIsola


@dataclass(frozen=True)
class Condizione:
    """Condizione attiva passata a scegli_vista."""

    codice: str
    livello: str  # "errore" | "avviso" | "info"
    testo: str
    da_quando: float
    ora_testo: str = ""


@dataclass(frozen=True)
class Vista:
    """Stato visivo risultante per bordo e isola."""

    bordo_stato: str   # "spento" | "ascolto" | "pensa" | "parla"
    bordo_volume: str  # "nessuno" | "mic" | "tts"
    isola: VistaIsola | None


def _bordo_da_fase(
    phase: AgentPhase,
    condizioni: list[Condizione],
    tool_in_corso: bool,
    tts_level: float,
) -> tuple[str, str]:
    if any(c.codice == "mic_assente" for c in condizioni):
        return "spento", "nessuno"
    if phase == AgentPhase.LISTENING:
        return "ascolto", "mic"
    if phase == AgentPhase.THINKING:
        return "pensa", "nessuno"
    if phase == AgentPhase.SPEAKING:
        if tool_in_corso and tts_level < 0.015:
            return "pensa", "nessuno"
        return "parla", "tts"
    return "spento", "nessuno"


def _isola_da_regole(
    phase: AgentPhase,
    condizioni: list[Condizione],
    wyhiwr_attivo: bool,
    sottotitolo: str,
    sottotitolo_ts: float,
    fine_parla_ts: float,
    is_fullscreen: bool,
    ora: float,
    testo_utente: str,
    mostra_sottotitoli: bool,
    isola_in_ascolto: bool,
    pal: dict,
) -> VistaIsola | None:
    if wyhiwr_attivo:
        return VistaIsola("estesa", "conferma", pal["conferma"], "Conferma richiesta")

    errore = next((c for c in condizioni if c.livello == "errore"), None)
    if errore is not None:
        modo = "estesa" if (ora - errore.da_quando) < 5.0 else "compatta"
        testo = f"{errore.testo} · {errore.ora_testo}" if errore.ora_testo else errore.testo
        return VistaIsola(modo, "punto", pal["errore"], testo)

    mic_off = next((c for c in condizioni if c.codice == "mic_off"), None)
    if mic_off is not None:
        modo = "estesa" if (ora - mic_off.da_quando) < 3.0 else "compatta"
        return VistaIsola(modo, "mic_off", pal["errore"], "Microfono spento")

    avviso = next((c for c in condizioni if c.livello == "avviso"), None)
    if avviso is not None:
        modo = "estesa" if (ora - avviso.da_quando) < 5.0 else "compatta"
        testo = f"{avviso.testo} · {avviso.ora_testo}" if avviso.ora_testo else avviso.testo
        return VistaIsola(modo, "punto", pal["avviso"], testo)

    if not is_fullscreen and mostra_sottotitoli:
        if sottotitolo and (phase == AgentPhase.SPEAKING or (ora - max(fine_parla_ts, sottotitolo_ts)) <= 2.0):
            return VistaIsola("estesa", "parla", pal["parla"], sottotitolo)
        if isola_in_ascolto and phase == AgentPhase.LISTENING and testo_utente:
            return VistaIsola("estesa", "punto", pal["ascolto"], testo_utente)

    return None


def scegli_vista(
    phase: AgentPhase,
    condizioni: list[Condizione],
    wyhiwr_attivo: bool,
    sottotitolo: str,
    sottotitolo_ts: float,
    fine_parla_ts: float,
    tool_in_corso: bool,
    tts_level: float,
    is_fullscreen: bool,
    ora: float,
    *,
    testo_utente: str = "",
    mostra_sottotitoli: bool = True,
    isola_in_ascolto: bool = False,
    colori: dict | None = None,
) -> Vista:
    """Seleziona stato del bordo e contenuto dell'isola secondo le regole di priorita'."""
    pal = colori or COLORI_DEFAULT
    bordo_stato, bordo_volume = _bordo_da_fase(phase, condizioni, tool_in_corso, tts_level)
    isola_vista = _isola_da_regole(
        phase, condizioni, wyhiwr_attivo, sottotitolo, sottotitolo_ts, fine_parla_ts,
        is_fullscreen, ora, testo_utente, mostra_sottotitoli, isola_in_ascolto, pal,
    )
    return Vista(bordo_stato=bordo_stato, bordo_volume=bordo_volume, isola=isola_vista)
