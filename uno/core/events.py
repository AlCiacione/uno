"""Event Bus asincrono con coda a priorita' per il core UNO 3.0."""
import asyncio
from dataclasses import dataclass, field
from enum import IntEnum
import itertools
import threading
import time


class Priority(IntEnum):
    CRITICAL_STOP = 0
    USER_VOICE = 10
    USER_REMOTE = 15
    WORKER_RESULT = 20
    PROACTIVE_URGENT = 30
    PROACTIVE_INFO = 40
    GATEKEEPER_TICK = 50
    SYSTEM = 60


_seq_lock = threading.Lock()
_seq_counter = itertools.count(1)


def _next_seq() -> int:
    with _seq_lock:
        return next(_seq_counter)


@dataclass(order=True)
class Event:
    priority: int
    seq: int = field(init=False, default_factory=_next_seq)
    kind: str = field(compare=False)
    payload: dict = field(default_factory=dict, compare=False)
    ts: float = field(default_factory=time.monotonic, compare=False)
    source: str = field(default="", compare=False)


class EventBus:
    """Wrapper thread-safe su asyncio.PriorityQueue per il thread uno-core."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self._loop = loop
        self._queue: asyncio.PriorityQueue[Event] | None = (
            asyncio.PriorityQueue() if loop is not None else None
        )

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        if self._queue is None:
            self._queue = asyncio.PriorityQueue()

    async def publish(self, event: Event) -> None:
        if self._queue is None:
            self._queue = asyncio.PriorityQueue()
        await self._queue.put(event)

    async def emit(
        self,
        priority: int,
        kind: str,
        payload: dict | None = None,
        source: str = "",
    ) -> Event:
        ev = Event(priority=priority, kind=kind, payload=payload or {}, source=source)
        await self.publish(ev)
        return ev

    def publish_threadsafe(self, event: Event) -> bool:
        loop = self._loop
        q = self._queue
        if loop is None or q is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(q.put_nowait, event)
            return True
        except RuntimeError:
            return False

    def emit_threadsafe(
        self,
        priority: int,
        kind: str,
        payload: dict | None = None,
        source: str = "",
    ) -> bool:
        ev = Event(priority=priority, kind=kind, payload=payload or {}, source=source)
        return self.publish_threadsafe(ev)

    async def get(self) -> Event:
        if self._queue is None:
            self._queue = asyncio.PriorityQueue()
        return await self._queue.get()

    def qsize(self) -> int:
        return self._queue.qsize() if self._queue is not None else 0
