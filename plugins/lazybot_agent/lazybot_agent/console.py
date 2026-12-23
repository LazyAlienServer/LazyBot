"""Serialize Minecraft queries until their output markers arrive, even across reconnects."""

import asyncio
import secrets
import threading
from collections import OrderedDict

from mcdreforged.api.types import Info, InfoFilter, PluginServerInterface

COMMANDS = frozenset({
    'list', 'tick query', 'tick rate',
    "script run map(player('all'),str('%s:%s',_~'name',_~'player_type'))",
    "script run t=last_tick_times();str('%.2f %.2f',reduce(t,_a+_,0)/100,sort(t):94)",
})


class _Capture:
    def __init__(self, command: str, deadline: float):
        key = 'lazybot:end_' + secrets.token_hex(12)
        self.text = f'{command}\ndata get storage {key}'
        self.marker = f'Storage {key} has the following contents: {{}}'
        self.deadline = deadline
        self.committed = False
        self.lines: list[str] | None = []
        self.ended: float | None = None
        self.timer: asyncio.TimerHandle
        self.result: asyncio.Future[dict | str] = asyncio.get_running_loop().create_future()

    def settle(self, result: dict | str) -> None:
        self.timer.cancel()
        if not self.result.done():
            self.result.set_result(result)


class Console(InfoFilter):
    """The loop owns admission and completion. A marker or process transition releases a write."""

    def __init__(self, server: PluginServerInterface, loop: asyncio.AbstractEventLoop):
        self._server = server
        self._loop = loop
        self._queue: OrderedDict[_Capture, None] = OrderedDict()
        self._active: _Capture | None = None
        self._guard = threading.Lock()

    def filter_server_info(self, info: Info) -> bool:
        """On MCDR's main thread, hide only the exact marker and hand completed lines to the loop."""
        if not info.is_from_server or info.is_player or info.content is None:
            return True
        with self._guard:
            capture = self._active
            if not capture or not capture.committed or capture.ended is not None:
                return True
            if info.content != capture.marker:
                if capture.lines is not None:
                    capture.lines.append(info.content)
                return True
            capture.ended = self._loop.time()
        self._loop.call_soon_threadsafe(self._finish, capture)
        return False

    def _write(self, capture: _Capture) -> None:
        # The daemon may block indefinitely in stdin.drain(). Never hold the guard across I/O.
        with self._guard:
            if self._active is not capture or self._loop.time() >= capture.deadline:
                return
            capture.committed = True
        # MCDR has no PID-conditional write if a restart races this call.
        self._server.execute(capture.text)

    def _advance(self) -> None:
        while self._queue and self._active is None:
            capture, _ = self._queue.popitem(last=False)
            if capture.result.cancelled() or self._loop.time() >= capture.deadline:
                capture.settle('timeout')
                continue
            with self._guard:
                self._active = capture
            threading.Thread(target=self._write, args=(capture,), daemon=True).start()

    def _finish(self, capture: _Capture) -> None:
        if capture in self._queue:
            del self._queue[capture]
            capture.settle('timeout')
            return
        with self._guard:
            if self._active is not capture:
                return
            ended = capture.ended
            if ended is not None or not capture.committed:
                self._active = None
            lines, capture.lines = capture.lines, None
        if ended is not None and ended < capture.deadline:
            capture.settle({'lines': lines})
        else:
            capture.settle('timeout')
            if capture.committed:
                for queued in self._queue:
                    queued.settle('busy')
                self._queue.clear()
        self._advance()

    async def execute(self, command: str, deadline: float) -> dict | str:
        """Charge queue time to the request, but retain a separate deadline for an orphaned write."""
        if self._active and self._active.timer.cancelled():
            return 'busy'
        capture = _Capture(command, deadline)
        capture.timer = self._loop.call_at(deadline, self._finish, capture)
        self._queue[capture] = None
        self._advance()
        try:
            return await capture.result
        except asyncio.CancelledError:
            self._queue.pop(capture, None)
            with self._guard:
                capture.lines = None
                if self._active is capture:
                    if capture.committed:
                        raise
                    self._active = None
            capture.timer.cancel()
            raise

    def stop(self) -> None:
        """Forget the old process. The owner cancels all pending requests on the same loop turn."""
        for queued in self._queue:
            queued.timer.cancel()
        self._queue.clear()
        with self._guard:
            capture, self._active = self._active, None
        if capture:
            capture.timer.cancel()
