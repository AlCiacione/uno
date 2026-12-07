"""Policy Engine per UNO 3.0: DND, cooldown per fonte, fasce orarie, coda e riepiloghi."""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
import time

from .. import config
from ..logging_setup import logger
from . import state
from .events import Event, Priority

_FONTE_ORDER = {"chat": 0, "download": 1}


class Consegna(str, Enum):
    VOCE = "voce"
    IN_CONVERSAZIONE = "conv"
    SUONO_E_CODA = "suono"
    CODA = "coda"


@dataclass
class DeferredNotice:
    key: str
    text: str
    priority: int
    created_at: float
    expires_at: float
    suonato: bool = False
    fonte: str = "generale"


def _parse_hhmm(s: str) -> int:
    hh, mm = str(s).strip().split(":")
    return int(hh) * 60 + int(mm)


def _in_fascia_dnd(now_dt: datetime, fasce) -> bool:
    """True se l'ora di `now_dt` ricade in almeno una fascia (gestisce il passaggio di mezzanotte)."""
    if not fasce:
        return False
    cur = now_dt.hour * 60 + now_dt.minute
    for start_s, end_s in fasce:
        try:
            start_m, end_m = _parse_hhmm(start_s), _parse_hhmm(end_s)
        except (ValueError, AttributeError):
            continue
        if start_m <= end_m:
            if start_m <= cur < end_m:
                return True
        else:
            if cur >= start_m or cur < end_m:
                return True
    return False


def _dnd_manuale_attivo(now_wall: float | None = None) -> bool:
    until = state.dnd_fino_a
    if until is None:
        return False
    t = time.time() if now_wall is None else now_wall
    if t >= until:
        state.dnd_fino_a = None
        return False
    return True


