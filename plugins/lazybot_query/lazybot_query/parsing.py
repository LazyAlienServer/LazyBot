"""Commands sent to Minecraft and parsers for their console output.

Output may contain unrelated log lines. Every pattern must match a whole line: chat and /me lines carry the
sender's name in front, so a player cannot produce a matching one.
"""
import re
from collections.abc import Iterable
from typing import NamedTuple

# The agent compares whole strings with its allowlist, so these must not change on this side alone.
LIST = 'list'
TICK_QUERY = 'tick query'
TICK_RATE = 'tick rate'
PLAYER_TYPES = "script run map(player('all'),str('%s:%s',_~'name',_~'player_type'))"
TICK_TIMES = "script run t=last_tick_times();str('%.2f %.2f',reduce(t,_a+_,0)/100,sort(t):94)"

_NUMBER = r'(\d+(?:\.\d+)?)'
# The unit is ms, s or µs; a wrongly decoded micro sign can also swallow the "s" after it.
_ELAPSED = r' \(\d+[^\s()]+\)'

# Minecraft 1.15 prints "of a max 20", later versions "of a max of 20".
_COUNT_LINE = re.compile(r'There are (\d+) of a max(?: of)? (\d+) players online:.*')
_PLAYERS_LINE = re.compile(r' = \[(|.+:\w+)\]' + _ELAPSED)
_PLAYER = re.compile(r'(.+?):(\w+)(?:, |$)')
_TICK_TIMES_LINE = re.compile(f' = {_NUMBER} {_NUMBER}{_ELAPSED}')
_TICK_RATE_LINE = re.compile(f'Current tps is: {_NUMBER}')
_TARGET_LINE = re.compile(rf'Target tick rate: {_NUMBER} per second(?: \(ignored, reference only\))?\.')
_AVERAGE_LINE = re.compile(rf'Average time per tick: {_NUMBER}ms(?: \(Target: {_NUMBER}ms\))?')
_PERCENTILES_LINE = re.compile(rf'Percentiles: P50: {_NUMBER}ms P95: {_NUMBER}ms P99: {_NUMBER}ms, sample: \d+')
_RELEASE = re.compile(r'\d+(?:\.\d+){1,2}')


class Players(NamedTuple):
    real: list[str]
    bots: list[str]


class TickTimes(NamedTuple):
    """Average and 95th percentile tick time in milliseconds."""
    average: float
    p95: float


def _find(pattern: re.Pattern[str], lines: Iterable[str]) -> re.Match[str] | None:
    return next((match for line in lines if (match := pattern.fullmatch(line))), None)


def parse_version(version: str | None) -> tuple[int, ...] | None:
    """Return a comparable release version, or None for unknown versions and snapshots."""
    if version is None or not _RELEASE.fullmatch(version):
        return None
    return tuple(map(int, version.split('.')))


def parse_count(lines: Iterable[str]) -> str | None:
    """Return "online/max" from the output of LIST."""
    match = _find(_COUNT_LINE, lines)
    return f'{match[1]}/{match[2]}' if match else None


def parse_players(lines: Iterable[str]) -> Players | None:
    """Return the names from the output of PLAYER_TYPES, or None when no line is a result."""
    match = _find(_PLAYERS_LINE, lines)
    if match is None:
        return None
    players = Players([], [])
    for name, kind in _PLAYER.findall(match[1]):
        (players.bots if kind in ('fake', 'shadow') else players.real).append(name)
    return players


def parse_tick_times(lines: Iterable[str]) -> TickTimes | None:
    """Return the tick times from the output of TICK_TIMES."""
    match = _find(_TICK_TIMES_LINE, lines)
    return TickTimes(float(match[1]), float(match[2])) if match else None


def parse_tick_rate(lines: Iterable[str]) -> float | None:
    """Return the target TPS from the output of TICK_RATE."""
    match = _find(_TICK_RATE_LINE, lines)
    return float(match[1]) if match else None


def parse_tick_query(lines: list[str]) -> tuple[float, TickTimes] | None:
    """Return the target TPS and tick times from the output of TICK_QUERY, or None when any is missing."""
    target = _find(_TARGET_LINE, lines)
    average = _find(_AVERAGE_LINE, lines)
    percentiles = _find(_PERCENTILES_LINE, lines)
    if not (target and average and percentiles):
        return None
    return float(target[1]), TickTimes(float(average[1]), float(percentiles[2]))
