import asyncio
import sys
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import botqraft.api.command
import botqraft.api.types  # noqa: F401  # Loaded first so that patch.dict below does not evict it.
import pytest
from botqraft.api.qtext import QMarkdown
from botqraft.command.command_manager import _execute_entry

LIST = 'list'
QUERY = 'tick query'
RATE = 'tick rate'
PLAYERS = "script run map(player('all'),str('%s:%s',_~'name',_~'player_type'))"
TIMES = "script run t=last_tick_times();str('%.2f %.2f',reduce(t,_a+_,0)/100,sort(t):94)"

DEPRECATED = "'last_tick_times()' is deprecated and soon will be removed. Please consult the docs for their replacement"
NO_QUERY = ['Incorrect argument for command', 'tick query<--[HERE]']
QUERY_OUTPUT = [
    'Steve left the game',
    '* Mallory Average time per tick: 99.0ms',
    'The game is running normally',
    'Target tick rate: 20.0 per second.',
    'Average time per tick: 1.2ms (Target: 50.0ms)',
    'Percentiles: P50: 1.0ms P95: 2.0ms P99: 3.0ms, sample: 100',
]


class RequestError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ProcessStatus:
    uptime: float
    memory: int


class Server:
    """A lazybot_hub.Server whose outputs map a command to its lines, or to an error code."""

    def __init__(self, name, outputs=None, *, connected=True, state='running', version='1.20.1', proxy=False,
                 process=ProcessStatus(93784, 4 * 2 ** 30)):
        self.name, self.connected, self.state, self.version, self.proxy = name, connected, state, version, proxy
        self.outputs = outputs or {}
        self.process = process
        self.commands = []

    async def execute(self, command):
        self.commands.append(command)
        output = self.outputs[command]
        if isinstance(output, str):
            raise RequestError(output)
        return output

    async def status(self):
        if isinstance(self.process, str):
            raise RequestError(self.process)
        return self.process


class ChangingServer(Server):
    """A server that enters another state while a request is waiting."""

    def __init__(self, *args, becomes, **kwargs):
        super().__init__(*args, **kwargs)
        self.becomes = becomes

    async def execute(self, command):
        self.state = self.becomes
        return await super().execute(command)

    async def status(self):
        self.state = self.becomes
        return await super().status()


hub = ModuleType('lazybot_hub')
hub.RequestError, hub.ProcessStatus, hub.Server = RequestError, ProcessStatus, Server
hub.servers = lambda: []
# The fake is visible only during this import, so tests of the real hub are unaffected.
with patch.dict(sys.modules, {'lazybot_hub': hub}):
    import lazybot_query
    from lazybot_query import mspt, players, status

QUERIES = {'/list': players.reply, '/status': status.reply, '/mspt': mspt.reply}
ERRORS = [('timeout', '无响应'), ('busy', '无响应'), ('server_not_ready', '已停止'), ('disconnected', '离线'),
          ('command_denied', '需要更新')]


@pytest.fixture
def ask(monkeypatch):
    async def ask(command, *servers):
        monkeypatch.setattr(hub, 'servers', lambda: list(servers))
        return await QUERIES[command]()
    return ask


@pytest.mark.parametrize('command', QUERIES)
async def test_command_schedules_one_markdown_reply(monkeypatch, command):
    roots, helps, tasks, replies = {}, [], [], []
    plugin_server = SimpleNamespace(
        register_command=lambda root, **_: roots.update(dict.fromkeys(root.literals, root)),
        register_help_message=lambda prefix, message, **_: helps.append(prefix),
        schedule_task=tasks.append,
    )
    lazybot_query.on_load(plugin_server, None)
    assert sorted(roots) == sorted(helps) == ['/list', '/mspt', '/status']

    monkeypatch.setattr(hub, 'servers', lambda: [Server('生存', connected=False)])
    _execute_entry(roots[command], SimpleNamespace(reply=replies.append), command)
    # The callback itself must return before anything is queried or sent.
    assert replies == [] and len(tasks) == 1
    await tasks[0]
    assert len(replies) == 1 and isinstance(replies[0], QMarkdown)
    assert '**生存**：离线' in replies[0].to_payload()['markdown']['content']


