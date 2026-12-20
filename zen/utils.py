"""
This module provides various functions for loading and saving JSON files, downloading files from the
web, and computing their checksums. It also includes functions for working with string placeholders,
which is a useful feature for creating basic templates.

Examples:
    The primary purpose of these functions is for internal use by the package, but users can also
    utilize them::

        from zen.utils import load_json, save_json, download_file, checksum

        # Create a dictionary to save as JSON
        data = {'name': 'John', 'age': 30}

        # Save the dictionary as JSON to a file
        save_json(data, 'data.json')

        # Load JSON data from a file
        data = load_json('data.json')

        # Download a file from a URL and save it locally
        url = 'https://zenodo.org/api/records/123456/files/land_cover.tif/content'
        dest_file = 'land_cover_copy.tif'
        download_file(url, dest_file)

        # Calculate the MD5 checksum hash of a local file
        filename = 'land_cover_copy.tif'
        hash_value = checksum(filename, 'md5')
        print(f"MD5 hash of file '{filename}': {hash_value}")

"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from dateutil.relativedelta import relativedelta
from tqdm import tqdm

from . import settings
from .http import read_chunks


def merge(dict1: dict[str, Any] | None, dict2: dict[str, Any] | None) -> dict[str, Any]:
    """Merge two dictionaries into a new one. The second one wins; `None` counts as empty."""
    return {**(dict1 or {}), **(dict2 or {})}


class FileReader:
    """Reads a file in chunks, to be sent as the body of a request, with an optional progress bar.

    Each iteration starts at the beginning of the file and of the bar, with the present size of
    the open file as its total, so a request that the service refused can be sent again, also when
    the file changed during the wait. `len()` is that size too.

    Args:
        filename (str): The file to read.
        chunk_size (Optional[int]=None): The number of bytes of each chunk. Defaults to the option
            `files.chunk_size`.
        progress (bool=True): Whether to display a progress bar.

    """

    # None for the class: each object has the number of bytes of its chunks
    chunk_size: int | None = None

    def __init__(self, filename: str, chunk_size: int | None = None, progress: bool = True) -> None:
        self.filename = filename
        self.file_size = os.path.getsize(filename)
        self.chunk_size = settings.get('files.chunk_size') if chunk_size is None else chunk_size
        self.file = open(filename, 'rb')
        self.progress = tqdm(
            total=self.file_size, unit='B', unit_scale=True, unit_divisor=1024, disable=not progress
        )

    def __iter__(self):
        self.file.seek(0)
        self.progress.reset(total=len(self))
        while True:
            data = self.file.read(self.chunk_size)
            if not data:
                break
            yield data
            # Counted only after the chunk was sent
            self.progress.update(len(data))

    def __len__(self) -> int:
        return os.fstat(self.file.fileno()).st_size

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        """Closes the file and the progress bar."""
        self.progress.close()
        self.file.close()


def track(items: Iterable[Any], progress: bool = True) -> Iterator[Any]:
    """Goes through the items with a progress bar.

    Args:
        items (Iterable[Any]): The items.
        progress (bool=True): Show the progress bar?

    Returns:
        Iterator[Any]: The same items.

    """
    return iter(tqdm(items, disable=not progress))


def load_json(file: str) -> Any:
    """
    Load JSON data from a local file. The file is read as UTF-8, with or without a BOM.

    Args:
        file (str): The path to the JSON file.

    Returns:
        Any: Any value stored in a JSON file.

    """
    with open(file, encoding='utf-8-sig') as stream:
        return json.load(stream)


def save_json(data: Any, file: str) -> None:
    """
    Save dictionary data as JSON to a local file.

    The file is written as UTF-8 beside the target and then put in place, so a failure leaves the
    file that was there. The missing folders are created.

    Args:
        data (dict): Any data to be saved into a JSON file.
        file (str): The path to the target JSON file.

    Returns:
        None

    """
    text = json.dumps(data, indent=4)
    dirname = os.path.dirname(file)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    save_chunks([text.encode('utf-8')], file)


valid_schemas = ('http://', 'https://')


def download_file(url: str, dest_file: str) -> str:
    """Download a file from a URL and save it locally.

    This function downloads a file from the specified URL and saves it locally to the provided
    destination path. It is designed to work with files accessible via HTTP or HTTPS URLs. The
    `url` parameter should begin with a valid schema (e.g., 'https://', 'http://') to indicate the
    location of the file.

    After a successful download, the function returns the local path of the downloaded file.

    Args:
        url (str): The URL of the file to be downloaded.
        dest_file (str): The path where the downloaded file should be saved.

    Returns:
        str: The path of the downloaded file.

    Raises:
        ValueError: If the file's URL doesn't start with a valid schema (e.g. 'https://',
            'http://').

    Example:
        >>> url = 'https://zenodo.org/api/records/123456/files/land_cover.tif/content'
        >>> download_file(url, 'local_file.tif')
        'local_file.tif'

    """
    if not url.startswith(valid_schemas):
        raise ValueError(f"Invalid `url` parameter. URL '{url}' is invalid.")
    return save_chunks(read_chunks(url), dest_file)


def file_name(source: str) -> str:
    """The name of a file from its path or URL.

    A URL gives its last part, decoded and with no query. A link to the content of a file in an
    InvenioRDM record, '.../files/<name>/content', gives the name before 'content'.
    """
    if not source.startswith(valid_schemas):
        return os.path.basename(source.rstrip('/'))
    parts = [unquote(part) for part in urlsplit(source).path.split('/') if part]
    if len(parts) >= 3 and parts[-1] == 'content' and parts[-3] == 'files':
        return parts[-2]
    return parts[-1] if parts else source


def upload_rules(
    max_retries: int | None, min_delay: float | None, max_delay: float | None
) -> tuple[int, float, float]:
    """The tries and the two ends of the delay of an upload: the arguments, or else the options
    `upload.max_tries`, `upload.min_delay` and `upload.max_delay`. They are read once, so an
    upload keeps its rules to the end. An end given alone wins over the other end of the options,
    so it is used for both when they cross."""
    tries = settings.get('upload.max_tries') if max_retries is None else max_retries
    low = settings.get('upload.min_delay') if min_delay is None else min_delay
    high = settings.get('upload.max_delay') if max_delay is None else max_delay
    if max_delay is None and min_delay is not None:
        high = max(high, low)
    elif min_delay is None and max_delay is not None:
        low = min(low, high)
    return tries, low, high


def same_content(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Do the `size`, the `date` and the `etag` of a file tell that its content is the same? None of
    them can differ, and the date or the ETag must be known in both: a size is not enough."""
    known = [key for key in ('size', 'date', 'etag') if None not in (old.get(key), new.get(key))]
    return all(old[key] == new[key] for key in known) and bool({'date', 'etag'} & set(known))


