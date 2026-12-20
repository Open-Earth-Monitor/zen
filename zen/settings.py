"""The settings of zen: times, tries and limits, set in a TOML file.

``defaults.toml``, in the package, has every option with its default and what it does. A person
changes an option in a file of the user: the file that the variable ``ZEN_CONFIG`` names, or else
``zen/config.toml`` in ``~/.config`` (in ``%APPDATA%`` on Windows). Only the options written there
change. An argument of a call, or an attribute of the client, wins over the file.

The file is read at the first use, not when zen is imported. A token never goes in it.

Run ``python -m zen settings`` to see each value and where it comes from, and
``python -m zen settings --create`` to make the file of the user, with every option as a comment.

Examples:
    ::

        import zen
        from zen.settings import get

        with open('project.toml', 'w') as file:
            file.write('[upload]\\nmax_tries = 30')
        zen.configure('project.toml')  # use this file in the script
        get('upload.max_tries')
        zen.configure()                # use the file of the user again
"""

import difflib
import json
import logging
import math
import os
import re
import sys
import threading
import tomllib
from typing import Any

__all__ = ['configure', 'create', 'default', 'get', 'main', 'source', 'user_file']

# The loader of the package reads it, so it works from a zip too
_DEFAULTS_TEXT: str = __loader__.get_data(
    os.path.join(os.path.dirname(__file__), 'defaults.toml')
).decode('utf-8')

# What the TOML of the defaults cannot tell: the least value of a number, if it must be above
# it (True) or may be it (False), and the unit. Seconds may be decimal; the others are whole.
_LIMITS: dict[str, tuple[int, bool, str]] = {
    'requests.connect_timeout': (0, True, 'seconds'),
    'requests.read_timeout': (0, True, 'seconds'),
    'requests.send_timeout': (0, True, 'seconds'),
    'requests.read_tries': (1, False, ''),
    'requests.read_delay': (0, False, 'seconds'),
    'rate_limit.max_waits': (0, False, ''),
    'rate_limit.max_wait': (0, False, 'seconds'),
    'rate_limit.default_wait': (0, True, 'seconds'),
    'upload.max_tries': (1, False, ''),
    'upload.min_delay': (0, False, 'seconds'),
    'upload.max_delay': (0, False, 'seconds'),
    'upload.same_error_tries': (2, False, ''),
    'upload.same_error_seconds': (0, False, 'seconds'),
    'files.chunk_size': (1024, False, 'bytes'),
    'dataset.record_limit': (1, False, 'bytes'),
}
_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')
_SECRETS = ('token', 'password', 'secret')


def _flat(data: dict[str, Any]) -> dict[str, Any]:
    return {
        f'{section}.{key}': value for section, table in data.items() for key, value in table.items()
    }


_DEFAULTS: dict[str, Any] = _flat(tomllib.loads(_DEFAULTS_TEXT))

_lock = threading.RLock()
# (values, where each value comes from, the file given to configure or None); None before the
# first use
_state: tuple[dict[str, Any], dict[str, str], str | None] | None = None


def _known(name: str) -> None:
    if name not in _DEFAULTS:
        raise KeyError(f'There is no setting {name!r}.')


def default(name: str) -> Any:
    """The value of an option in ``defaults.toml``, with no look at the file of the user."""
    _known(name)
    return _DEFAULTS[name]


def user_file() -> str:
    """The path of the file of the user. It does not make the file."""
    named = os.environ.get('ZEN_CONFIG')
    if named:
        return os.path.expanduser(named)
    home = os.path.expanduser('~')
    if os.name == 'nt':
        base = os.environ.get('APPDATA') or os.path.join(home, 'AppData', 'Roaming')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(home, '.config')
    return os.path.join(base, 'zen', 'config.toml')


def _expected(name: str) -> str:
    """What an option accepts, for an error."""
    if isinstance(_DEFAULTS[name], str):
        if name == 'log.level':
            return 'one of ' + ', '.join(_LEVELS)
        return 'a text that is not empty'
    minimum, above, unit = _LIMITS[name]
    if unit == 'seconds':
        kind = 'a number of seconds'
    else:
        kind = 'a whole number' + (' of bytes' if unit == 'bytes' else '')
    return f'{kind}, ' + (f'above {minimum}' if above else f'{minimum} or more')


