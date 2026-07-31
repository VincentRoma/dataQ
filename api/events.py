"""Thread-to-event-loop fan-out used by both the QA runner and the transfer job.

Work happens on worker threads; SSE subscribers live on the asyncio loop. This
bridges the two without letting a stalled browser tab block a worker.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue]] = {}
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, topic: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subscribers.setdefault(topic, []).append(queue)
        return queue

    def unsubscribe(self, topic: str, queue: asyncio.Queue) -> None:
        with self._lock:
            queues = self._subscribers.get(topic, [])
            if queue in queues:
                queues.remove(queue)
            if not queues:
                self._subscribers.pop(topic, None)

    def publish(self, topic: str, event: dict[str, Any]) -> None:
        event = {**event, "ts": now_iso()}
        with self._lock:
            queues = list(self._subscribers.get(topic, []))
        if not queues or self._loop is None:
            return

        def deliver() -> None:
            for queue in queues:
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    pass  # A stalled subscriber must not block the worker.

        try:
            self._loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            pass  # Loop is shutting down.
