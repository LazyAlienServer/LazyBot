"""Query servers and turn unavailable states and request errors into Markdown reply text."""
from collections.abc import Awaitable, Callable
from typing import TypeVar

import lazybot_hub
from botqraft.api.qtext import QMarkdown
from lazybot_hub import RequestError, Server

T = TypeVar('T')

ONLINE = '在线'
STARTING = '启动中'
STOPPED = '已停止'
OFFLINE = '离线'
UNRESPONSIVE = '无响应'
CARPET_UNAVAILABLE = 'Carpet 脚本不可用'
NO_SERVERS = '没有可查询的服务器'

# A None state may still turn out to be a proxy, so it must not receive commands.
_STATE_TEXT = {'stopped': STOPPED, 'starting': STARTING, None: '状态未知'}
_ERROR_TEXT = {
    'timeout': UNRESPONSIVE,
    'busy': UNRESPONSIVE,
    'disconnected': OFFLINE,
    'command_denied': 'agent 版本过旧，需要更新',
}


def literal(text: str) -> str:
    """Escape text that comes from a server or the hub config for use in a Markdown reply."""
    return QMarkdown().append(text).text


def title(name: str) -> str:
    """Format a server name as the start of its entry."""
    return f'**{literal(name)}**'


def backends() -> list[Server]:
    """Return the servers that accept commands. A proxy that never connected is still included."""
    return [server for server in lazybot_hub.servers() if not server.proxy]


def unavailable(server: Server) -> str | None:
    """Describe why the server cannot be queried now, or return None when it is running."""
    if not server.connected:
        return OFFLINE
    return _STATE_TEXT.get(server.state)


def error_text(server: Server, error: RequestError) -> str:
    """Describe a failed request."""
    # The hub updates the state before it raises server_not_ready. A server that is not starting has stopped.
    if error.code == 'server_not_ready':
        return STARTING if server.state == 'starting' else STOPPED
    return _ERROR_TEXT[error.code]


async def attempt(request: Awaitable[T]) -> T | RequestError:
    """Return a RequestError instead of raising it, so that gathered requests all finish."""
    try:
        return await request
    except RequestError as error:
        return error


async def ask(server: Server, query: Callable[[Server], Awaitable[T]]) -> T | str:
    """Query a running server, or return the text that explains why there is no result."""
    if text := unavailable(server):
        return text
    result = await attempt(query(server))
    return error_text(server, result) if isinstance(result, RequestError) else result