class PolicyEngine:
    """Regola quando UNO puo' intervenire proattivamente senza disturbare."""

    def __init__(
        self,
        cooldown_seconds: float | None = None,
        defer_ttl_seconds: float | None = None,
        release_stable_seconds: float | None = None,
    ):
        self.cooldown_seconds = (
            config.PROACTIVE_COOLDOWN_SECONDS if cooldown_seconds is None else cooldown_seconds
        )
        self.defer_ttl_seconds = (
            config.PROACTIVE_DEFER_TTL_SECONDS if defer_ttl_seconds is None else defer_ttl_seconds
        )
        self.release_stable_seconds = (
            config.DND_RELEASE_STABLE_SECONDS
            if release_stable_seconds is None
            else release_stable_seconds
        )

        self._deferred: dict[str, DeferredNotice] = {}
        self._last_info_spoken_at: dict[str, float] = {}
        self._dnd_free_since: float | None = None

    def is_dnd_active(
        self,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        *,
        now_dt: datetime | None = None,
        now_wall: float | None = None,
    ) -> bool:
        pc = state.pc_state if pc_state is None else pc_state
        ph = state.phase if phase is None else phase
        mu = state.muted if muted is None else muted
        return bool(
            pc.is_fullscreen
            or pc.mic_in_use_by_others
            or pc.attivita == "bloccato"
            or mu
            or ph != state.AgentPhase.IDLE
            or _dnd_manuale_attivo(now_wall)
            or _in_fascia_dnd(now_dt or datetime.now(), config.DND_ORARI)
        )

    def _cooldown_ok(self, priority: int, now: float, *, fonte: str = "generale") -> bool:
        if priority <= Priority.PROACTIVE_URGENT:
            return True
        last = self._last_info_spoken_at.get(fonte or "generale")
        if last is None:
            return True
        return (now - last) >= self.cooldown_seconds

    def come_consegnare(
        self,
        priority: int,
        *,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        conversazione: bool = False,
        now: float | None = None,
        fonte: str = "generale",
        now_dt: datetime | None = None,
        now_wall: float | None = None,
    ) -> Consegna:
        now = time.monotonic() if now is None else now
        pc = state.pc_state if pc_state is None else pc_state
        ph = state.phase if phase is None else phase
        mu = state.muted if muted is None else muted
        urgente = int(priority) == Priority.PROACTIVE_URGENT
        quiet_dnd = _dnd_manuale_attivo(now_wall) or _in_fascia_dnd(now_dt or datetime.now(), config.DND_ORARI)

        if mu or pc.attivita == "bloccato":
            return Consegna.CODA
        if urgente:
            if pc.mic_in_use_by_others or quiet_dnd:
                return Consegna.SUONO_E_CODA
            if conversazione:
                return Consegna.IN_CONVERSAZIONE
            if ph != state.AgentPhase.IDLE:
                return Consegna.CODA
            return Consegna.VOCE
        if (
            self.is_dnd_active(pc_state=pc, phase=ph, muted=mu, now_dt=now_dt, now_wall=now_wall)
            or conversazione
        ):
            return Consegna.CODA
        return Consegna.VOCE if self._cooldown_ok(priority, now, fonte=fonte) else Consegna.CODA

    def defer(
        self,
        event: Event,
        now: float | None = None,
        *,
        suonato: bool = False,
        fonte: str = "generale",
    ) -> None:
        now = time.monotonic() if now is None else now
        text = str((event.payload or {}).get("text") or "").strip()
        if not text:
            return
        prio = int(event.priority)
        key = str((event.payload or {}).get("key") or f"{event.kind}:{text[:40]}")
        src_fonte = str((event.payload or {}).get("fonte") or fonte or "generale")
        prev = self._deferred.get(key)
        expires_at = math.inf if prio == Priority.PROACTIVE_URGENT else (now + self.defer_ttl_seconds)
        self._deferred[key] = DeferredNotice(
            key=key,
            text=text,
            priority=prio,
            created_at=now,
            expires_at=expires_at,
            suonato=bool(suonato or (prev is not None and prev.suonato)),
            fonte=src_fonte,
        )
        state.push_avviso_ui(len(self._deferred))

    def record_spoken(self, priority: int, now: float | None = None, *, fonte: str = "generale") -> None:
        now = time.monotonic() if now is None else now
        if priority > Priority.PROACTIVE_URGENT:
            self._last_info_spoken_at[fonte or "generale"] = now

    def perse_recenti(self) -> list[str]:
        items = sorted(
            self._deferred.values(),
            key=lambda x: (
                0 if x.priority == Priority.PROACTIVE_URGENT else 1,
                x.priority,
                _FONTE_ORDER.get(x.fonte, 2),
                x.created_at,
            ),
        )
        return [it.text for it in items]

    def peek_deferred_ready(
        self,
        now: float | None = None,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        *,
        forza: bool = False,
        now_dt: datetime | None = None,
        now_wall: float | None = None,
    ) -> tuple[list[DeferredNotice], str, int] | None:
        now = time.monotonic() if now is None else now
        pc = state.pc_state if pc_state is None else pc_state
        ph = state.phase if phase is None else phase
        mu = state.muted if muted is None else muted
        quiet_dnd = _dnd_manuale_attivo(now_wall) or _in_fascia_dnd(now_dt or datetime.now(), config.DND_ORARI)

        expired = [k for k, v in self._deferred.items() if now > v.expires_at]
        for k in expired:
            v = self._deferred.pop(k)
            logger.info(f"[POLICY] avviso scaduto ({v.key}): {v.text[:80]}")
        if expired:
            state.push_avviso_ui(len(self._deferred))

        if mu or pc.attivita == "bloccato" or quiet_dnd or ph != state.AgentPhase.IDLE or pc.mic_in_use_by_others:
            self._dnd_free_since = None
            return None

        if pc.is_fullscreen:
            eligible = [item for item in self._deferred.values() if item.priority == Priority.PROACTIVE_URGENT]
            if not eligible:
                self._dnd_free_since = None
                return None
        else:
            eligible = [
                item
                for item in self._deferred.values()
                if self._cooldown_ok(item.priority, now, fonte=item.fonte)
            ]

        if not forza:
            if self._dnd_free_since is None:
                self._dnd_free_since = now
                return None
            if (now - self._dnd_free_since) < self.release_stable_seconds:
                return None

        if not eligible:
            return None

        eligible.sort(
            key=lambda x: (
                0 if x.priority == Priority.PROACTIVE_URGENT else 1,
                x.priority,
                _FONTE_ORDER.get(x.fonte, 2),
                x.created_at,
            )
        )
        ready = eligible[:4]
        overflow = eligible[4:]
        max_prio = max(item.priority for item in ready)
        if len(ready) == 1:
            summary = ready[0].text
        else:
            joined = "; ".join(item.text.rstrip(".") for item in ready)
            if overflow:
                summary = (
                    f"Mentre eri occupato: {joined}; e altre {len(overflow)} cose: chiedimi 'cosa mi sono perso'."
                )
            else:
                summary = f"Mentre eri occupato: {joined}."
        return ready, summary, max_prio

    def commit_deferred(
        self,
        items: list[DeferredNotice],
        *,
        record: bool = False,
        now: float | None = None,
    ) -> None:
        for item in items:
            self._deferred.pop(item.key, None)
        state.push_avviso_ui(len(self._deferred))
        if record and items:
            for item in items:
                self.record_spoken(item.priority, now=now, fonte=item.fonte)