def local_name(name: str) -> str:
    """The path for a file of a record, inside a folder. A name with folders keeps them. An absolute
    name, or one with '..', gives its last part, so nothing is written out of the folder."""
    path = name.replace(os.path.sep, '/')
    if os.path.sep == '\\':
        path = path.replace(':', '%3A')  # Windows takes it as a drive, such as 'C:'
    parts = [part for part in path.split('/') if part not in ('', '.')]
    if not parts or parts[-1] == '..':
        return 'file'
    if path.startswith('/') or '..' in parts:
        return parts[-1]
    return os.path.join(*parts)


def _new_file(folder: str, prefix: str, base: str, suffix: str = '') -> tuple[int, str]:
    """Creates a new empty file with a name that no other has. Gives its descriptor and path."""
    # A name has a limit of 255 bytes; its end is kept, with no character cut in the middle
    base = base.encode('utf-8', 'replace')[-100:].decode('utf-8', 'ignore') or 'file'
    while True:
        path = os.path.join(folder, f'{prefix}{os.urandom(6).hex()}{base}{suffix}')
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), path
        except FileExistsError:
            continue


def temp_path(name: str) -> str:
    """A path for a download, in the folder of the option `files.temp_folder`, which is created.

    A relative folder is in the current directory.

    The path is new in each call, also in other processes, and ends in the base name of `name`.
    The file is created empty: who calls it removes the file.

    Args:
        name (str): A name, which can have folders.

    Returns:
        str: The path of the file.

    """
    folder = os.path.join(os.getcwd(), os.path.expanduser(settings.get('files.temp_folder')))
    os.makedirs(folder, exist_ok=True)
    descriptor, path = _new_file(folder, '', '-' + os.path.basename(name))
    os.close(descriptor)
    return path


