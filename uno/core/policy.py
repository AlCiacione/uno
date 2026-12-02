"""Policy Engine per UNO 3.0: DND, cooldown globale, coda differita e Gatekeeper NO_OP."""
from dataclasses import dataclass
from datetime import date
import json
import os
import time

from .. import config
from . import state
from .events import Event, Priority
from ..logging_setup import logger


@dataclass
class DeferredNotice:
    key: str
    text: str
    priority: int
    created_at: float
    expires_at: float


def build_pc_snapshot(pc: state.PCState | None = None) -> str:
    """Snapshot testuale compatto e sanitizzato di PCState (~100-180 token)."""
    pc = pc or state.pc_state
    proc = pc.active_process or "nessuno"
    title = pc.active_window_title or "nessuno"
    return (
        f"processo={proc}; finestra={title}; fullscreen={pc.is_fullscreen}; "
        f"mic_altri={pc.mic_in_use_by_others}; cpu={pc.cpu_pct:.0f}%; "
        f"ram={pc.ram_pct:.0f}%; idle={pc.idle_seconds:.0f}s"
    )


class PolicyEngine:
    """Regola quando UNO puo' intervenire proattivamente senza disturbare."""

    def __init__(
        self,
        cooldown_seconds: float | None = None,
        defer_ttl_seconds: float | None = None,
        release_stable_seconds: float | None = None,
        gatekeeper_file: str | None = None,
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
        self.gatekeeper_file = gatekeeper_file or config.GATEKEEPER_FILE

        self._deferred: dict[str, DeferredNotice] = {}
        self._last_info_spoken_at: float | None = None
        self._dnd_free_since: float | None = None
        self._last_gatekeeper_at: float | None = None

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

        for item in ready:
            self._deferred.pop(item.key, None)

        max_prio = max(item.priority for item in ready)
        self.record_spoken(max_prio, now=now)

        if len(ready) == 1:
            return ready[0].text
        joined = "; ".join(item.text.rstrip(".") for item in ready[:4])
        return f"Mentre eri occupato: {joined}."

    # --- Gatekeeper NO_OP -------------------------------------------------
    def _read_gatekeeper_count(self) -> tuple[str, int]:
        today = date.today().isoformat()
        if not os.path.isfile(self.gatekeeper_file):
            return today, 0
        try:
            with open(self.gatekeeper_file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("date") == today:
                return today, int(data.get("count", 0))
        except Exception:
            pass
        return today, 0

    def _increment_gatekeeper_count(self) -> int:
        today, count = self._read_gatekeeper_count()
        new_count = count + 1
        os.makedirs(os.path.dirname(self.gatekeeper_file), exist_ok=True)
        tmp = self.gatekeeper_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": today, "count": new_count}, f)
        os.replace(tmp, self.gatekeeper_file)
        return new_count

    def gatekeeper_can_run(self, now: float | None = None) -> bool:
        if not config.GATEKEEPER_ENABLED:
            return False
        now = time.monotonic() if now is None else now
        if self._last_gatekeeper_at is not None:
            if (now - self._last_gatekeeper_at) < config.GATEKEEPER_MIN_INTERVAL_SECONDS:
                return False
        _, count = self._read_gatekeeper_count()
        return count < config.GATEKEEPER_MAX_PER_DAY

    def evaluate_gatekeeper(
        self,
        pc_state: state.PCState | None = None,
        call_llm=None,
        now: float | None = None,
    ) -> str | None:
        now = time.monotonic() if now is None else now
        if not self.gatekeeper_can_run(now=now):
            return None
        snapshot = build_pc_snapshot(pc_state)
        self._last_gatekeeper_at = now
        self._increment_gatekeeper_count()
        if call_llm is None:
            call_llm = _default_gatekeeper_llm
        try:
            reply = (call_llm(snapshot) or "").strip()
        except Exception as e:
            logger.debug(f"[GATEKEEPER] chiamata fallita: {e}")
            return None
        if not reply or reply.upper() == "NO_OP":
            return None
        return reply


def _default_gatekeeper_llm(snapshot: str) -> str:
    from .. import providers

    prompt = (
        "Sei il filtro silenzioso di UNO. Stato PC: "
        f"{snapshot}\n"
        "Rispondi esattamente NO_OP salvo un motivo concreto e utile per intervenire ora. "
        "Se intervieni, scrivi una sola frase breve in italiano senza markdown."
    )
    if config.LLM_PROVIDER == "deepseek" and providers.deepseek is not None:
        client, model = providers.deepseek, config.DEEPSEEK_MODEL
    elif providers.groq is not None:
        client, model = providers.groq, config.GROQ_MODEL_FALLBACK or config.GROQ_MODEL
    else:
        return "NO_OP"
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=80,
    )
    return (resp.choices[0].message.content or "NO_OP").strip()
