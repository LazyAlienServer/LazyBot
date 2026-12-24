"""Keep one connection to LazyBot Hub, report server state and answer its requests."""

import asyncio
import traceback

import aiohttp
from mcdreforged.api.types import PluginServerInterface
from yarl import URL

from . import metrics
from .console import COMMANDS, Console

_TIMEOUT = 3.0
_PROXIES = {'velocity_handler', 'bungeecord_handler', 'waterfall_handler'}
_sleep = asyncio.sleep


def _request(message: aiohttp.WSMessage) -> tuple[int, str | None] | None:
    if message.type != aiohttp.WSMsgType.TEXT:
        return None
    try:
        frame = message.json()
    except (ValueError, RecursionError):
        return None
    match frame:
        case {'type': 'request', 'id': rid, 'method': 'status'} if len(frame) == 3:
            command = None
        case {'type': 'request', 'id': rid, 'method': 'execute', 'params': {'command': str(command)}} \
                if len(frame) == 4 and len(frame['params']) == 1:
            pass
        case _:
            return None
    if type(rid) is int:
        return rid, command
    return None


def _trace(error: BaseException) -> str:
    # Exceptions can include request headers. Keep stack frames and types, not messages or reprs.
    stack = ''.join(traceback.format_tb(error.__traceback__)) + type(error).__name__
    if isinstance(error, BaseExceptionGroup):
        stack += ''.join('\n' + _trace(child) for child in error.exceptions)
    return stack


class Agent:
    """The hub client. Apart from activate, all methods run on MCDR's async loop."""

    def __init__(self, server: PluginServerInterface, url: URL, token: str):
        self.server = server
        self.loop = server.get_event_loop()
        self.console = Console(server, self.loop)
        self.url = url
        self.headers = {'Authorization': f'Bearer {token}'}
        self.proxy = server.get_mcdr_config()['handler'] in _PROXIES
        self.state = 'stopped'
        self.task: asyncio.Task[None] | None = None
        self.outgoing: asyncio.Queue[dict] | None = None
        self.pending: dict[int, asyncio.Task[None]] = {}

    def activate(self) -> None:
        """Read the server state on MCDR's sync executor, then start connecting on the loop."""
        state = 'stopped'
        if self.server.is_server_running():
            state = 'running' if self.server.is_server_startup() else 'starting'
        self.loop.call_soon_threadsafe(self._start, state)

    def _start(self, state: str) -> None:
        self.state = state
        self.task = self.loop.create_task(self._run())
        self.task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.server.logger.error('LazyBot Agent stopped unexpectedly. Traceback:\n%s', _trace(error))

    async def close(self) -> None:
        """Close the connection and wait until no task is left."""
        if self.task:
            self.task.cancel()
            await asyncio.wait({self.task})
        self.console.stop()

    def transition(self, state: str) -> None:
        """Publish the new state, then fail every request made to the previous process."""
        self.state = state
        self._publish()
        # A looping launch script may restart Minecraft without an MCDR stop event.
        self.console.stop()
        for rid, task in self.pending.items():
            task.cancel()
            self._reply(rid, 'server_not_ready')
        self.pending.clear()

    def _publish(self) -> None:
        if self.outgoing is not None:
            version = None
            if not self.proxy and self.state != 'stopped':
                version = self.server.get_server_information().version
            self.outgoing.put_nowait({'type': 'state', 'state': self.state, 'version': version, 'proxy': self.proxy})

    def _reply(self, rid: int, result: dict | str) -> None:
        key = 'error' if isinstance(result, str) else 'result'
        self.outgoing.put_nowait({'type': 'response', 'id': rid, key: result})

    async def _answer(self, rid: int, command: str | None, deadline: float) -> None:
        try:
            if command is not None and (self.proxy or command not in COMMANDS):
                result = 'command_denied'
            elif self.state == 'stopped':
                result = 'server_not_ready'
            elif command is None:
                async with asyncio.timeout_at(deadline):
                    result = await asyncio.to_thread(metrics.read, self.server)
            elif self.state != 'running':
                result = 'server_not_ready'
            else:
                result = await self.console.execute(command, deadline)
        except TimeoutError:
            result = 'timeout'
        del self.pending[rid]
        self._reply(rid, result)

    async def _send(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        while True:
            frame = await self.outgoing.get()
            await ws.send_json(frame)

    async def _serve(self, ws: aiohttp.ClientWebSocketResponse) -> str:
        self.outgoing = asyncio.Queue()
        self._publish()
        async with asyncio.TaskGroup() as group:
            sender = group.create_task(self._send(ws))
            try:
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.ERROR:
                        break
                    deadline = self.loop.time() + _TIMEOUT
                    request = _request(message)
                    if request is None or request[0] in self.pending:
                        return 'Invalid hub frame'
                    rid, command = request
                    self.pending[rid] = group.create_task(self._answer(rid, command, deadline))
                return 'Disconnected from LazyBot Hub'
            finally:
                sender.cancel()
                for task in self.pending.values():
                    task.cancel()
                self.pending.clear()
                self.outgoing = None

    async def _run(self) -> None:
        delay = 1
        previous = None
        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    async with session.ws_connect(self.url, headers=self.headers, heartbeat=20,
                                                  timeout=aiohttp.ClientWSTimeout(ws_close=0.3)) as ws:
                        self.server.logger.info('Connected to LazyBot Hub')
                        delay = 1
                        previous = None
                        try:
                            failure = await self._serve(ws)
                        except* (aiohttp.ClientError, OSError):
                            failure = 'Disconnected from LazyBot Hub'
                except aiohttp.WSServerHandshakeError as exc:
                    failure = f'Hub refused connection: HTTP {exc.status}'
                except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                    failure = f'Hub connection failed: {type(exc).__name__}'
                if failure != previous:
                    self.server.logger.warning(failure)
                    previous = failure
                await _sleep(delay)
                delay = min(30, delay * 2)
