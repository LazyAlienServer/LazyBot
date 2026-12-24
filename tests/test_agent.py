import asyncio
import logging
import os
import re
import threading
import time
from types import SimpleNamespace

import aiohttp
import psutil
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import lazybot_agent as agent

TOKEN = 'fake-agent-token'
PLAYERS = "script run map(player('all'),str('%s:%s',_~'name',_~'player_type'))"
TIMES = "script run t=last_tick_times();str('%.2f %.2f',reduce(t,_a+_,0)/100,sort(t):94)"


class Server:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.logger = logging.getLogger('fake-mcdr')
        self.handler = 'vanilla_handler'
        self.running = self.started = True
        self.version = '1.20.1'
        self.writes = asyncio.Queue()
        self.pids = [os.getpid()]
        self.write_gate = threading.Event()
        self.write_gate.set()
        self.status_gate = threading.Event()
        self.status_gate.set()
        self.activate = None

    def load_config_simple(self, file_name, default_config, **kwargs):
        assert file_name == 'config.json' and default_config == {'join': ''}
        return {'join': self.join}

    def get_mcdr_config(self):
        return {'handler': self.handler}

    def get_event_loop(self):
        return self.loop

    def get_server_information(self):
        return SimpleNamespace(version=self.version)

    def is_server_running(self):
        return self.running

    def is_server_startup(self):
        return self.started

    def get_server_pid_all(self):
        assert threading.current_thread() is not threading.main_thread()
        self.status_gate.wait(2)
        return self.pids

    def register_info_filter(self, info_filter):
        self.filter = info_filter

    def schedule_task(self, callback):
        self.activate = callback

    def execute(self, text):
        self.loop.call_soon_threadsafe(self.writes.put_nowait, (text, threading.current_thread().daemon))
        self.write_gate.wait(3)

    def line(self, content, *, chat=False, server=True):
        info = SimpleNamespace(content=content, is_player=chat, is_from_server=server)
        return self.filter.filter_server_info(info)

    async def marker(self, command='list'):
        text, daemon = await asyncio.wait_for(self.writes.get(), 1)
        assert daemon
        match = re.fullmatch(re.escape(command) + r'\ndata get storage (lazybot:end_[a-z0-9_]+)', text)
        assert match, text
        return 'Storage ' + match[1] + ' has the following contents: {}'


class Hub:
    def __init__(self):
        self.sockets = asyncio.Queue()
        self.dial = asyncio.Event()
        self.accept = asyncio.Event()
        self.accept.set()
        self.refuse = 0

    async def handle(self, request):
        self.transport = request.transport
        self.dial.set()
        await self.accept.wait()
        if self.transport.is_closing():
            return web.Response(status=400)
        if request.headers.get('Authorization') != f'Bearer {TOKEN}':
            raise web.HTTPForbidden()
        if self.refuse:
            self.refuse -= 1
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        frames = asyncio.Queue()
        self.sockets.put_nowait((ws, frames))
        try:
            async for msg in ws:
                frames.put_nowait(msg.json())
        finally:
            frames.put_nowait(None)
        return ws

    async def connected(self, state='running', version='1.20.1', proxy=False):
        self.ws, self.frames = await asyncio.wait_for(self.sockets.get(), 1)
        await self.state(state, version, proxy)

    async def state(self, state, version=None, proxy=False):
        assert await self.receive() == {'type': 'state', 'state': state, 'version': version, 'proxy': proxy}

    async def receive(self):
        return await asyncio.wait_for(self.frames.get(), 1)

    async def send(self, rid, command='list'):
        frame = {'type': 'request', 'id': rid, 'method': 'status'}
        if command is not None:
            frame.update(method='execute', params={'command': command})
        await self.ws.send_json(frame)

    async def expect(self, rid, outcome):
        frame = {'type': 'response', 'id': rid}
        if isinstance(outcome, str):
            frame['error'] = outcome
        else:
            frame['result'] = {'lines': outcome}
        assert await self.receive() == frame


async def unload(server):
    async with asyncio.timeout(2):
        await asyncio.to_thread(agent.on_unload, server)
        await asyncio.to_thread(agent.on_unload, server)


