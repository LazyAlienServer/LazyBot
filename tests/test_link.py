"""The real hub and the real agent over a real socket, driven through fake BotQraft and MCDR interfaces.

Synchronous hooks and console output run off the loop thread, as they do in both hosts.
"""

import asyncio
import importlib
import json
import logging
import os
import runpy
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

import lazybot_agent
import lazybot_hub as hub

NAME = '生存 二/区'
OTHER = '创造'
RUNNING = (True, 'running', '1.20.1', False)
# Loaded by path: importing the lazybot_query package would need BotQraft.
PARSING = Path(__file__).parents[1] / 'plugins/lazybot_query/lazybot_query/parsing.py'
COMMANDS = {name: value for name, value in runpy.run_path(str(PARSING)).items()
            if name.isupper() and not name.startswith('_') and isinstance(value, str)}


class Host:
    def __init__(self, plugin, label):
        self.plugin = plugin
        self.label = label
        self.logger = logging.getLogger(f'fake-{label}')
        self.loop = asyncio.get_running_loop()

    def get_event_loop(self):
        return self.loop

    async def call(self, hook, *args):
        await asyncio.to_thread(getattr(self.plugin, hook), self, *args)

    async def load(self):
        await self.call('on_load', None)

    async def unload(self):
        await self.call('on_unload')


class BotQraft(Host):
    def __init__(self, folder, port):
        super().__init__(hub, 'botqraft')
        self.folder = folder
        config = {'host': '127.0.0.1', 'port': port, 'public_host': '127.0.0.1', 'servers': [OTHER, NAME]}
        (folder / 'config.json').write_text(json.dumps(config), encoding='utf-8')

    def get_data_folder(self):
        return str(self.folder)

    def join(self):
        return json.loads((self.folder / 'join.json').read_text(encoding='utf-8'))[NAME]


class Mcdr(Host):
    """One MCDR instance. A hung Minecraft reads its input but prints nothing until it resumes."""

    def __init__(self, plugin, join, label='mcdr', handler='vanilla_handler', version='1.20.1'):
        super().__init__(plugin, label)
        self.join, self.handler, self.version = join, handler, version
        self.main = ThreadPoolExecutor(1)
        self.running = self.started = True
        self.hung = False
        self.scheduled, self.commands, self.unanswered = [], [], []
        self.received, self.drops = asyncio.Queue(), asyncio.Queue()
        self.retry = asyncio.Event()
        self.retry.set()

    load_config_simple = lambda self, *args, **kwargs: {'join': self.join}
    get_mcdr_config = lambda self: {'handler': self.handler}
    get_server_information = lambda self: SimpleNamespace(version=self.version)
    is_server_running = lambda self: self.running
    is_server_startup = lambda self: self.started
    get_server_pid_all = lambda self: [os.getpid()]
    schedule_task = lambda self, callback: self.scheduled.append(callback)

    def register_info_filter(self, info_filter):
        self.filter = info_filter

    def execute(self, text):
        self.main.submit(self._read, *text.split('\ndata get storage '))

    def _read(self, command, end):
        self.commands.append(command)
        self.unanswered.append((command, end))
        if not self.hung:
            self._print()
        self.loop.call_soon_threadsafe(self.received.put_nowait, command)

    def _print(self):
        while self.unanswered:
            command, end = self.unanswered.pop(0)
            for line in (*self.answer(command), f'Storage {end} has the following contents: {{}}'):
                self.filter.filter_server_info(SimpleNamespace(content=line, is_from_server=True, is_player=False))

    def answer(self, command):
        return [self.label, f' = [{command}] (8ms)', '在线']

    async def resume(self):
        self.hung = False
        await self.loop.run_in_executor(self.main, self._print)

    async def sleep(self, delay):
        """Replace the agent's reconnect delay with one fiftieth of it, once retrying is allowed."""
        self.drops.put_nowait(delay)
        await self.retry.wait()
        await asyncio.sleep(min(delay / 50, 0.3))

    async def load(self):
        await super().load()
        while self.scheduled:
            await asyncio.to_thread(self.scheduled.pop(0))

    async def stop(self):
        self.running = self.started = self.hung = False
        self.unanswered.clear()
        await self.call('on_server_stop', 0)


def target():
    return next(server for server in hub.servers() if server.name == NAME)


async def reaches(server, expected):
    """Wait until the server shows the expected (connected, state, version, proxy)."""
    deadline = asyncio.get_running_loop().time() + 5
    while True:
        actual = server.connected, server.state, server.version, server.proxy
        if actual == expected or asyncio.get_running_loop().time() > deadline:
            break
        await asyncio.sleep(0.005)
    assert actual == expected


async def fails(call, code):
    with pytest.raises(hub.RequestError) as error:
        await call
    assert error.value.code == code


async def hang(server, mcdr):
    """Return a query that Minecraft has read and will not answer."""
    mcdr.hung = True
    query = asyncio.create_task(server.execute('list'))
    await asyncio.wait_for(mcdr.received.get(), 5)
    return query


@pytest.fixture
async def link(tmp_path, unused_tcp_port, monkeypatch):
    """A loaded hub and a factory for MCDR instances that hold its current join string."""
    bot = BotQraft(tmp_path, unused_tcp_port)
    created = []

    def create(plugin=lazybot_agent, **options):
        mcdr = Mcdr(plugin, bot.join(), **options)
        monkeypatch.setattr(plugin.client, '_sleep', mcdr.sleep)
        created.append(mcdr)
        return mcdr

    await bot.load()
    try:
        yield bot, create
    finally:
        try:
            for mcdr in created:
                await mcdr.unload()
                mcdr.main.shutdown()
        finally:
            await bot.unload()


