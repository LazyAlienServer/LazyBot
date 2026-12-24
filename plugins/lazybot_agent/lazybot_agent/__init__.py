"""Connect an MCDR server to LazyBot Hub."""

import asyncio
from types import ModuleType

from mcdreforged.api.types import PluginServerInterface

from . import config
from .client import Agent

_agent: Agent | None = None


def on_load(server: PluginServerInterface, prev_module: ModuleType | None) -> None:
    """Register the filter before opening a connection."""
    global _agent
    settings = config.load(server)
    if not settings:
        server.logger.error('Missing or invalid join in config.json. Copy the join string from LazyBot Hub.')
        return
    agent = _agent = Agent(server, *settings)

    def activate() -> None:
        # MCDR refreshes the filter registry after on_load, before this sync executor turn.
        if _agent is agent:
            agent.activate()

    server.register_info_filter(agent.console)
    server.schedule_task(activate)


def on_unload(server: PluginServerInterface) -> None:
    """Wait for the loop to close the session without scheduling more MCDR work."""
    global _agent
    agent, _agent = _agent, None
    if agent:
        asyncio.run_coroutine_threadsafe(agent.close(), agent.loop).result(timeout=1.9)


def on_server_start(server: PluginServerInterface) -> None:
    """Publish startup in progress after MCDR resets the version."""
    if _agent:
        _agent.loop.call_soon_threadsafe(_agent.transition, 'starting')


def on_server_startup(server: PluginServerInterface) -> None:
    """Enable console queries once Minecraft has started."""
    if _agent:
        _agent.loop.call_soon_threadsafe(_agent.transition, 'running')


def on_server_stop(server: PluginServerInterface, return_code: int | None) -> None:
    """Invalidate commands and pending replies for the stopped process."""
    if _agent:
        _agent.loop.call_soon_threadsafe(_agent.transition, 'stopped')
