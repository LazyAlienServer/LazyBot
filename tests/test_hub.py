"""Hub protocol and lifecycle through the synchronous BotQraft hooks and real sockets."""

import asyncio
import json
import logging
import socket
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
import pytest

import lazybot_hub as hub


class Host:
    logger = logging.getLogger('test.hub')

    def __init__(self, folder, port, session):
        self.folder = folder
        self.loop = asyncio.get_running_loop()
        self.session = session
        self.url = f'ws://127.0.0.1:{port}/'
        self.config = {'host': '127.0.0.1', 'public_host': '127.0.0.1', 'port': port, 'servers': ['z', 'a']}
        self.join = folder / 'join.json'
        self.tokens = set()

    def get_data_folder(self):
        return str(self.folder)

    def get_event_loop(self):
        return self.loop

    def schedule_task(self, task):
        raise RuntimeError('Runtime does not accept new tasks')

    async def load(self):
        (self.folder / 'config.json').write_text(json.dumps(self.config), encoding='utf-8')
        await asyncio.to_thread(hub.on_load, self, None)
        self.joins = json.loads(self.join.read_text(encoding='utf-8'))
        self.tokens.update(urlsplit(value).fragment for value in self.joins.values())

    async def unload(self):
        await asyncio.to_thread(hub.on_unload, self)

    async def connect(self, name='z'):
        token = urlsplit(self.joins[name]).fragment
        return await self.session.ws_connect(self.url, headers={'Authorization': f'Bearer {token}'}, autoping=False)

    async def refused(self, token=None):
        headers = {} if token is None else {'Authorization': f'Bearer {token}'}
        with pytest.raises(aiohttp.WSServerHandshakeError) as error:
            await self.session.ws_connect(self.url, headers=headers)
        assert error.value.status == 401


@pytest.fixture
async def host(tmp_path, unused_tcp_port, caplog):
    caplog.set_level(logging.INFO)
    async with aiohttp.ClientSession() as session:
        host = Host(tmp_path, unused_tcp_port, session)
        try:
            yield host
        finally:
            await host.unload()
            logs = '\n'.join(record.getMessage() for stage in ('setup', 'call', 'teardown')
                             for record in caplog.get_records(stage))
            assert not any(token in logs for token in host.tokens | {'fake-wrong-token'})


@pytest.fixture
async def online(host):
    await host.load()
    async with await host.connect() as ws:
        yield hub.servers()[0], ws


async def state(ws, value='running', version='1.20.1', proxy=False):
    await ws.send_json({'type': 'state', 'state': value, 'version': version, 'proxy': proxy})
    # A pong acknowledges that the server consumed all preceding frames.
    await ws.ping()
    assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.PONG


async def response(ws, request, **fields):
    await ws.send_json({'type': 'response', 'id': request['id'], **fields})


async def fails(call, code):
    with pytest.raises(hub.RequestError) as error:
        await call
    assert error.value.code == code


async def test_auth_and_last_known_state(host, caplog):
    await host.load()
    await host.refused()
    await host.refused('fake-wrong-token')
    assert 'Refused unauthorized agent from 127.0.0.1' in caplog.text
    assert [server.name for server in hub.servers()] == ['z', 'a']
    z, a = hub.servers()
    assert not a.connected and a.state is None and a.version is None and not a.proxy
    await fails(a.status(), 'disconnected')
    async with await host.connect('a') as ws:
        await state(ws)
        assert not z.connected and a.connected
        assert (a.state, a.version, a.proxy) == ('running', '1.20.1', False)
        await state(ws, 'starting', None, True)
    assert not a.connected
    assert (a.state, a.version, a.proxy) == ('starting', None, True)