@pytest.mark.parametrize('command', QUERIES)
async def test_no_servers(ask, command):
    assert await ask(command) == '没有可查询的服务器'


@pytest.mark.parametrize('command', QUERIES)
@pytest.mark.parametrize('fields, text', [
    ({'connected': False}, '离线'),
    ({'state': 'stopped'}, '已停止'),
    ({'state': 'starting'}, '启动中'),
    ({'state': None}, '状态未知'),
])
async def test_known_state_sends_no_command(ask, command, fields, text):
    servers = [Server('生存', **fields), Server('创造', **fields)]
    reply = await ask(command, *servers)
    assert f'**生存**：{text}' in reply and f'**创造**：{text}' in reply
    assert '全服' not in reply
    assert [server.commands for server in servers] == [[], []]


@pytest.mark.parametrize('command, sent', [('/list', PLAYERS), ('/status', LIST), ('/mspt', TIMES)])
@pytest.mark.parametrize('code, text', ERRORS)
async def test_error_affects_only_its_server(ask, command, sent, code, text):
    good = {LIST: ['There are 1 of a max of 20 players online: Steve'], PLAYERS: [' = [Steve:multiplayer] (8ms)'],
            TIMES: [' = 6.98 17.01 (13ms)'], RATE: ['Current tps is: 20.0']}
    reply = await ask(command, Server('生存', good), Server('创造', {sent: code}), Server('镜像', good))
    positions = [reply.index(name) for name in ('**生存**', '**创造**', '**镜像**')]
    assert positions == sorted(positions)
    failed = reply[positions[1]:positions[2]]
    assert text in failed
    expected = {'/list': 'Steve', '/status': '1/20', '/mspt': '6.98'}[command]
    assert reply.count(expected) == 2 and expected not in failed


@pytest.mark.parametrize('becomes, text', [('stopped', '已停止'), ('starting', '启动中'), ('running', '已停止')])
@pytest.mark.parametrize('command, outputs', [
    ('/list', {PLAYERS: 'server_not_ready'}),
    ('/mspt', {TIMES: 'server_not_ready'}),
    ('/mspt', {TIMES: [' = 6.98 17.01 (13ms)'], RATE: 'server_not_ready'}),
])
async def test_not_ready_shows_current_state(ask, command, outputs, becomes, text):
    assert await ask(command, ChangingServer('生存', outputs, becomes=becomes)) == f'**生存**：{text}'


# Either request may be the one that fails; the other may have answered just before.
@pytest.mark.parametrize('listed, process', [
    ('server_not_ready', ProcessStatus(3900, 2 ** 30)),
    (['There are 0 of a max of 20 players online: '], 'server_not_ready'),
    ('timeout', 'server_not_ready'),
    ('server_not_ready', 'server_not_ready'),
])
@pytest.mark.parametrize('becomes', ['stopped', 'running'])
async def test_status_not_ready_means_stopped(ask, listed, process, becomes):
    server = ChangingServer('生存', {LIST: listed}, process=process, becomes=becomes)
    assert await ask('/status', server) == '**生存**：已停止\n> 1\\.20\\.1'


@pytest.mark.parametrize('listed, process, details', [
    ('server_not_ready', ProcessStatus(3900, 2 ** 30), '1\\.20\\.1，运行 1 小时 5 分，内存 1.0 GB'),
    (['There are 0 of a max of 20 players online: '], 'server_not_ready', '1\\.20\\.1'),
])
async def test_status_not_ready_while_starting(ask, listed, process, details):
    server = ChangingServer('生存', {LIST: listed}, process=process, becomes='starting')
    assert await ask('/status', server) == f'**生存**：启动中\n> {details}'


@pytest.mark.parametrize('becomes, text', [('stopped', '已停止'), ('starting', '启动中'), ('running', '已停止')])
async def test_status_proxy_not_ready(ask, becomes, text):
    proxy = ChangingServer('代理', proxy=True, version=None, process='server_not_ready', becomes=becomes)
    assert await ask('/status', proxy) == f'**代理**：{text}'
    assert proxy.commands == []


