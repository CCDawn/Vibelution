"""Thread-safe queue shared by the session and session-index event streams."""

from __future__ import annotations

import asyncio
import queue
from typing import Any

from core.web.server_shutdown import register_async_shutdown_event, server_shutdown_requested


class AsyncSessionStreamSubscriber(queue.Queue[dict[str, Any]]):
    """Bounded subscriber queue that wakes one async SSE consumer from any thread."""

    def __init__(self, *, maxsize: int, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(maxsize=maxsize)
        self._loop = loop
        self._ready = asyncio.Event()
        self._unregister_shutdown = register_async_shutdown_event(self._ready, loop=loop)

    def close(self) -> None:
        self._unregister_shutdown()

    def put_nowait(self, item: dict[str, Any]) -> None:
        super().put_nowait(item)
        try:
            self._loop.call_soon_threadsafe(self._ready.set)
        except RuntimeError:
            # The HTTP client can disconnect while a worker is publishing its
            # last snapshot. The queue is unregistered by the stream finally.
            return

    async def get_async(self, *, timeout: float) -> dict[str, Any] | None:
        while True:
            if server_shutdown_requested():
                return None
            try:
                return self.get_nowait()
            except queue.Empty:
                pass

            self._ready.clear()
            if server_shutdown_requested():
                return None
            # Close the clear/await race: a publisher may have enqueued after
            # the first empty read but before the readiness flag was cleared.
            try:
                return self.get_nowait()
            except queue.Empty:
                pass

            try:
                await asyncio.wait_for(self._ready.wait(), timeout=timeout)
            except TimeoutError:
                if server_shutdown_requested():
                    return None
                raise
            if server_shutdown_requested():
                return None
