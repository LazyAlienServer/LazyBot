"""Read the join string issued by LazyBot Hub."""

import json
import re
from urllib.parse import quote, unquote, urlsplit

from mcdreforged.api.types import PluginServerInterface
from yarl import URL


def _parse_join(join: object) -> tuple[URL, str] | None:
    if not isinstance(join, str) or any(c.isspace() or not c.isprintable() for c in join):
        return None
    try:
        parts = urlsplit(join)
        name = unquote(parts.path[1:], errors='strict')
        if (parts.scheme != 'lazybot' or not parts.hostname or not parts.port or parts.username is not None
                or '?' in join or not name.strip() or parts.path != '/' + quote(name, safe='')
                or not re.fullmatch(r'[a-zA-Z0-9._~+/-]+=*', parts.fragment)):
            return None
        return URL.build(scheme='ws', host=parts.hostname, port=parts.port, path='/'), parts.fragment
    except ValueError:
        return None


def load(server: PluginServerInterface) -> tuple[URL, str] | None:
    """Return the hub URL and token, or None when the join string is missing or invalid."""
    try:
        config = server.load_config_simple('config.json', {'join': ''}, echo_in_console=False, failure_policy='raise')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return _parse_join(config.get('join')) if isinstance(config, dict) else None
