"""The /list command."""
import asyncio

from lazybot_hub import Server

from . import outcome, parsing
from .parsing import Players

# Plain text is submitted to QQ as is, and QQ uses <...> tags for mentions.
_NEUTRALIZE_TAGS = str.maketrans('<>', '＜＞')


async def _query(server: Server) -> Players | str:
    players = parsing.parse_players(await server.execute(parsing.PLAYER_TYPES))
    return outcome.CARPET_UNAVAILABLE if players is None else players


def _entry(name: str, players: Players) -> str:
    if not players.real and not players.bots:
        return f'{name}：无人在线'
    lines = [f'{name}：']
    for label, names in (('玩家', players.real), ('假人', players.bots)):
        if names:
            lines.append(f'  {label} {len(names)}：' + '、'.join(names).translate(_NEUTRALIZE_TAGS))
    return '\n'.join(lines)


async def reply() -> str:
    """Build the /list reply."""
    servers = outcome.backends()
    if not servers:
        return outcome.NO_SERVERS
    results = await asyncio.gather(*(outcome.ask(server, _query) for server in servers))
    entries = [f'{server.name}：{result}' if isinstance(result, str) else _entry(server.name, result)
               for server, result in zip(servers, results)]
    answered = [result for result in results if not isinstance(result, str)]
    if answered:
        real = sum(len(players.real) for players in answered)
        bots = sum(len(players.bots) for players in answered)
        partial = '（部分服务器未统计）' if len(answered) < len(servers) else ''
        entries.insert(0, f'全服：玩家 {real}，假人 {bots}{partial}')
    return '\n'.join(entries)
