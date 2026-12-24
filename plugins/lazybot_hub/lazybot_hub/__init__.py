"""BotQraft WebSocket hub. Await server queries on the plugin executor loop."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from . import config
from .connection import ProcessStatus, RequestError
from .hub import Hub
from .server import Server

if TYPE_CHECKING:
    from botqraft.api.types import QQPluginServerInterface

__all__ = ['ProcessStatus', 'RequestError', 'Server', 'servers']

# Sync lifecycle callbacks publish the hub. The executor loop owns connections and completes RPCs.
_hub: Hub | None = None


def servers() -> list[Server]:
    """Return all configured servers in order, including agents that never connected."""
    hub = _hub
    return list(hub.agents.values()) if hub is not None else []


def on_load(server: QQPluginServerInterface, prev_module: ModuleType | None) -> None:
    """Load credentials and start listening on the BotQraft executor loop."""
    global _hub
    host, port, tokens = config.load(Path(server.get_data_folder()))
    hub = Hub(server, tokens)
    asyncio.run_coroutine_threadsafe(hub.start(host, port), hub.loop).result()
    _hub = hub


def on_unload(server: QQPluginServerInterface) -> None:
    """Release the listener and all connections before a reload or executor stop."""
    global _hub
    hub, _hub = _hub, None
    if hub is not None:
        asyncio.run_coroutine_threadsafe(hub.runner.cleanup(), hub.loop).result(timeout=1.9)