def save_chunks(
    chunks: Iterable[bytes], dest: str, check: Callable[[str], None] | None = None
) -> str:
    """Writes pieces of bytes to a file.

    The pieces go to a temporary file beside `dest`, which then takes the place of `dest`. If
    anything fails, the temporary file is removed and the file that was at `dest` stays as it was.
    No folder is created. A symbolic link at `dest` is followed. A `dest` that is not a regular
    file, such as a device, is written in place. So is a file that cannot be replaced, such as one
    in a folder that takes no new file: the pieces go first to the temporary folder of the system.
    Only a failure in this last writing in place, such as a full disk, can spoil the file. A file
    that is protected from writing is refused.

    Args:
        chunks (Iterable[bytes]): The pieces.
        dest (str): The path of the file.
        check (Optional[Callable]=None): Takes the path of the temporary file, and raises an error
            to refuse its content.

    Returns:
        str: `dest`.

    """
    target = os.path.realpath(dest) if os.path.islink(dest) else dest
    if os.path.exists(target) and not os.path.isfile(target):
        with open(target, 'wb') as file:
            for chunk in chunks:
                file.write(chunk)
        return dest
    if os.path.isfile(target) and not os.access(target, os.W_OK):
        raise PermissionError(f"The file '{dest}' is protected from writing.")
    folder, base = os.path.split(target)
    try:
        descriptor, path = _new_file(folder or '.', '.', '-' + base, '.part')
    except OSError:
        if not os.path.isfile(target):
            raise
        descriptor, path = tempfile.mkstemp()
    try:
        with os.fdopen(descriptor, 'wb') as file:
            for chunk in chunks:
                file.write(chunk)
        if check is not None:
            check(path)
        try:
            os.chmod(path, os.stat(target).st_mode & 0o7777)
        except FileNotFoundError:
            pass
        try:
            os.replace(path, target)
        except OSError:
            if not os.path.isfile(target):
                raise
            size = settings.get('files.chunk_size')
            with open(path, 'rb') as source, open(target, 'wb') as file:
                for chunk in iter(lambda: source.read(size), b''):
                    file.write(chunk)
    finally:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    return dest


def checksum(filename: str, algorithm: str = 'md5') -> str:
    """Calculate the checksum hash of a file.

    This function calculates the checksum hash of a file using the specified hash algorithm. The
    supported hash algorithms include 'md5', 'sha1', 'sha256', 'sha512', and others available in
    the hashlib library. You can choose the algorithm by specifying it as the `algorithm` parameter.

    If `filename` is a local file, the function reads the file and calculates the checksum. If
    `filename` is a URL starting with a valid schema (e.g. 'https://', 'http://'), the function
    retrieves the file content and calculates the checksum.

    Args:
        filename (str): The path to the file for which to calculate the checksum.
        algorithm (str='md5'): The hash algorithm to use.

    Returns:
        str: The checksum hash of the file.

    Raises:
        ValueError: If the filename is not a local file or not is URL starting with a
            valid schema (e.g. 'https://', 'http://').

    Examples:

        >>> from zen.utils import checksum
        >>> checksum('examples/file1.csv', 'sha256')
        'c4cb7ab6022b9020f35efedd58109de4e63005dbc6786645d28dbfdc64dff902'

        >>> checksum('examples/file2.csv', 'md5')
        'edc281089341c95484c087c7b0fe8e49'

    """
    if not os.path.isfile(filename) and not filename.startswith(valid_schemas):
        raise ValueError(f"Invalid `filename` parameter. File '{filename}' is invalid.")
    hash_object = hashlib.new(algorithm)
    if os.path.isfile(filename):
        size = settings.get('files.chunk_size')
        with open(filename, 'rb') as file:
            for chunk in iter(lambda: file.read(size), b''):
                hash_object.update(chunk)
    if filename.startswith(valid_schemas):
        for chunk in read_chunks(filename):
            hash_object.update(chunk)
    return hash_object.hexdigest()


placeholder_name = r'([a-zA-Z_][a-zA-Z0-9_]*)'


class Placeholder(dict):
    """A value to be given later, by `render()`. It can stand for a value of any type.

    In a text, write `{name}` instead. A `Placeholder('name')` is `{'$ref': 'zen:name'}`.

    Args:
        name (str): The name of the placeholder.

    Examples:

        >>> from zen import Metadata, Placeholder
        >>> template = Metadata(title='Water vapor {period}', creators=Placeholder('authors'))
        >>> sorted(template.placeholders)
        ['authors', 'period']
        >>> meta = template.render({'period': '2000-2022', 'authors': ['Silva, Ana']})

    """

    json_key = '$ref'
    schema = 'zen:'

    def __init__(self, name: str) -> None:
        super().__init__({Placeholder.json_key: f'{Placeholder.schema}{name}'})


