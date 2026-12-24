"""QQ commands that query a Minecraft server network through lazybot_hub."""
from collections.abc import Awaitable, Callable
from types import ModuleType

from botqraft.api.command import QQCommandSource, SimpleCommandBuilder
from botqraft.api.qtext import QMarkdown
from botqraft.api.types import QQPluginServerInterface

from . import mspt, players, status


async def _answer(source: QQCommandSource, build_reply: Callable[[], Awaitable[str]]) -> None:
    source.reply(QMarkdown(await build_reply()))


def on_load(server: QQPluginServerInterface, prev_module: ModuleType | None) -> None:
    # Command callbacks share one synchronous thread, so the queries run on the asynchronous executor.
    builder = SimpleCommandBuilder()
    builder.command('/list', lambda source: server.schedule_task(_answer(source, players.reply)))
    builder.command('/status', lambda source: server.schedule_task(_answer(source, status.reply)))
    builder.command('/mspt', lambda source: server.schedule_task(_answer(source, mspt.reply)))
    builder.register(server)
    server.register_help_message('/list', {'zh_cn': '查看各服在线玩家和假人', 'en_us': 'List players and bots'})
    server.register_help_message('/status', {'zh_cn': '查看各服运行状态', 'en_us': 'Show server status'})
    server.register_help_message('/mspt', {'zh_cn': '查看各服 MSPT 和 TPS', 'en_us': 'Show MSPT and TPS'})
