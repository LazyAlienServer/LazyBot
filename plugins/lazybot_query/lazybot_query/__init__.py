"""QQ commands that query a Minecraft server network through lazybot_hub."""
import asyncio
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TypeVar

import lazybot_hub
from botqraft.api.command import QQCommandSource, SimpleCommandBuilder
from botqraft.api.types import QQPluginServerInterface
from lazybot_hub import RequestError, Server

from . import parsing
from .parsing import Players

T = TypeVar('T')

ONLINE = '在线'
STARTING = '启动中'
STOPPED = '已停止'
DISCONNECTED = '失联'
UNRESPONSIVE = '无响应'
CARPET_UNAVAILABLE = 'Carpet 脚本不可用'
NO_SERVERS = '没有可查询的服务器'

# A None state may still turn out to be a proxy, so it must not receive commands.
_STATE_TEXT = {'stopped': STOPPED, 'starting': STARTING, None: '状态未知'}
_ERROR_TEXT = {
    'timeout': UNRESPONSIVE,
    'busy': UNRESPONSIVE,
    'disconnected': DISCONNECTED,
    'command_denied': 'agent 版本过旧，需要更新',
}

_TICK_QUERY_SINCE = (1, 20, 3)
_DEFAULT_TARGET_TPS = 20.0

# Plain text is submitted to QQ as is, and QQ uses <...> tags for mentions.
_NEUTRALIZE_TAGS = str.maketrans('<>', '＜＞')


def _unavailable(server: Server) -> str | None:
    """Describe why the server cannot be queried now, or return None when it is running."""
    if not server.connected:
        return DISCONNECTED
    return _STATE_TEXT.get(server.state)


def _error_text(server: Server, error: RequestError) -> str:
    # The hub updates the state before it raises server_not_ready. A server that is not starting has stopped.
    if error.code == 'server_not_ready':
        return STARTING if server.state == 'starting' else STOPPED
    return _ERROR_TEXT[error.code]


async def _attempt(request: Awaitable[T]) -> T | RequestError:
    try:
        return await request
    except RequestError as error:
        return error


async def _ask(server: Server, query: Callable[[Server], Awaitable[T]]) -> T | str:
    """Query a running server, or return the text that explains why there is no result."""
    if text := _unavailable(server):
        return text
    result = await _attempt(query(server))
    return _error_text(server, result) if isinstance(result, RequestError) else result


def _backends() -> list[Server]:
    return [server for server in lazybot_hub.servers() if not server.proxy]


async def _query_players(server: Server) -> Players | str:
    players = parsing.parse_players(await server.execute(parsing.PLAYER_TYPES))
    return CARPET_UNAVAILABLE if players is None else players


def _players_entry(name: str, players: Players) -> str:
    if not players.real and not players.bots:
        return f'{name}：无人在线'
    lines = [f'{name}：']
    for label, names in (('玩家', players.real), ('假人', players.bots)):
        if names:
            lines.append(f'  {label} {len(names)}：' + '、'.join(names).translate(_NEUTRALIZE_TAGS))
    return '\n'.join(lines)


async def list_reply() -> str:
    """Build the /list reply."""
    servers = _backends()
    if not servers:
        return NO_SERVERS
    results = await asyncio.gather(*(_ask(server, _query_players) for server in servers))
    entries = [f'{server.name}：{result}' if isinstance(result, str) else _players_entry(server.name, result)
               for server, result in zip(servers, results)]
    answered = [result for result in results if not isinstance(result, str)]
    if answered:
        real = sum(len(players.real) for players in answered)
        bots = sum(len(players.bots) for players in answered)
        partial = '（部分服务器未统计）' if len(answered) < len(servers) else ''
        entries.insert(0, f'全服：玩家 {real}，假人 {bots}{partial}')
    return '\n'.join(entries)


async def _query_target_tps(server: Server) -> float:
    lines = await _attempt(server.execute(parsing.TICK_RATE))
    if isinstance(lines, RequestError):
        if lines.code == 'server_not_ready':
            raise lines
        return _DEFAULT_TARGET_TPS
    target = parsing.parse_tick_rate(lines)
    return _DEFAULT_TARGET_TPS if target is None else target


