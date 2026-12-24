"""Listen for agents, authenticate them and own their connections."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from .connection import Connection
from .server import Server

if TYPE_CHECKING:
    from botqraft.api.types import QQPluginServerInterface

_HEARTBEAT = 20


async def _close(ws: web.WebSocketResponse) -> None:
    # aiohttp's close timeout only covers the peer's reply, not a blocked write.
    try:
        async with asyncio.timeout(0.3):
            await ws.close()
    except TimeoutError:
        # aiohttp calls transport.close() on cancellation. Buffered writes may still flush.
        return


class Hub:
    """The WebSocket listener. Its connections and requests belong to the executor loop."""

    def __init__(self, server: QQPluginServerInterface, tokens: dict[str, str]) -> None:
        self.loop = server.get_event_loop()
        self.logger = server.logger
        self.agents = {token: Server(name) for name, token in tokens.items()}
        self.stopping = False

    async def start(self, host: str, port: int) -> None:
        """Start listening. A failed bind is logged and leaves every server disconnected."""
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
        connection = Connection(ws)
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
