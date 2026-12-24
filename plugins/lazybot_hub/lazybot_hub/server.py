"""The public view of one configured server. Underscored members are for the hub only."""

from .connection import Connection, ProcessStatus, RequestError


class Server:
    """One configured server, retaining its last reported state while offline."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.state: str | None = None
        self.version: str | None = None
        self.proxy = False
        self._connection: Connection | None = None

    @property
    def connected(self) -> bool:
        """Whether the agent currently has an authenticated connection."""
        return self._connection is not None

    def _online(self) -> Connection:
        if self._connection is None:
            raise RequestError('disconnected')
        return self._connection

    async def execute(self, command: str) -> list[str]:
        """Return output lines as sent by the agent, or raise RequestError."""
        return await self._online().request('execute', command=command)

    async def status(self) -> ProcessStatus:
        """Return process metrics, or raise RequestError."""
        return await self._online().request('status')

    def _replace(self, connection: Connection | None) -> Connection | None:
        previous, self._connection = self._connection, connection
        if previous is not None:
            previous.disconnect()
        return previous

    def _receive(self, connection: Connection, frame: object) -> None:
        if not isinstance(frame, dict):
            raise ValueError
        if frame.get('type') == 'response':
            connection.respond(frame)
            return
        state, version, proxy = frame.get('state'), frame.get('version'), frame.get('proxy')
        if (frame.get('type') != 'state' or state not in ('stopped', 'starting', 'running')
                or 'version' not in frame or not isinstance(version, str | None) or not isinstance(proxy, bool)):
            raise ValueError
        self.state, self.version, self.proxy = state, version, proxy
