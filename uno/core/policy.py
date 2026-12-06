"""Policy Engine per UNO 3.0: DND, cooldown globale, regole consegna e coda differita."""
from dataclasses import dataclass
from enum import Enum
import math
import time

from .. import config
from ..logging_setup import logger
from . import state
from .events import Event, Priority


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
        self._last_info_spoken_at: float | None = None
        self._dnd_free_since: float | None = None

    def is_dnd_active(
        self,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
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
        )

    def _cooldown_ok(self, priority: int, now: float) -> bool:
        if priority <= Priority.PROACTIVE_URGENT:
            return True
        if self._last_info_spoken_at is None:
            return True
        return (now - self._last_info_spoken_at) >= self.cooldown_seconds

    def come_consegnare(
        self,
        priority: int,
        *,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        conversazione: bool = False,
        now: float | None = None,
    ) -> Consegna:
        now = time.monotonic() if now is None else now
        pc = state.pc_state if pc_state is None else pc_state
        ph = state.phase if phase is None else phase
        mu = state.muted if muted is None else muted
        urgente = int(priority) == Priority.PROACTIVE_URGENT

        if mu or pc.attivita == "bloccato":
            return Consegna.CODA
        if urgente:
            if pc.mic_in_use_by_others:
                return Consegna.SUONO_E_CODA
            if conversazione:
                return Consegna.IN_CONVERSAZIONE
            if ph != state.AgentPhase.IDLE:
                return Consegna.CODA
            return Consegna.VOCE
        if self.is_dnd_active(pc_state=pc, phase=ph, muted=mu) or conversazione:
            return Consegna.CODA
        return Consegna.VOCE if self._cooldown_ok(priority, now) else Consegna.CODA

    def can_speak_now(
        self,
        priority: int,
        now: float | None = None,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
    ) -> tuple[bool, str]:
        now = time.monotonic() if now is None else now
        if self.is_dnd_active(pc_state=pc_state, phase=phase, muted=muted):
            self._dnd_free_since = None
            return False, "dnd"
        if not self._cooldown_ok(priority, now):
            return False, "cooldown"
        return True, "ok"

    def defer(self, event: Event, now: float | None = None, *, suonato: bool = False) -> None:
        now = time.monotonic() if now is None else now
        text = str((event.payload or {}).get("text") or "").strip()
        if not text:
            return
        prio = int(event.priority)
        key = str((event.payload or {}).get("key") or f"{event.kind}:{text[:40]}")
        prev = self._deferred.get(key)
        expires_at = math.inf if prio == Priority.PROACTIVE_URGENT else (now + self.defer_ttl_seconds)
        self._deferred[key] = DeferredNotice(
            key=key,
            text=text,
            priority=prio,
            created_at=now,
            expires_at=expires_at,
            suonato=bool(suonato or (prev is not None and prev.suonato)),
        )

    def record_spoken(self, priority: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if priority > Priority.PROACTIVE_URGENT:
            self._last_info_spoken_at = now

    def deferred_count(self) -> int:
        return len(self._deferred)

    def peek_deferred_ready(
        self,
        now: float | None = None,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        *,
        forza: bool = False,
    ) -> tuple[list[DeferredNotice], str, int] | None:
        now = time.monotonic() if now is None else now
        pc = state.pc_state if pc_state is None else pc_state
        ph = state.phase if phase is None else phase
        mu = state.muted if muted is None else muted

        expired = [k for k, v in self._deferred.items() if now > v.expires_at]
        for k in expired:
            v = self._deferred.pop(k)
            logger.info(f"[POLICY] avviso scaduto ({v.key}): {v.text[:80]}")

        if mu or pc.attivita == "bloccato" or ph != state.AgentPhase.IDLE or pc.mic_in_use_by_others:
            self._dnd_free_since = None
            return None

        if pc.is_fullscreen:
            eligible = [item for item in self._deferred.values() if item.priority == Priority.PROACTIVE_URGENT]
            if not eligible:
                self._dnd_free_since = None
                return None
        else:
            eligible = [item for item in self._deferred.values() if self._cooldown_ok(item.priority, now)]

        if not forza:
            if self._dnd_free_since is None:
                self._dnd_free_since = now
                return None
            if (now - self._dnd_free_since) < self.release_stable_seconds:
                return None

        if not eligible:
            return None

        eligible.sort(key=lambda x: (0 if x.priority == Priority.PROACTIVE_URGENT else 1, x.priority, x.created_at))
        ready = eligible[:4]
        max_prio = max(item.priority for item in ready)
        if len(ready) == 1:
            summary = ready[0].text
        else:
            joined = "; ".join(item.text.rstrip(".") for item in ready)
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
        if record and items:
            self.record_spoken(max(item.priority for item in items), now=now)

    def check_deferred_ready(
        self,
        now: float | None = None,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
        *,
        forza: bool = False,
    ) -> str | None:
        now = time.monotonic() if now is None else now
        res = self.peek_deferred_ready(
            now=now, pc_state=pc_state, phase=phase, muted=muted, forza=forza
        )
        if res is None:
            return None
        items, summary, _ = res
        self.commit_deferred(items, record=True, now=now)
        return summary
