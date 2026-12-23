"""BotQraft WebSocket hub. Await server queries on the plugin executor loop."""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from . import config

if TYPE_CHECKING:
    from botqraft.api.types import QQPluginServerInterface

_REQUEST_TIMEOUT = 5.0
_HEARTBEAT = 20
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


class _Connection:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.ids = count(1)
        self.pending: dict[int, tuple[str, asyncio.Future]] = {}

    def disconnect(self) -> None:
        for _, future in self.pending.values():
            if not future.done():
                future.set_result(RequestError('disconnected'))
        self.pending.clear()

    def respond(self, frame: dict) -> None:
        request_id = frame.get('id')
        if type(request_id) is not int:
            raise ValueError
        pending = self.pending.get(request_id)
        if pending is not None:
            method, future = pending
            if not future.done():
                future.set_result(_result(method, frame))

    async def request(self, method: str, **params):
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


class Server:
    """One configured server, retaining its last reported state while offline."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.state: str | None = None
        self.version: str | None = None
        self.proxy = False
        self._connection: _Connection | None = None

    @property
    def connected(self) -> bool:
        """Whether the agent currently has an authenticated connection."""
        return self._connection is not None

    def _online(self) -> _Connection:
        if self._connection is None:
            raise RequestError('disconnected')
        return self._connection

    async def execute(self, command: str) -> list[str]:
        """Return output lines as sent by the agent, or raise RequestError."""
        return await self._online().request('execute', command=command)

    async def status(self) -> ProcessStatus:
        """Return process metrics, or raise RequestError."""
        return await self._online().request('status')

    def _replace(self, connection: _Connection | None) -> _Connection | None:
        previous, self._connection = self._connection, connection
        if previous is not None:
            previous.disconnect()
        return previous

    def _receive(self, connection: _Connection, frame: object) -> None:
        if not isinstance(frame, dict):
            raise ValueError
        if frame.get('type') == 'response':
            connection.respond(frame)
            return
        state, version, proxy = frame.get('state'), frame.get('version'), frame.get('proxy')
        if (frame.get('type') != 'state' or state not in ('stopped', 'starting', 'running')
                or 'version' not in frame or not isinstance(version, str | None) or not isinstance(proxy, bool)):
            raise ValueError
        self.state, self.version, self.proxy = state, version, proxy


async def _close(ws: web.WebSocketResponse) -> None:
    # aiohttp's close timeout only covers the peer's reply, not a blocked write.
    try:
        async with asyncio.timeout(0.3):
            await ws.close()
    except TimeoutError:
        # aiohttp calls transport.close() on cancellation. Buffered writes may still flush.
        return


class _Hub:
    def __init__(self, server: QQPluginServerInterface, tokens: dict[str, str]) -> None:
        self.loop = server.get_event_loop()
        self.logger = server.logger
        self.agents = {token: Server(name) for name, token in tokens.items()}
        self.stopping = False

    async def start(self, host: str, port: int) -> None:
        app = web.Application()
        app.router.add_get('/', self._accept)
        app.on_shutdown.append(self._shutdown)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.5)
        await self.runner.setup()
        try:
            await web.TCPSite(self.runner, host, port).start()
        except OSError as error:
            self.logger.error('Failed to bind %s:%d: %s', host, port, error)
        else:
            self.logger.info('Listening on %s:%d', host, port)

    async def _accept(self, request: web.Request) -> web.WebSocketResponse:
        scheme, _, token = request.headers.get('Authorization', '').partition(' ')
        agent = self.agents.get(token)
        if scheme != 'Bearer' or agent is None:
            self.logger.warning('Refused unauthorized agent from %s', request.remote)
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(heartbeat=_HEARTBEAT, timeout=0.2)
        await ws.prepare(request)
        if self.stopping:
            await _close(ws)
            return ws
        connection = _Connection(ws)
        previous = agent._replace(connection)
        try:
            if previous is None:
                self.logger.info('Connected: %s', agent.name)
            else:
                self.logger.warning('Replaced connection for %s. If this repeats, another instance may be using '
                                    'the same join string.', agent.name)
                await _close(previous.ws)
            async for message in ws:
                if agent._connection is not connection:
                    break
                if message.type == WSMsgType.ERROR:
                    break
                try:
                    if message.type != WSMsgType.TEXT:
                        raise ValueError
                    agent._receive(connection, json.loads(message.data))
                except (ValueError, OverflowError, RecursionError):
                    self.logger.warning('Malformed frame from %s', agent.name)
                    break
        except ConnectionError:
            # A peer can disappear while aiohttp sends an automatic pong.
            pass
        finally:
            if agent._connection is connection:
                agent._replace(None)
                self.logger.info('Disconnected: %s', agent.name)
            await _close(ws)
        return ws

    async def _shutdown(self, app: web.Application) -> None:
        # AppRunner stops listening before this hook. Fail all calls before waiting for any peer.
        self.stopping = True
        connections = [agent._replace(None) for agent in self.agents.values()]
        await asyncio.gather(*(_close(c.ws) for c in connections if c is not None))


# Sync lifecycle callbacks publish the hub. The executor loop owns connections and completes RPCs.
_hub: _Hub | None = None


def servers() -> list[Server]:
    """Return all configured servers in order, including agents that never connected."""
    hub = _hub
    return list(hub.agents.values()) if hub is not None else []


def on_load(server: QQPluginServerInterface, prev_module: ModuleType | None) -> None:
    """Load credentials and start listening on the BotQraft executor loop."""
    global _hub
    host, port, tokens = config.load(Path(server.get_data_folder()))
    hub = _Hub(server, tokens)
    asyncio.run_coroutine_threadsafe(hub.start(host, port), hub.loop).result()
    _hub = hub


def on_unload(server: QQPluginServerInterface) -> None:
    """Release the listener and all connections before a reload or executor stop."""
    global _hub
    hub, _hub = _hub, None
    if hub is not None:
        asyncio.run_coroutine_threadsafe(hub.runner.cleanup(), hub.loop).result(timeout=1.9)