def _checked(path: str, name: str, value: Any) -> Any:
    """The value of an option, or a ValueError that names the file, the option and what is
    expected. The name is one of an option, never a secret, so the value may be shown."""
    ok = True
    if isinstance(_DEFAULTS[name], str):
        ok = isinstance(value, str) and bool(value.strip())
        if ok and name == 'log.level':
            value = value.upper()
            ok = value in _LEVELS
    else:
        minimum, above, unit = _LIMITS[name]
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        ok = ok and (unit == 'seconds' or isinstance(value, int))
        ok = ok and (not isinstance(value, float) or math.isfinite(value))
        ok = ok and (value > minimum if above else value >= minimum)
    if not ok:
        try:
            shown = repr(value)
        except ValueError:
            shown = 'a number that is too long'
        shown = shown if len(shown) <= 40 else shown[:37] + '...'
        raise ValueError(f'{path}: {name} = {shown} is not valid. Expected {_expected(name)}.')
    return value


def _find_secret(data: Any, where: str = '') -> str | None:
    """The first key that looks like a token, a password or a secret, at any depth."""
    items = data.items() if isinstance(data, dict) else []
    for key, value in items:
        if any(word in str(key).lower() for word in _SECRETS):
            return f'{where}{key}'
        found = _find_secret(value, f'{where}{key}.')
        if found:
            return found
    if isinstance(data, list):
        for value in data:
            found = _find_secret(value, where)
            if found:
                return found
    return None