def replace(obj: Any, replacements: dict[str, Any], schema: str | None = 'zen:') -> Any:
    """Replace Placeholders in a given object

    A placeholder is a special identifier used within a text or data structure that serves as a
    temporary representation. They mark values that need to be replaced with specific content or
    data during processing. This function identifies and lists all string and dictionary
    placeholders found within the `obj` value. A placeholder name must start with a letter or an
    underscore (``[a-zA-Z_]``) and can be followed by letters, digits, or underscore character. For
    example, valid placeholder names include 'var1', '_age_' and 'full_name', but not '9fields'.

    There are two types of placeholders that this function can handle:

    - String Placeholders: These placeholders are used within strings and the placeholder name is
      enclosed within curly braces {}. For example, '{age}' within a string is a string placeholder
      with name 'age'.
    - Dictionary Placeholders: These placeholders are inspired by JSON reference. When a '$ref' key
      is encountered within dictionary, and its value is an URI with schema given by `schema`
      parameter, the placeholder name is then resolved as the remaining URI. For example, assuming
      `schema` is set to 'zen:', {'$ref': 'zen:age'} defines a dictionary placeholder
      with name 'age'.

    This function recursively replaces string and dictionary placeholders inside the given `obj`
    object using a dictionary of `replacements`. All placeholders present in `obj` must
    have corresponding values in the `replacements` dictionary. If `obj` is a list or a dictionary,
    `replace()` will recurse through each element, replacing any placeholder occurrences with
    the corresponding value from `replacements`. You can identify all placeholders in `obj` using
    the `find_placeholders()` function.

    String placeholder replacements always expand to strings. To expand to a different data type,
    such as numbers, strings, lists, or dictionaries, use a dictionary placeholder. The dictionary
    placeholder replacements always expand the object containing '$ref' key by the value provided in
    the entry with the same placeholder name in `replacements` dictionary. However, all other
    properties in the same object that holds '$ref' key are discarded during the replacement process
    to ensure consistency and prevent unexpected combinations of properties.

    Args:
        obj (Any): The data object containing strings or dictionary placeholders to be replaced.
        replacements (Dict[str, Any]): A dictionary mapping placeholder names to their replacement
            values.
        schema (Optional[str]): URI schema to match dictionary placeholders. The default is
            'zen:'. None leaves the dictionary placeholders out.

    Returns:
        Any: The data object with replaced string placeholders.

    Examples:
        Given a dictionary with placeholders and a replacement dictionary:

        >>> data = {'name': '{person}', 'age': '{years}'}
        >>> replacements = {'person': 'Alice', 'years': 25}

        Calling `replace(data, replacements)` will replace placeholders in the dictionary:

        >>> result = replace(data, replacements)
        >>> print(result)
        {'name': 'Alice', 'age': '25'}

        The function can handle nested dictionaries and lists:

        >>> data = {'name': 'Hello, {name}!', 'info': {'age': '{age}'},
        ...         'scores': [85, 90, '{score}']}
        >>> replacements = {'name': 'Alice', 'age': 25, 'score': 95}

        Calling `replace(data, replacements)` will recursively replace placeholders:

        >>> result = replace(data, replacements)
        >>> print(result)
        {'name': 'Hello, Alice!', 'info': {'age': '25'}, 'scores': [85, 90, '95']}

        Note that 'score' placeholder was converted to string as it is a string placeholder, despite
        the replacing value is a number. To replace values to types other than strings, please use
        dictionary placeholders.

        Dictionary placeholder examples:

        >>> data = {
        ...     "$ref": "zen:external_ref",
        ...     "name": "John",
        ...     "age": 30
        ... }
        >>> replace(data, {'external_ref': {'id': 1}})
        {'id': 1}

        In this example, the '$ref' key replaces the entire object with the content of
        'zen:external_ref', and the "name" and "age" properties are discarded.

        Dictionary Placeholder Example:

        >>> data = {'name': 'Hello, {name}!',
        ...         'info': {'$ref': 'zen:info', 'scores': [85, 90, {'$ref': 'zen:score'}]}}
        >>> replacements = {'name': 'Alice', 'info': {'age': 25}, 'score': 95}

        Calling `replace(data, replacements)` will recursively replace placeholders. However,
        'scores' key is discarded on "info" placeholder replacement.

        >>> result = replace(data, replacements)
        >>> print(result)
        {'name': 'Hello, Alice!', 'info': {'age': 25}}

    """
    if isinstance(obj, str):
        for placeholder, value in replacements.items():
            obj = obj.replace(f"{{{placeholder}}}", str(value))
    elif isinstance(obj, dict):
        # Treat also dictionary placeholders
        if schema is not None and '$ref' in obj and isinstance(obj['$ref'], str):
            placeholder_dict = schema + placeholder_name
            ref: str = obj['$ref']
            if ref.startswith(schema):
                if not re.fullmatch(placeholder_dict, ref):
                    raise ValueError(f"Invalid placeholder name '{ref}'.")
                ref = ref[len(schema) :]
                if ref in replacements:
                    return replacements[ref]
        else:
            for key, value in obj.items():
                obj[key] = replace(value, replacements)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            obj[i] = replace(item, replacements)
    return obj


