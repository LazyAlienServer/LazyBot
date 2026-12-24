"""The /mspt command."""
import asyncio

from lazybot_hub import RequestError, Server

from . import outcome, parsing

_TICK_QUERY_SINCE = (1, 20, 3)
_DEFAULT_TARGET_TPS = 20.0


async def _query_target_tps(server: Server) -> float:
    lines = await outcome.attempt(server.execute(parsing.TICK_RATE))
    if isinstance(lines, RequestError):
        if lines.code == 'server_not_ready':
            raise lines
        return _DEFAULT_TARGET_TPS
    target = parsing.parse_tick_rate(lines)
    return _DEFAULT_TARGET_TPS if target is None else target


async def _query(server: Server) -> str:
    version = parsing.parse_version(server.version)
    result = None
    if version is None or version >= _TICK_QUERY_SINCE:
        result = parsing.parse_tick_query(await server.execute(parsing.TICK_QUERY))
        if result is None and version is not None:
            return '无法读取 MSPT'
    if result is None:
        times = parsing.parse_tick_times(await server.execute(parsing.TICK_TIMES))
        if times is None:
            return outcome.CARPET_UNAVAILABLE
        result = await _query_target_tps(server), times
    target, times = result
    tps = min(target, 1000 / times.average) if times.average else target
    return f'MSPT **{times.average:.2f}**，P95 {times.p95:.2f}，TPS ~{tps:.1f}'


async def reply() -> str:
    """Build the /mspt reply in Markdown."""
    servers = outcome.backends()
    if not servers:
        return outcome.NO_SERVERS
    results = await asyncio.gather(*(outcome.ask(server, _query) for server in servers))
    return '\n\n'.join(f'{outcome.title(server.name)}：{result}' for server, result in zip(servers, results))