def _can_be_there(path: str) -> bool:
    """Can the file of the user be there? Not in a folder that cannot be opened, such as the one of
    another person: who never made the file needs no error."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return False
    except OSError:
        return True  # The error comes when it is read, with its path
    return True


def _parse(path: str) -> dict[str, Any]:
    """The TOML of a file as data, or the error that tells why not."""
    try:
        with open(path, 'rb') as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise ValueError(f'{path}: the file cannot be read: {error.strerror or error}.') from None
    try:
        return tomllib.loads(raw.decode('utf-8-sig'))
    except UnicodeDecodeError:
        raise ValueError(f'{path}: the file is not text in UTF-8.') from None
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f'{path}: the file is not valid TOML: {error}.') from None
    except (ValueError, RecursionError):
        raise ValueError(
            f'{path}: the file is not valid TOML: a number is too long, or the brackets are too '
            + 'deep.'
        ) from None


def _options(path: str, data: dict[str, Any]) -> dict[str, Any]:
    """The options a file sets, each checked. The first fault is the error."""
    secret = _find_secret(data)
    if secret:
        raise ValueError(
            f'{path}: the key {secret!r} looks like a token, a password or a secret. None of '
            + 'these goes in this file: give the token as an argument of the call.'
        )
    sections = sorted({name.split('.')[0] for name in _DEFAULTS})
    found: dict[str, Any] = {}
    for section, table in data.items():
        if not isinstance(table, dict):
            if section in sections:
                raise ValueError(f'{path}: {section} must be a section: write [{section}].')
            hint = [name for name in _DEFAULTS if name.split('.')[1] == section]
            where = f' It belongs to the section [{hint[0].split(".")[0]}].' if hint else ''
            raise ValueError(f'{path}: {section!r} is out of a section.{where}')
        if section not in sections:
            near = difflib.get_close_matches(section, sections, n=1)
            hint = f' Did you mean [{near[0]}]?' if near else ' The sections are: '
            hint = hint if near else hint + ', '.join(sections) + '.'
            raise ValueError(f'{path}: unknown section [{section}].{hint}')
        for key, value in table.items():
            name = f'{section}.{key}'
            if name not in _DEFAULTS:
                near = difflib.get_close_matches(name, list(_DEFAULTS), n=1)
                hint = f' Did you mean {near[0]}?' if near else ''
                raise ValueError(f'{path}: unknown option {name}.{hint}')
            found[name] = _checked(path, name, value)
    return found


def _load(file: str | os.PathLike[str] | None) -> tuple[dict[str, Any], dict[str, str]]:
    """The values and their sources, with nothing changed in memory."""
    values = dict(_DEFAULTS)
    sources = dict.fromkeys(_DEFAULTS, 'default')
    path = os.path.expanduser(os.fspath(file)) if file is not None else user_file()
    named = file is not None or bool(os.environ.get('ZEN_CONFIG'))
    try:
        if not named and not _can_be_there(path):
            return values, sources
        data = _parse(path)
    except FileNotFoundError:
        if file is not None:
            raise FileNotFoundError(f'The settings file {path} does not exist.') from None
        if named:
            raise FileNotFoundError(
                f'The variable ZEN_CONFIG names {path}, which does not exist.'
            ) from None
        return values, sources
    for name, value in _options(path, data).items():
        values[name] = value
        sources[name] = path
    low, high = values['upload.min_delay'], values['upload.max_delay']
    if low > high:
        raise ValueError(
            f'{path}: upload.min_delay ({low}) must not be above upload.max_delay ({high}).'
        )
    return values, sources


# The level of the logger before the one of a file, and the one that the file gave
_level: tuple[int, int] | None = None


def _set_level(level: str | None) -> None:
    """Gives the logger the level of a file, or with None the level that it had before."""
    global _level
    logger = logging.getLogger('zen')
    before = logger.level
    if _level is not None and logger.level == _level[1]:
        before = _level[0]
    if level is None:
        if _level is not None:
            logger.setLevel(before)
            _level = None
        return
    logger.setLevel(level)
    _level = (before, logger.level)


def _install(values: dict[str, Any], sources: dict[str, str], explicit: str | None) -> None:
    """Takes the values in use, and sets the log level when the file has it."""
    global _state
    _state = (values, sources, explicit)
    _set_level(None if sources['log.level'] == 'default' else values['log.level'])


def configure(file: str | os.PathLike[str] | None = None) -> None:
    """Uses this file in place of the file of the user, and reads it now.

    With ``None``, the file of the user is used again, and read again. When the file is wrong,
    an error is raised and the settings stay as they were.

    Args:
        file (Optional[str]=None): The path of a TOML file.

    Raises:
        FileNotFoundError: The file does not exist.
        ValueError: The file is not valid, with the option and what is expected.
    """
    with _lock:
        values, sources = _load(file)
        _install(values, sources, None if file is None else os.fspath(file))


def _current() -> tuple[dict[str, Any], dict[str, str], str | None]:
    if _state is None:
        with _lock:
            if _state is None:
                values, sources = _load(None)
                level = logging.getLogger('zen').level
                _install(values, sources, None)
                if level not in (logging.NOTSET, getattr(logging, _DEFAULTS['log.level'])):
                    logging.getLogger('zen').setLevel(level)  # The script set it: it wins
    assert _state is not None
    return _state


def get(name: str) -> Any:
    """The value of an option now, such as ``get('upload.max_tries')``.

    The file is read at the first call.

    Raises:
        KeyError: There is no such option.
        ValueError: The file of the user is not valid.
    """
    _known(name)
    return _current()[0][name]


def source(name: str) -> str:
    """The path of the file that gives the value of an option, or ``'default'``."""
    _known(name)
    return _current()[1][name]


def create(file: str | None = None) -> str:
    """Makes the file of the user, a copy of ``defaults.toml`` with each option as a comment.

    The file changes nothing until a person takes the ``#`` away from an option. The missing
    folders are made. A file that exists is never changed.

    Args:
        file (Optional[str]=None): Another path. The default is the file of the user.

    Returns:
        str: The path of the file.

    Raises:
        FileExistsError: The file exists already.
    """
    path = os.path.expanduser(os.fspath(file)) if file is not None else user_file()
    text = re.sub(r'^(?=\w+[ \t]*=)', '# ', _DEFAULTS_TEXT, flags=re.MULTILINE)
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, 'x', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    return path


def _toml(value: Any) -> str:
    return json.dumps(value) if isinstance(value, str) else repr(value)


def main(arguments: list[str] | None = None) -> int:
    """The command ``python -m zen settings``. It gives the code of the exit.

    With no argument it prints one line for each option: ``name = value  (source)``. With
    ``--create`` it makes the file of the user and prints its path.
    """
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    usage = 'usage: python -m zen settings [--create]'
    if arguments in (['-h'], ['--help']):
        print(usage)
        return 0
    if arguments not in ([], ['--create']):
        print(usage, file=sys.stderr)
        return 2
    try:
        if arguments:
            print(create())
            return 0
        if _state is None or _state[2] is None:
            configure(None)
        for name in _DEFAULTS:
            print(f'{name} = {_toml(get(name))}  ({source(name)})')
    except FileExistsError as error:
        print(f'The file {error.filename} exists already. It was not changed.', file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0