async def test_reverse_order_and_unknown_ids(online):
    server, ws = online
    execute = asyncio.create_task(server.execute('list'))
    first = await ws.receive_json(timeout=1)
    status = asyncio.create_task(server.status())
    second = await ws.receive_json(timeout=1)
    assert first == {'type': 'request', 'id': first['id'], 'method': 'execute', 'params': {'command': 'list'}}
    assert second == {'type': 'request', 'id': second['id'], 'method': 'status'}
    assert type(first['id']) is int and first['id'] != second['id']
    await response(ws, {'id': -1}, error='busy')
    await response(ws, second, result={'uptime': 1.25, 'memory': 2**34})
    assert await status == hub.ProcessStatus(1.25, 2**34)
    assert not execute.done()
    await response(ws, first, result={'lines': ['extra log', ' = [] (8ms)']})
    assert await execute == ['extra log', ' = [] (8ms)']


@pytest.mark.parametrize('code', ['command_denied', 'server_not_ready', 'busy', 'timeout'])
async def test_agent_error(online, code):
    server, ws = online
    task = asyncio.create_task(server.execute('list'))
    await response(ws, await ws.receive_json(timeout=1), error=code)
    await fails(task, code)


async def test_timeout_and_cancellation_ignore_late_responses(online, monkeypatch):
    server, ws = online
    with monkeypatch.context() as patch:
        patch.setattr(hub.connection, '_REQUEST_TIMEOUT', 0.06)
        task = asyncio.create_task(server.status())
        expired = await ws.receive_json(timeout=1)
        await fails(task, 'timeout')
    task = asyncio.create_task(server.status())
    cancelled = await ws.receive_json(timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    task = asyncio.create_task(server.status())
    current = await ws.receive_json(timeout=1)
    for old in (expired, cancelled):
        await response(ws, old, error='busy')
    await response(ws, current, result={'uptime': 42, 'memory': 100})
    assert await task == hub.ProcessStatus(42, 100)


async def test_disconnect_ends_pending_call(online):
    server, ws = online
    task = asyncio.create_task(server.status())
    await ws.receive_json(timeout=1)
    await ws.close()
    await fails(task, 'disconnected')


async def test_send_reset_is_disconnected(online, monkeypatch):
    async def reset(ws, data):
        raise ConnectionResetError

    monkeypatch.setattr(web.WebSocketResponse, 'send_json', reset)
    server, _ = online
    await fails(server.status(), 'disconnected')


async def test_reset_during_automatic_pong(host, online, monkeypatch, caplog):
    async def reset(ws, data):
        raise ConnectionResetError

    monkeypatch.setattr(web.WebSocketResponse, 'pong', reset)
    server, ws = online
    pending = asyncio.create_task(server.status())
    await ws.receive_json(timeout=1)
    await ws.ping()
    await fails(pending, 'disconnected')
    await ws.close()
    await host.unload()
    assert 'Disconnected: z' in caplog.messages
    assert not any(record.exc_info or record.levelno >= logging.ERROR for record in caplog.records)


async def test_missed_heartbeat_is_not_bad_content(host, monkeypatch, caplog):
    monkeypatch.setattr(hub.hub, '_HEARTBEAT', 0.1)
    await host.load()
    async with await host.connect() as ws:
        server = hub.servers()[0]
        pending = asyncio.create_task(server.status())
        await ws.receive_json(timeout=1)
        assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.PING
        await asyncio.wait_for(fails(pending, 'disconnected'), timeout=1)
        assert not server.connected
        assert 'Disconnected: z' in caplog.messages
        assert 'Malformed frame' not in caplog.text


async def test_replacement_isolates_old_frames_and_close(host, online, monkeypatch, caplog):
    server, old = online
    original_close = web.WebSocketResponse.close
    old_handler_closing = asyncio.Event()
    first_close = True

    async def delayed_close(ws, **kwargs):
        # Hold the replacement's close until the old handler reads a queued frame.
        nonlocal first_close
        if first_close:
            first_close = False
            await old_handler_closing.wait()
        else:
            old_handler_closing.set()
        return await original_close(ws, **kwargs)

    monkeypatch.setattr(web.WebSocketResponse, 'close', delayed_close)
    pending = asyncio.create_task(server.status())
    await old.receive_json(timeout=1)
    async with await host.connect() as new:
        await fails(pending, 'disconnected')
        current = asyncio.create_task(server.status())
        request = await new.receive_json(timeout=1)
        await old.send_json({'type': 'state', 'state': 'stopped', 'version': None, 'proxy': True})
        await response(old, request, error='busy')
        assert (await old.receive(timeout=1)).type == aiohttp.WSMsgType.CLOSE
        await old.close()
        await response(new, request, result={'uptime': 10, 'memory': 20})
        assert await current == hub.ProcessStatus(10, 20)
        assert server.connected and server.state is None and not server.proxy
        await state(new)
        assert server.state == 'running'
        messages = [r.getMessage() for r in caplog.records if r.name == host.logger.name]
        assert 'Disconnected: z' not in messages
        assert len(messages) == 1
        assert 'Replaced connection for z' in messages[0]
        assert 'another instance' in messages[0] and 'same join string' in messages[0]


@pytest.mark.parametrize('bad', [
    {'error': 'fake-unknown-code'}, {'result': {'lines': []}}, {'result': {'uptime': True, 'memory': 0}},
    {'type': 'state', 'state': 'fake-state', 'version': None, 'proxy': False}, None,
])
async def test_malformed_frame_only_disconnects_sender(host, online, caplog, bad):
    server, ws = online
    async with await host.connect('a') as other:
        task = asyncio.create_task(server.status())
        request = await ws.receive_json(timeout=1)
        if bad is None:
            await ws.send_str('fake-invalid-json')
        else:
            await ws.send_json({'type': 'response', 'id': request['id'], **bad})
        await fails(task, 'disconnected')
        assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.CLOSE
        await state(other)
        assert not server.connected and hub.servers()[1].connected
        assert 'Malformed frame' in caplog.text and 'fake-' not in caplog.text


async def test_unload_does_not_wait_for_peer_or_scheduler(host, online):
    server, ws = online
    task = asyncio.create_task(server.status())
    await ws.receive_json(timeout=1)
    start = time.monotonic()
    await host.unload()
    assert time.monotonic() - start < 2
    await fails(task, 'disconnected')
    assert hub.servers() == [] and not server.connected
    await host.unload()
    await host.load()
    async with await host.connect() as new:
        await state(new)
        assert hub.servers()[0].connected
        await fails(server.status(), 'disconnected')


async def test_bind_failure(host, caplog):
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', host.config['port']))
        occupied.listen()
        await host.load()
        assert 'Failed to bind' in caplog.text
        assert [s.connected for s in hub.servers()] == [False, False]


async def test_join_rotation_and_revocation(host):
    host.config['servers'] = ['z', 'a', '服 /#']
    await host.load()
    original = host.joins
    assert urlsplit(original['服 /#']).path == '/%E6%9C%8D%20%2F%23'
    await host.unload()
    # Preserve custom formatting when no credential or address changed.
    formatted = json.dumps(original, indent=4)
    host.join.write_text(formatted, encoding='utf-8')
    await host.load()
    assert host.join.read_text(encoding='utf-8') == formatted
    await host.unload()
    host.config.update(public_host='example.org', servers=['z'])
    await host.load()
    assert host.joins == {'z': original['z'].replace('127.0.0.1', 'example.org')}
    await host.refused(urlsplit(original['a']).fragment)
    async with await host.connect() as ws:
        await state(ws)


@pytest.mark.parametrize('data', ['{', '[]', '{"a":"broken"}', '{"a":"lazybot://localhost:123/b#fake-token"}'])
async def test_corrupt_join_is_preserved(host, data):
    host.join.write_text(data, encoding='utf-8')
    with pytest.raises(ValueError, match='join.json'):
        await host.load()
    assert host.join.read_text(encoding='utf-8') == data
    assert hub.servers() == []


@pytest.mark.parametrize('key, value', [('port', 0), ('port', 65536), ('port', True), ('servers', [' ']),
                                        ('servers', ['a', 'a'])])
async def test_invalid_config(host, key, value):
    host.config[key] = value
    with pytest.raises(ValueError, match=key):
        await host.load()
    assert not host.join.exists()
