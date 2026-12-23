"""Load the hub's listener settings and maintain the sole copy of agent credentials."""

import json
import re
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit

_DEFAULT = {'host': '127.0.0.1', 'port': 5801, 'public_host': '127.0.0.1', 'servers': []}


def _write(path: Path, data: dict) -> None:
    temporary = path.with_suffix('.tmp')
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate key')
    return result


def _host(value: object) -> str:
    if not isinstance(value, str) or not value or re.search(r'[\s/?#@]', value):
        raise ValueError('host and public_host must be host names or IP addresses')
    if ':' in value and not value.startswith('['):
        value = f'[{value}]'
    parsed = urlsplit(f'//{value}')
    if not parsed.hostname or parsed.port is not None:
        raise ValueError('host and public_host must not include a port')
    return value


def _tokens(joins: dict) -> dict[str, str]:
    if not isinstance(joins, dict):
        raise ValueError
    tokens = {}
    for name, value in joins.items():
        if not name.strip() or not isinstance(value, str) or re.search(r'\s', value):
            raise ValueError
        url = urlsplit(value)
        if (url.scheme != 'lazybot' or not url.hostname or not url.port or url.username is not None
                or url.path != '/' + quote(name, safe='') or url.query
                or not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', url.fragment)):
            raise ValueError
        tokens[name] = url.fragment
    if len(set(tokens.values())) != len(tokens):
        raise ValueError
    return tokens


def load(folder: Path) -> tuple[str, int, dict[str, str]]:
    """Return the bind address, port and ordered mapping from names to tokens."""
    path = folder / 'config.json'
    if not path.exists():
        _write(path, _DEFAULT)
    config = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(config, dict):
        raise ValueError('config.json must be an object')
    host = _host(config.get('host')).strip('[]')
    public = _host(config.get('public_host'))
    port = config.get('port')
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('port must be an integer from 1 to 65535')
    names = config.get('servers')
    if not isinstance(names, list) or not all(isinstance(name, str) and name.strip() for name in names):
        raise ValueError('servers must be a list of non-empty names')
    if len(names) != len(set(names)):
        raise ValueError('Duplicate server names in servers')

    path = folder / 'join.json'
    try:
        old = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_keys) if path.exists() else {}
        known = _tokens(old)
    except (ValueError, RecursionError):
        raise ValueError('Invalid join.json; repair the file before loading LazyBot Hub') from None
    tokens = {name: known.get(name) or secrets.token_urlsafe(32) for name in names}
    joins = {name: f'lazybot://{public}:{port}/{quote(name, safe="")}#{token}' for name, token in tokens.items()}
    if joins != old or not path.exists():
        _write(path, joins)
    return host, port, tokens