@pytest.fixture
async def network(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    server, hub = Server(), Hub()
    app = web.Application()
    app.router.add_get('/', hub.handle)
    delays = []

    async def sleep(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(agent.client, '_sleep', sleep)
    hub.delays = delays
    async with TestServer(app) as http:
        server.join = f'lazybot://127.0.0.1:{http.port}/%E7%94%9F%E5%AD%98#{TOKEN}'
        try:
            yield server, hub
        finally:
            server.status_gate.set()
            server.write_gate.set()
            await unload(server)
            hub.accept.set()
    assert TOKEN not in caplog.text


@pytest.fixture
async def live(network):
    server, hub = network
    agent.on_load(server, None)
    server.activate()
    await hub.connected()
    return server, hub


@pytest.mark.parametrize('join', ['', 'foo', 42, f'lazybot://local:70000/a#{TOKEN}',
                                  f'lazybot://local:80/%XX#{TOKEN}', f'lazybot://local:80/x#{TOKEN}\n'])
async def test_invalid_join_never_connects(network, join, caplog):
    server, hub = network
    server.join = join
    agent.on_load(server, None)
    assert server.activate is None and not hub.dial.is_set()
    assert len(caplog.records) == 1 and 'join' in caplog.text


async def test_exact_whitelist_and_capture(live):
    server, hub = live
    for rid, command in enumerate(['stop', 'list\nsay INJECTED', 'script run', 'tick query ', PLAYERS + ';stop()']):
        await hub.send(rid, command)
        await hub.expect(rid, 'command_denied')
    assert server.writes.empty()
    for rid, command in enumerate(['list', 'tick rate', 'tick query', PLAYERS, TIMES]):
        await hub.send(rid, command)
        end = await server.marker(command)
        assert server.line(end, chat=True) and server.line(end, server=False)
        assert server.line('hello', chat=True)
        lines = ['Steve joined the game', '* Steve ' + end, ' = [] (8ms)', '']
        for line in lines:
            assert server.line(line)
        assert not server.line(end)
        assert server.line('after')
        await hub.expect(rid, lines)


@pytest.mark.parametrize('handler', ['velocity_handler', 'bungeecord_handler', 'waterfall_handler'])
async def test_proxy_has_no_version_or_console(network, handler):
    server, hub = network
    server.handler = handler
    agent.on_load(server, None)
    server.activate()
    await hub.connected(version=None, proxy=True)
    await hub.send(1)
    await hub.expect(1, 'command_denied')
    assert server.writes.empty()


async def test_serial_requests(live):
    server, hub = live
    await hub.send(1)
    await hub.send(2, 'tick rate')
    first = await server.marker()
    await hub.send(3, 'not allowed')
    await hub.expect(3, 'command_denied')
    assert server.writes.empty()
    assert server.line('one') and not server.line(first)
    second = await server.marker('tick rate')
    assert first != second
    assert server.line('two') and not await asyncio.to_thread(server.line, second)
    await hub.expect(1, ['one'])
    await hub.expect(2, ['two'])


async def test_timeout_quarantines_until_late_marker(live, monkeypatch):
    server, hub = live
    monkeypatch.setattr(agent.client, '_TIMEOUT', 0.1)
    await hub.send(1)
    end = await server.marker()
    await hub.send(2)
    await hub.expect(1, 'timeout')
    await hub.expect(2, 'busy')
    await hub.send(3)
    await hub.expect(3, 'busy')
    assert server.writes.empty() and not server.line(end)
    await hub.send(4)
    assert not server.line(await server.marker())
    await hub.expect(4, [])


@pytest.mark.parametrize('late', [False, True])
async def test_marker_and_expired_timer_in_same_loop_turn(live, monkeypatch, late):
    server, hub = live
    monkeypatch.setattr(agent.client, '_TIMEOUT', 0.1)
    await hub.send(1)
    marker = await server.marker()
    # Stall the loop so the filter timestamp, not callback dispatch order, decides the result.
    if late:
        time.sleep(0.12)
    assert not server.line(marker)
    if not late:
        time.sleep(0.12)
    await hub.expect(1, 'timeout' if late else [])
    await hub.send(2)
    assert not server.line(await server.marker())
    await hub.expect(2, [])


async def test_queue_timeout_never_writes_or_quarantines(live, monkeypatch):
    server, hub = live
    await hub.send(1)
    first = await server.marker()
    monkeypatch.setattr(agent.client, '_TIMEOUT', 0.05)
    await hub.send(2, 'tick query')
    await hub.expect(2, 'timeout')
    assert not server.line(first)
    await hub.expect(1, [])
    monkeypatch.setattr(agent.client, '_TIMEOUT', 1)
    await hub.send(3)
    assert not server.line(await server.marker())
    await hub.expect(3, [])


async def test_stop_invalidates_old_commands_and_version(live):
    server, hub = live
    await hub.send(1)
    old = await server.marker()
    await hub.send(2)
    await hub.send(3, 'stop')
    await hub.expect(3, 'command_denied')
    agent.on_server_stop(server, -1)
    await hub.state('stopped')
    await hub.expect(1, 'server_not_ready')
    await hub.expect(2, 'server_not_ready')
    server.version = None
    agent.on_server_start(server)
    await hub.state('starting')
    await hub.send(4)
    await hub.expect(4, 'server_not_ready')
    assert server.writes.empty()
    server.version = '1.21'
    agent.on_server_startup(server)
    await hub.state('running', '1.21')
    await hub.send(5)
    current = await server.marker()
    assert server.line(old) and server.line('new') and not server.line(current)
    await hub.expect(5, [old, 'new'])


async def test_disconnect_forgets_queue_and_response_not_marker(live):
    server, hub = live
    await hub.send(1)
    old = await server.marker()
    await hub.send(2, 'tick query')
    await hub.ws.close()
    await hub.connected()
    await hub.send(1, 'tick rate')
    await hub.send(3, 'stop')
    await hub.expect(3, 'command_denied')
    assert server.writes.empty() and not server.line(old)
    end = await server.marker('tick rate')
    assert server.line('fresh') and not server.line(end)
    await hub.expect(1, ['fresh'])


async def test_status_while_execute_blocked(live, monkeypatch):
    server, hub = live
    server.write_gate.clear()
    await hub.send(1)
    await server.marker()
    server.pids.insert(0, 2**31 - 1)
    await hub.send(2, None)
    frame = await hub.receive()
    assert frame['id'] == 2 and frame['type'] == 'response'
    process = psutil.Process()
    assert frame['result']['uptime'] == pytest.approx(time.time() - process.create_time(), abs=1)
    assert frame['result']['memory'] == pytest.approx(process.memory_info().rss, abs=8 * 2**20)
    server.pids.pop()
    await hub.send(3, None)
    await hub.expect(3, 'server_not_ready')
    server.status_gate.clear()
    monkeypatch.setattr(agent.client, '_TIMEOUT', 0.05)
    await hub.send(4, None)
    await hub.expect(4, 'timeout')
    await unload(server)
    assert await hub.receive() is None


async def test_unauthorized_backoff_and_reset(network, caplog):
    server, hub = network
    hub.refuse = 7
    agent.on_load(server, None)
    server.activate()
    await hub.connected()
    assert hub.delays == [1, 2, 4, 8, 16, 30, 30]
    assert sum('401' in record.message for record in caplog.records if record.name == server.logger.name) == 1
    await hub.ws.close()
    await hub.connected()
    assert hub.delays[-1] == 1


async def test_malformed_frames_disconnect(live):
    server, hub = live
    for text in ['{', '[]', '{"type":"request","id":true,"method":"status"}',
                 '{"type":"request","id":1,"method":"execute","params":{"command":[]}}',
                 '{"type":"request","id":1,"method":"unknown"}']:
        await hub.ws.send_str(text)
        assert await hub.receive() is None
        await hub.connected()
    assert server.writes.empty()


@pytest.mark.parametrize('phase', ['dial', 'connected', 'stuck'])
async def test_unload_joins_tasks_and_closes_transport(network, phase):
    server, hub = network
    if phase == 'dial':
        hub.accept.clear()
    agent.on_load(server, None)
    server.activate()
    await asyncio.wait_for(hub.dial.wait(), 1)
    if phase != 'dial':
        await hub.connected()
        if phase == 'stuck':
            await hub.send(1)
            await server.marker()
    await unload(server)
    if phase != 'dial':
        assert await hub.receive() is None
    assert hub.transport.is_closing()
    assert not [task for task in asyncio.all_tasks() if task.get_coro().__qualname__.startswith('_Agent.')]


@pytest.mark.parametrize('failure', ['pong', 'send_json', 'error'])
async def test_transport_failure_reconnects(live, monkeypatch, caplog, failure):
    server, hub = live
    client = aiohttp.ClientWebSocketResponse
    method = 'receive' if failure == 'error' else failure
    original = getattr(client, method)

    async def fail_once(self, *args, **kwargs):
        monkeypatch.setattr(client, method, original)
        if failure == 'error':
            return aiohttp.WSMessage(aiohttp.WSMsgType.ERROR, TimeoutError(), None)
        raise aiohttp.ClientConnectionResetError()

    monkeypatch.setattr(client, method, fail_once)
    if failure == 'pong':
        await hub.ws.ping()
    else:
        await hub.send(1, 'stop')
    await hub.connected()
    assert hub.delays == [1]
    warnings = [r.message for r in caplog.records if r.name == server.logger.name and r.levelno == logging.WARNING]
    assert len(warnings) == 1 and 'Disconnected' in warnings[0]


@pytest.mark.parametrize('failure', [psutil.AccessDenied, OSError])
async def test_unreadable_process_does_not_disconnect(live, monkeypatch, failure):
    server, hub = live
    process = psutil.Process

    def read_process(pid):
        if pid == 123:
            raise failure()
        return process(pid)

    monkeypatch.setattr(agent.metrics, 'psutil', SimpleNamespace(Process=read_process, Error=psutil.Error))
    server.pids = [123]
    await hub.send(1, None)
    await hub.expect(1, 'server_not_ready')
    server.pids.append(os.getpid())
    await hub.send(2, None)
    assert (await hub.receive())['result']['memory'] > 0
    assert not hub.delays


@pytest.mark.parametrize('starting', [True, False])
async def test_restart_without_stop_releases_console(live, starting):
    server, hub = live
    await hub.send(1)
    old = await server.marker()
    await hub.send(2)
    await hub.send(3, 'stop')
    await hub.expect(3, 'command_denied')
    if starting:
        server.version = None
        agent.on_server_start(server)
        await hub.state('starting')
    else:
        agent.on_server_startup(server)
        await hub.state('running', server.version)
    await hub.expect(1, 'server_not_ready')
    await hub.expect(2, 'server_not_ready')
    if starting:
        agent.on_server_startup(server)
        await hub.state('running')
    await hub.send(4, 'tick rate')
    current = await server.marker('tick rate')
    assert server.line(old) and not server.line(current)
    await hub.expect(4, [old])


async def test_unexpected_failure_logged_immediately_without_credentials(live, caplog):
    server, hub = live

    def broken_metrics():
        raise RuntimeError({'Authorization': f'Bearer {TOKEN}'})

    server.get_server_pid_all = broken_metrics
    await hub.send(1, None)
    assert await hub.receive() is None
    async with asyncio.timeout(1):
        while not any(r.levelno == logging.ERROR for r in caplog.records):
            await asyncio.sleep(0)
    assert 'RuntimeError' in caplog.text and 'broken_metrics' in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize('stop', [True, False])
async def test_delayed_writer_skips_invalidated_capture(live, monkeypatch, stop):
    server, hub = live
    entered = asyncio.Event()
    release = threading.Event()
    done = threading.Event()
    write = server.filter._write

    def delayed(capture):
        server.loop.call_soon_threadsafe(entered.set)
        release.wait(2)
        write(capture)
        done.set()

    monkeypatch.setattr(server.filter, '_write', delayed)
    if not stop:
        monkeypatch.setattr(agent.client, '_TIMEOUT', 0.1)
    await hub.send(1)
    await asyncio.wait_for(entered.wait(), 1)
    if stop:
        agent.on_server_stop(server, 0)
        await hub.state('stopped')
    else:
        # Hold the loop past the deadline, so only the writer can reject this expired capture.
        time.sleep(0.12)
    release.set()
    assert done.wait(1)
    await hub.expect(1, 'server_not_ready' if stop else 'timeout')
    assert server.writes.empty()