async def _query_mspt(server: Server) -> str:
    version = parsing.parse_version(server.version)
    result = None
    if version is None or version >= _TICK_QUERY_SINCE:
        result = parsing.parse_tick_query(await server.execute(parsing.TICK_QUERY))
        if result is None and version is not None:
            return '无法读取 MSPT'
    if result is None:
        times = parsing.parse_tick_times(await server.execute(parsing.TICK_TIMES))
        if times is None:
            return CARPET_UNAVAILABLE
        result = await _query_target_tps(server), times
    target, times = result
    tps = min(target, 1000 / times.average) if times.average else target
    return f'MSPT {times.average:.2f}，P95 {times.p95:.2f}，估算 TPS {tps:.1f}'


async def mspt_reply() -> str:
    """Build the /mspt reply."""
    servers = _backends()
    if not servers:
        return NO_SERVERS
    results = await asyncio.gather(*(_ask(server, _query_mspt) for server in servers))
    return '\n'.join(f'{server.name}：{result}' for server, result in zip(servers, results))


def _format_uptime(seconds: float) -> str:
    minutes = int(seconds) // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f'{days} 天 {hours} 小时'
    return f'{hours} 小时 {minutes} 分' if hours else f'{minutes} 分钟'


def _format_memory(size: int) -> str:
    return f'{size / 2 ** 30:.1f} GB' if size >= 2 ** 30 else f'{size / 2 ** 20:.0f} MB'


async def _status_entry(server: Server) -> str:
    text = _unavailable(server)
    details = [server.version] if server.version and not server.proxy else []
    if text in (None, STARTING):
        requests = [server.status()]
        if text is None and not server.proxy:
            requests.append(server.execute(parsing.LIST))
        process, *answers = await asyncio.gather(*map(_attempt, requests))
        text = text or ONLINE
        not_ready = next((result for result in (process, *answers)
                          if isinstance(result, RequestError) and result.code == 'server_not_ready'), None)
        if not_ready is not None:
            text = _error_text(server, not_ready)
            # The other request may have answered just before the server went down.
            answers = []
            if text == STOPPED:
                process = not_ready
        if not isinstance(process, RequestError):
            details += [f'运行 {_format_uptime(process.uptime)}', f'内存 {_format_memory(process.memory)}']
        elif process.code == 'disconnected':
            text = DISCONNECTED
        for lines in answers:
            if isinstance(lines, RequestError):
                text = _error_text(server, lines)
            else:
                text = ONLINE
                if count := parsing.parse_count(lines):
                    details.append(f'{count} 人')
    entry = f'{server.name}：{text}'
    return f'{entry}\n  ' + '，'.join(details) if details else entry


async def status_reply() -> str:
    """Build the /status reply."""
    servers = lazybot_hub.servers()
    if not servers:
        return NO_SERVERS
    return '\n'.join(await asyncio.gather(*map(_status_entry, servers)))


async def _answer(source: QQCommandSource, build_reply: Callable[[], Awaitable[str]]) -> None:
    source.reply(await build_reply())


def on_load(server: QQPluginServerInterface, prev_module: ModuleType | None) -> None:
    # Command callbacks share one synchronous thread, so the queries run on the asynchronous executor.
    builder = SimpleCommandBuilder()
    builder.command('/list', lambda source: server.schedule_task(_answer(source, list_reply)))
    builder.command('/status', lambda source: server.schedule_task(_answer(source, status_reply)))
    builder.command('/mspt', lambda source: server.schedule_task(_answer(source, mspt_reply)))
    builder.register(server)
    server.register_help_message('/list', {'zh_cn': '查看各服在线玩家和假人', 'en_us': 'List players and bots'})
    server.register_help_message('/status', {'zh_cn': '查看各服运行状态', 'en_us': 'Show server status'})
    server.register_help_message('/mspt', {'zh_cn': '查看各服 MSPT 和估算 TPS', 'en_us': 'Show MSPT, estimated TPS'})
