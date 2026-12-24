"""Measure the server's process group."""

import time

import psutil
from mcdreforged.api.types import PluginServerInterface


def read(server: PluginServerInterface) -> dict | str:
    """Return the uptime and memory for a status response, or an error code. Blocks on process queries."""
    oldest = None
    memory = 0
    try:
        pids = server.get_server_pid_all()
    except (psutil.Error, OSError):
        return 'server_not_ready'
    for pid in pids:
        try:
            process = psutil.Process(pid)
            started = process.create_time()
            memory += process.memory_info().rss
        except (psutil.Error, OSError):
            continue
        if oldest is None or started < oldest:
            oldest = started
    if oldest is None:
        return 'server_not_ready'
    return {'uptime': max(0, time.time() - oldest), 'memory': memory}
