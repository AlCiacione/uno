"""Policy Engine per UNO 3.0: DND, cooldown globale e coda differita."""
from dataclasses import dataclass
import time

from .. import config
from . import state
from .events import Event, Priority


@dataclass
class DeferredNotice:
    key: str
    text: str
    priority: int
    created_at: float
    expires_at: float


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
        return bool(pc.is_fullscreen or pc.mic_in_use_by_others or mu or ph != state.AgentPhase.IDLE)

    def _cooldown_ok(self, priority: int, now: float) -> bool:
        if priority <= Priority.PROACTIVE_URGENT:
            return True
        if self._last_info_spoken_at is None:
            return True
        return (now - self._last_info_spoken_at) >= self.cooldown_seconds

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

    def defer(self, event: Event, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        text = str((event.payload or {}).get("text") or "").strip()
        if not text:
            return
        key = str((event.payload or {}).get("key") or f"{event.kind}:{text[:40]}")
        self._deferred[key] = DeferredNotice(
            key=key,
            text=text,
            priority=int(event.priority),
            created_at=now,
            expires_at=now + self.defer_ttl_seconds,
        )

    def record_spoken(self, priority: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if priority > Priority.PROACTIVE_URGENT:
            self._last_info_spoken_at = now

    def deferred_count(self) -> int:
        return len(self._deferred)

    def check_deferred_ready(
        self,
        now: float | None = None,
        pc_state: state.PCState | None = None,
        phase: state.AgentPhase | None = None,
        muted: bool | None = None,
    ) -> str | None:
        now = time.monotonic() if now is None else now
        expired = [k for k, v in self._deferred.items() if now > v.expires_at]
        for k in expired:
            del self._deferred[k]

        if self.is_dnd_active(pc_state=pc_state, phase=phase, muted=muted):
            self._dnd_free_since = None
            return None

        if self._dnd_free_since is None:
            self._dnd_free_since = now
            return None

        if (now - self._dnd_free_since) < self.release_stable_seconds:
            return None

        if not self._deferred:
            return None

        ready = [
            item
            for item in sorted(self._deferred.values(), key=lambda x: (x.priority, x.created_at))
            if self._cooldown_ok(item.priority, now)
        ]
        if not ready:
            return None

        ready = ready[:4]  # gli altri restano in coda per il giro dopo, non si perdono
        for item in ready:
            self._deferred.pop(item.key, None)

        max_prio = max(item.priority for item in ready)
        self.record_spoken(max_prio, now=now)

        if len(ready) == 1:
            return ready[0].text
        joined = "; ".join(item.text.rstrip(".") for item in ready)
        return f"Mentre eri occupato: {joined}."