def find_placeholders(obj: Any, schema: str | None = 'zen:') -> set[str]:
    """Find Placeholders in Data Object

    A placeholder is a special identifier used within a text or data structure that serves as a
    temporary representation. They mark values that need to be replaced with specific content or
    data during processing. This function identifies and lists all string and dictionary
    placeholders found within the `obj` value. A placeholder name must start with a letter or an
    underscore (``[a-zA-Z_]``) and can be followed by letters, digits, or underscore character. For
    example, valid placeholder names include 'var1', '_age_' and 'full_name', but not '9fields'.

    There are two types of placeholders that this function can handle:

    - String Placeholders: These placeholders are used within strings and the placeholder name is
      enclosed within curly braces {}. For example, '{age}' within a string is a string placeholder
      with name 'age'.
    - Dictionary Placeholders: These placeholders are inspired by JSON reference. When a '$ref' key
      is encountered within dictionary, and its value is an URI with schema given by `schema`
      parameter, the placeholder name is then resolved as the remaining URI. For example, assuming
      `schema` is set to 'zen:', {'$ref': 'zen:age'} defines a dictionary placeholder
      with name 'age'.

    This function recursively search string and dictionary placeholders inside the given `obj`.
    As the result of this function is a Set, it gives just one entry per placeholder even if that
    specific placeholder is used more than once in the `obj`.

    Args:
        obj (Any): Any data containing strings placeholders or dictionary placeholders to be
            identified.
        schema (Optional[str]): URI schema to match dictionary placeholders. The default is
            'zen:'. None leaves the dictionary placeholders out.

    Returns:
        Set[str]: A set containing all placeholder names found in the `obj` value.

    Examples:
        Given a data object with placeholders:

        >>> data = {'message': 'Hello, {name}!', 'info': {'score': '{score}', '$ref': 'zen:var1'}}

        Calling `find_placeholders(data)` will identify the placeholders:

        >>> placeholders = find_placeholders(data)
        >>> print(sorted(placeholders))
        ['name', 'var1']

        Note that in this example, the expansion of the "var1" dictionary placeholder would discard
        the 'score' key, so 'score' is not found.

        The function can handle nested dictionaries and lists:

        >>> data_list = [{'message': 'Greetings, {greet}!'}, 'Great day, {day}!']

        Calling `find_placeholders(data_list)` will identify placeholders in nested structures:

        >>> placeholders = find_placeholders(data_list)
        >>> print(sorted(placeholders))
        ['day', 'greet']

    """
    placeholder_string = r'\{' + placeholder_name + r'\}'
    placeholders = set()
    if isinstance(obj, str):
        placeholders.update(set(re.findall(placeholder_string, obj)))
    elif isinstance(obj, dict):
        # Treat also dictionary placeholders
        if schema is not None and '$ref' in obj and isinstance(obj['$ref'], str):
            placeholder_dict = schema + placeholder_name
            ref: str = obj['$ref']
            if ref.startswith(schema):
                if not re.fullmatch(placeholder_dict, ref):
                    raise ValueError(f"Invalid placeholder name '{ref}'.")
                ref = ref[len(schema) :]
                placeholders.update([ref])
        else:
            for _, value in obj.items():
                placeholders.update(find_placeholders(value))
    elif isinstance(obj, list):
        for item in obj:
            placeholders.update(find_placeholders(item))
    return placeholders