@pytest.mark.parametrize('command, sent', [('/list', PLAYERS), ('/status', LIST), ('/mspt', TIMES)])
async def test_servers_are_queried_concurrently(ask, command, sent):
    barrier = asyncio.Barrier(2)

    class Waiting(Server):
        async def execute(self, command):
            await barrier.wait()
            raise RequestError('timeout')

    async with asyncio.timeout(2):
        reply = await ask(command, Waiting('生存'), Waiting('创造'))
    assert reply.count('无响应') == 2


async def test_list_groups_players_and_totals(ask):
    reply = await ask(
        '/list',
        Server('生存', {PLAYERS: [' = [BotOne:fake, Steve:multiplayer, Shady:shadow] (17ms)']}),
        Server('创造', {PLAYERS: [' = [Alex:something_new] (1041碌s)']}),
        Server('镜像', {PLAYERS: [' = [] (8ms)']}),
    )
    assert reply == ('**全服：玩家 2，假人 2**\n\n'
                     '**生存**\n> 玩家 1：Steve\n> 假人 2：BotOne、Shady\n\n'
                     '**创造**\n> 玩家 1：Alex\n\n'
                     '**镜像**：无人在线')


async def test_list_marks_partial_totals(ask):
    reply = await ask('/list', Server('生存', {PLAYERS: [' = [Steve:multiplayer] (8ms)']}), Server('创造', state='stopped'))
    assert reply.startswith('**全服：玩家 1，假人 0**（部分服务器未统计）\n\n')


# "µs" decoded as Latin-1, as UTF-8 with replacement, and as GBK, which also swallows the "s".
@pytest.mark.parametrize('elapsed', ['1041µs', '1041Âµs', '1041\ufffds', '1041祍', '2s'])
async def test_list_accepts_any_time_unit(ask, elapsed):
    assert 'Steve' in await ask('/list', Server('生存', {PLAYERS: [f' = [Steve:multiplayer] ({elapsed})']}))


async def test_list_ignores_mixed_and_forged_lines(ask):
    result = ' = [Mallory:fake] (1ms)'
    reply = await ask('/list', Server('生存', {PLAYERS: [
        'Steve left the game',
        'BotOne[local] logged in with entity id 190 at (0.5, 100.0, 0.5)',
        f'* Mallory {result}', f'<Mallory> {result}', f'[Not Secure] <Mallory> {result}', f'{result} Mallory',
        ' = [BotOne:fake] (17ms)',
    ]}))
    assert reply == '**全服：玩家 0，假人 1**\n\n**生存**\n> 假人 1：BotOne'


@pytest.mark.parametrize('command, sent', [('/list', PLAYERS), ('/mspt', TIMES)])
async def test_carpet_scripts_disabled(ask, command, sent):
    lines = ['Unknown or incomplete command, see below for error', f'{sent}<--[HERE]']
    assert await ask(command, Server('生存', {sent: lines})) == '**生存**：Carpet 脚本不可用'


async def test_names_are_literal(ask):
    reply = await ask('/list', Server('*生存*', {PLAYERS: [' = [<@everyone>:multiplayer, RCY_QWQ:multiplayer] (8ms)']}))
    assert reply.endswith('**\\*生存\\***\n> 玩家 2：&lt;@everyone&gt;、RCY\\_QWQ')


@pytest.mark.parametrize('version', ['1.20.3', '1.20.10', '1.21', '26.1'])
async def test_mspt_uses_tick_query_since_1_20_3(ask, version):
    server = Server('生存', {QUERY: QUERY_OUTPUT}, version=version)
    assert await ask('/mspt', server) == '**生存**：MSPT **1.20**，P95 2.00，TPS ~20.0'
    assert server.commands == [QUERY]


@pytest.mark.parametrize('version', ['1.15.2', '1.20', '1.20.2'])
async def test_mspt_uses_scarpet_before_1_20_3(ask, version):
    server = Server('生存', {TIMES: [DEPRECATED, DEPRECATED, '* Mallory  = 1.00 1.00 (1ms)', ' = 80.00 95.50 (13ms)'],
                             RATE: ['* Mallory Current tps is: 1.0', 'Current tps is: 20.0']},
                    version=version)
    assert await ask('/mspt', server) == '**生存**：MSPT **80.00**，P95 95.50，TPS ~12.5'
    assert server.commands == [TIMES, RATE]


