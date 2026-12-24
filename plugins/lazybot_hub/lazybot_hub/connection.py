"""Match requests with responses on one agent connection."""

import asyncio
import math
from dataclasses import dataclass
from itertools import count

from aiohttp import web

_REQUEST_TIMEOUT = 5.0
_ERRORS = ('command_denied', 'server_not_ready', 'busy', 'timeout')


class RequestError(Exception):
    """An agent refusal, timeout or loss of connection."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ProcessStatus:
    """Process uptime in seconds and total resident memory in bytes."""

    uptime: float
    memory: int


def _result(method: str, frame: dict) -> list[str] | ProcessStatus | RequestError:
    if 'error' in frame:
        if frame['error'] not in _ERRORS or 'result' in frame:
            raise ValueError
        return RequestError(frame['error'])
    result = frame.get('result')
    if not isinstance(result, dict):
        raise ValueError
    if method == 'execute':
        lines = result.get('lines')
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise ValueError
        return lines
    uptime, memory = result.get('uptime'), result.get('memory')
    if (type(uptime) not in (float, int) or not math.isfinite(uptime) or uptime < 0
            or type(memory) is not int or memory < 0):
        raise ValueError
    return ProcessStatus(float(uptime), memory)


class Connection:
    """Pending requests of one WebSocket. Request IDs are only unique within it."""

    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.ids = count(1)
        self.pending: dict[int, tuple[str, asyncio.Future]] = {}

    def disconnect(self) -> None:
        """Fail all pending requests without closing the WebSocket."""
        for _, future in self.pending.values():
            if not future.done():
                future.set_result(RequestError('disconnected'))
        self.pending.clear()

    def respond(self, frame: dict) -> None:
        """Settle the matching request, ignore late responses and raise ValueError on bad content."""
        request_id = frame.get('id')
        if type(request_id) is not int:
            raise ValueError
        pending = self.pending.get(request_id)
        if pending is not None:
            method, future = pending
            if not future.done():
                future.set_result(_result(method, frame))

    async def request(self, method: str, **params):
        """Return the decoded result, or raise RequestError."""
        request_id = next(self.ids)
        frame = {'type': 'request', 'id': request_id, 'method': method}
        if params:
            frame['params'] = params
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = method, future
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT):
                await self.ws.send_json(frame)
                result = await future
        except TimeoutError:
            raise RequestError('timeout') from None
        except ConnectionError:
            raise RequestError('disconnected') from None
        finally:
            self.pending.pop(request_id, None)
        if isinstance(result, RequestError):
            raise result
        return result