def date_seq(
    start_date: str,
    end_date: str,
    delta: relativedelta,
    date_format: str = '%Y%m%d',
    feb29: bool = True,
) -> list[str]:
    """Date sequence.

    Generates a sequence of dates between the start and end dates with a specified time delta.
    This function takes a start date and an end date, and a time interval (delta) to generate a
    sequence of dates. It returns a list of formatted dates, with an option to exclude February
    29th if desired.

    Args:
        start_date (str): The start date of the sequence in the format specified by date_format.
        end_date (str): The end date of the sequence in the format specified by date_format.
        delta (relativedelta): The time difference between each date in the sequence.
        date_format (str='%Y%m%d'): The format of the dates in the sequence.
        feb29 (bool=True): Whether to include or exclude February 29th in the sequence.

    Returns:
        list: A list of dates in the format specified by date_format.

    Example:
        >>> from dateutil.relativedelta import relativedelta
        >>> start_date = "20230101"
        >>> end_date = "20231231"
        >>> delta = relativedelta(months=1)  # Generates dates 30 days apart
        >>> date_sequence = date_seq(start_date, end_date, delta)
        >>> print(date_sequence)
        ['20230101', '20230201', '20230301', '20230401', '20230501', ...]

    """
    if isinstance(start_date, str):
        start_date: datetime = datetime.strptime(start_date, date_format)
    if isinstance(end_date, str):
        end_date = datetime.strptime(end_date, date_format)
    if not isinstance(start_date, datetime):
        raise TypeError(
            'Invalid `start_date` parameter. Expecting `str` but got a '
            + f'`{type(start_date)}` instead.'
        )
    if not isinstance(end_date, datetime):
        raise TypeError(
            'Invalid `end_date` parameter. Expecting `str` but got a '
            + f'`{type(end_date)}` instead.'
        )
    date_sequence = []
    current_date = start_date
    steps = 1
    while current_date <= end_date:
        moved = not feb29 and current_date.month == 2 and current_date.day == 29
        if moved:
            current_date = current_date.replace(day=28)
        text = current_date.strftime(date_format)
        if not (moved and date_sequence and date_sequence[-1] == text):
            date_sequence.append(text)
        current_date = start_date + delta * steps
        steps += 1
    return date_sequence


def is_iso8601_date(value: str) -> bool:
    """
    Check if a given string represents a date in ISO 8601 format (YYYY-MM-DD).

    Args:
        value (str): The string to be checked for ISO 8601 date format.

    Returns:
        bool: True if the input string is in ISO 8601 date format, False otherwise.
    """
    try:
        datetime.strptime(value, '%Y-%m-%d')
        return True
    except ValueError:
        return False


def is_iso8601_datetime(value: str) -> bool:
    """
    Check if a given string represents a date time in ISO 8601 format
    (YYYY-MM-DD HH:MM:SS.mmmmmm-HH:MM).

    Args:
        value (str): The string to be checked for ISO 8601 date time format.

    Returns:
        bool: True if the input string is in ISO 8601 date time format, False otherwise.
    """
    value = value.replace('T', ' ')
    try:
        if len(value) == 19:
            datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
        elif len(value) == 19 + 6:
            datetime.strptime(value, '%Y-%m-%d %H:%M:%S%z')
        elif len(value) == 19 + 7:
            datetime.strptime(value, '%Y-%m-%d %H:%M:%S.%f')
        else:
            datetime.strptime(value, '%Y-%m-%d %H:%M:%S.%f%z')
        return True
    except ValueError:
        return False


MIGRATE = 'https://github.com/rolfsimoes/zen/blob/main/docs/migrate.md'
_warned: set[str] = set()


def deprecated(old: str, new: str) -> None:
    """Warns, once in a session, that a part of the old API has a new way.

    The warning points to the line of the caller that is out of zen, so it is shown.

    Args:
        old (str): The part of the old API, such as 'zen.depositions'.
        new (str): The new way, such as 'zen.create_draft()'.

    """
    if old in _warned:
        return
    _warned.add(old)
    level, frame = 1, sys._getframe(0)
    while frame is not None and frame.f_globals.get('__name__', '').split('.')[0] == 'zen':
        frame, level = frame.f_back, level + 1
    warnings.warn(
        f'{old} is of the old API: use {new}. See {MIGRATE}',
        DeprecationWarning,
        stacklevel=level,
    )


def size_text(size: float) -> str:
    """A size in bytes, as text in decimal units, such as '2.2 GB'."""
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if size < 1000 or unit == 'GB':
            return f'{size} {unit}' if unit == 'bytes' else f'{size:.1f} {unit}'
        size /= 1000
    return f'{size:.1f} TB'


# The messages of zen: what it does, and the tries that failed. They go to stderr by default, as the
# progress bars. To handle them yourself: `logger.handlers.clear(); logger.propagate = True`.
logger = logging.getLogger('zen')
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter('%(message)s'))
    logger.addHandler(_handler)
    logger.setLevel(settings.default('log.level'))
    logger.propagate = False