@pytest.fixture
async def online(link):
    bot, create = link
    mcdr = create()
    await mcdr.load()
    await reaches(target(), RUNNING)
    return bot, mcdr, target()


async def test_join_string_connects_the_named_server(online):
    other, server = hub.servers()
    assert (other.name, server.name) == (OTHER, NAME)
    assert (server.connected, server.state, server.version, server.proxy) == RUNNING
    assert not other.connected and other.state is None


async def test_agent_accepts_every_query_command(online):
    bot, mcdr, server = online
    assert COMMANDS
    results = await asyncio.gather(*map(server.execute, COMMANDS.values()), return_exceptions=True)
    assert dict(zip(COMMANDS, results)) == {name: mcdr.answer(command) for name, command in COMMANDS.items()}
    assert mcdr.commands == list(COMMANDS.values())


async def test_denied_command_is_never_written(online):
    bot, mcdr, server = online
    await fails(server.execute('stop'), 'command_denied')
    # The console is serial, so an earlier write would show up before this one.
    await server.execute('list')
    assert mcdr.commands == ['list']


async def test_outdated_token_until_config_is_updated(link):
    bot, create = link
    mcdr = create()
    # plan.md: a token is changed by deleting its entry from join.json and reloading the hub.
    await bot.unload()
    path = bot.folder / 'join.json'
    joins = json.loads(path.read_text(encoding='utf-8'))
    del joins[NAME]
    path.write_text(json.dumps(joins), encoding='utf-8')
    await bot.load()
    server = target()
    await mcdr.load()
    for _ in range(3):
        await asyncio.wait_for(mcdr.drops.get(), 5)
        assert not server.connected and server.state is None
    await mcdr.unload()
    mcdr.join = bot.join()
    await mcdr.load()
    await reaches(server, RUNNING)
    assert await server.execute('list') == mcdr.answer('list')


async def test_hub_reload_during_a_query(online):
    bot, mcdr, server = online
    query = await hang(server, mcdr)
    await bot.unload()
    await fails(query, 'disconnected')
    await bot.load()
    await reaches(target(), RUNNING)
    # The console stays occupied by the abandoned query until its marker arrives.
    following = asyncio.create_task(target().execute('tick rate'))
    await mcdr.resume()
    assert await following == mcdr.answer('tick rate')


async def test_agents_sharing_a_join_string(link, monkeypatch):
    bot, create = link
    # MCDR gives every instance its own copy of the plugin modules.
    with monkeypatch.context() as patch:
        for module in [name for name in sys.modules if name.partition('.')[0] == 'lazybot_agent']:
            patch.delitem(sys.modules, module)
        copy = importlib.import_module('lazybot_agent')
    older, newest = create(label='first'), create(copy, label='second')
    older.retry.clear()
    newest.retry.clear()
    await older.load()
    await reaches(target(), RUNNING)
    await newest.load()
    for _ in range(4):
        await asyncio.wait_for(older.drops.get(), 5)
        assert await target().execute('list') == newest.answer('list')
        newest.retry.clear()
        older.retry.set()
        older, newest = newest, older

    # Both now retry freely. Each query ends with one agent's answer or with the loss of its connection.
    older.retry.set()
    newest.retry.set()
    outcomes = []
    async with asyncio.timeout(5):
        while older.drops.qsize() < 4 or newest.drops.qsize() < 4:
            try:
                outcomes.append((await target().execute('list'))[0])
            except hub.RequestError as error:
                outcomes.append(error.code)
            await asyncio.sleep(0)
    assert {'first', 'second'} <= set(outcomes) <= {'first', 'second', 'disconnected'}


async def test_silent_console_times_out_in_the_agent(online, monkeypatch):
    bot, mcdr, server = online
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:
        patch.setattr(lazybot_agent.client, '_TIMEOUT', 0.25)
        start = loop.time()
        await fails(await hang(server, mcdr), 'timeout')
        # The hub's own limit keeps its real length, so an earlier timeout can only be the agent's.
        assert loop.time() - start < hub.connection._REQUEST_TIMEOUT
        await fails(server.execute('tick rate'), 'busy')
    await mcdr.resume()
    assert await server.execute('tick query') == mcdr.answer('tick query')
    assert mcdr.commands == ['list', 'tick query']


async def test_minecraft_restart_during_a_query(online):
    bot, mcdr, server = online
    query = await hang(server, mcdr)
    await mcdr.stop()
    await fails(query, 'server_not_ready')
    await reaches(server, (True, 'stopped', None, False))
    mcdr.running, mcdr.version = True, None
    await mcdr.call('on_server_start')
    await reaches(server, (True, 'starting', None, False))
    mcdr.started, mcdr.version = True, '1.21'
    await mcdr.call('on_server_startup')
    await reaches(server, (True, 'running', '1.21', False))
    assert await server.execute('list') == mcdr.answer('list')


async def test_agent_unload_during_a_query(online):
    bot, mcdr, server = online
    query = await hang(server, mcdr)
    await mcdr.unload()
    await fails(query, 'disconnected')
    await reaches(server, (False, 'running', '1.20.1', False))


async def test_proxy_reports_status_only(link):
    bot, create = link
    mcdr = create(handler='velocity_handler', version=None)
    await mcdr.load()
    await reaches(target(), (True, 'running', None, True))
    status = await target().status()
    assert status.uptime > 0 and status.memory > 0
    await fails(target().execute('list'), 'command_denied')
    assert mcdr.commands == []
