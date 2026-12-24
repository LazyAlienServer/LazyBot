"""The /status command."""
import asyncio

import lazybot_hub
from lazybot_hub import RequestError, Server

from . import outcome, parsing


def _format_uptime(seconds: float) -> str:
    minutes = int(seconds) // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f'{days} 天 {hours} 小时'
    return f'{hours} 小时 {minutes} 分' if hours else f'{minutes} 分钟'


def _format_memory(size: int) -> str:
    return f'{size / 2 ** 30:.1f} GB' if size >= 2 ** 30 else f'{size / 2 ** 20:.0f} MB'


async def _entry(server: Server) -> str:
    text = outcome.unavailable(server)
    details = [outcome.literal(server.version)] if server.version and not server.proxy else []
    if text in (None, outcome.STARTING):
        requests = [server.status()]
        if text is None and not server.proxy:
            requests.append(server.execute(parsing.LIST))
        process, *answers = await asyncio.gather(*map(outcome.attempt, requests))
        text = text or outcome.ONLINE
        not_ready = next((result for result in (process, *answers)
                          if isinstance(result, RequestError) and result.code == 'server_not_ready'), None)
        if not_ready is not None:
            text = outcome.error_text(server, not_ready)
            # The other request may have answered just before the server went down.
            answers = []
            if text == outcome.STOPPED:
                process = not_ready
        if not isinstance(process, RequestError):
            details += [f'运行 {_format_uptime(process.uptime)}', f'内存 {_format_memory(process.memory)}']
        elif process.code == 'disconnected':
            text = outcome.OFFLINE
        for lines in answers:
            if isinstance(lines, RequestError):
                text = outcome.error_text(server, lines)
            else:
                text = outcome.ONLINE
                if count := parsing.parse_count(lines):
                    details.append(f'{count} 人')
    entry = f'{outcome.title(server.name)}：{text}'
    return f'{entry}\n> ' + '，'.join(details) if details else entry


async def reply() -> str:
    """Build the /status reply in Markdown."""
    servers = lazybot_hub.servers()
    if not servers:
        return outcome.NO_SERVERS
    return '\n\n'.join(await asyncio.gather(*map(_entry, servers)))