@pytest.mark.parametrize('version', [None, '23w43a', '1.20.3-pre1'])
async def test_mspt_unknown_version_falls_back_to_scarpet(ask, version):
    modern = Server('生存', {QUERY: QUERY_OUTPUT}, version=version)
    old = Server('创造', {QUERY: NO_QUERY, TIMES: [' = 6.98 17.01 (13ms)'], RATE: ['Current tps is: 10.0']}, version=version)
    assert await ask('/mspt', modern, old) == ('**生存**：MSPT **1.20**，P95 2.00，TPS ~20.0\n\n'
                                               '**创造**：MSPT **6.98**，P95 17.01，TPS ~10.0')
    assert modern.commands == [QUERY] and old.commands == [QUERY, TIMES, RATE]


async def test_mspt_reads_sprinting_output(ask):
    lines = ['The game is sprinting', 'Target tick rate: 20.0 per second (ignored, reference only).',
             'Average time per tick: 1.2ms', QUERY_OUTPUT[-1]]
    assert 'MSPT **1.20**，P95 2.00' in await ask('/mspt', Server('生存', {QUERY: lines}, version='1.21'))


async def test_mspt_known_version_does_not_fall_back(ask):
    server = Server('生存', {QUERY: NO_QUERY}, version='1.21')
    assert await ask('/mspt', server) == '**生存**：无法读取 MSPT'
    assert server.commands == [QUERY]


@pytest.mark.parametrize('rate', ['timeout', ['Unknown or incomplete command, see below for error', 'tick rate<--[HERE]']])
async def test_mspt_assumes_20_without_target(ask, rate):
    server = Server('生存', {TIMES: [' = 6.98 17.01 (13ms)'], RATE: rate})
    assert await ask('/mspt', server) == '**生存**：MSPT **6.98**，P95 17.01，TPS ~20.0'


async def test_mspt_zero_average(ask):
    server = Server('生存', {TIMES: [' = 0.00 0.00 (13ms)'], RATE: ['Current tps is: 20.0']})
    assert 'TPS ~20.0' in await ask('/mspt', server)


# The 1.15.2 language file has "of a max %s"; later versions have "of a max of %s".
@pytest.mark.parametrize('line', ['There are 3 of a max of 20 players online: BotOne, Steve, Shady',
                                  'There are 3 of a max 20 players online: BotOne, Steve, Shady'])
async def test_status_online(ask, line):
    server = Server('生存', {LIST: ['* Mallory There are 9 of a max of 9 players online: ', line]})
    assert await ask('/status', server) == '**生存**：在线\n> 1\\.20\\.1，运行 1 天 2 小时，内存 4.0 GB，3/20 人'


async def test_status_keeps_process_details_when_list_times_out(ask):
    reply = await ask('/status', Server('生存', {LIST: 'timeout'}, process=ProcessStatus(3900, 512 * 2 ** 20)))
    assert reply == '**生存**：无响应\n> 1\\.20\\.1，运行 1 小时 5 分，内存 512 MB'


async def test_status_without_process_details(ask):
    server = Server('生存', {LIST: ['There are 0 of a max of 20 players online: ']}, process='timeout')
    assert await ask('/status', server) == '**生存**：在线\n> 1\\.20\\.1，0/20 人'


async def test_proxy_never_receives_commands(ask):
    proxy = Server('代理', proxy=True, version=None, process=ProcessStatus(59, 2 ** 30))
    backend = Server('生存', {PLAYERS: [' = [] (8ms)'], TIMES: [' = 6.98 17.01 (13ms)'], RATE: ['Current tps is: 20.0']})
    assert await ask('/status', proxy) == '**代理**：在线\n> 运行 0 分钟，内存 1.0 GB'
    assert await ask('/status', Server('代理', proxy=True, version=None, process='timeout')) == '**代理**：在线'
    assert await ask('/status', Server('代理', proxy=True, version=None, process='disconnected')) == '**代理**：离线'
    for command in ('/list', '/mspt'):
        reply = await ask(command, proxy, backend)
        assert '代理' not in reply and '生存' in reply
    assert proxy.commands == []
