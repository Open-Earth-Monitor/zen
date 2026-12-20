"""Runs the examples of the project: the guides, the scripts, the notebooks and the docstrings.

This text is the contract for who writes an example. `tests/test_examples.py` runs all of them on a
fake service, with no network.

**What runs.** The ```python blocks of `README.md` and `docs/*.md`; `examples/*.py`; the code cells
of `examples/*.ipynb`; in the docstrings of `zen/*.py`, the lines after `>>>` and the indented
blocks after `::`. There is no way to skip an example: `# doctest: +SKIP` does nothing.

**A document** is a guide, a script, a notebook or one docstring. Its examples run in order, with
the same names, in a new folder that is the current one. When a guide has the lines "Before:" and
"After:", the blocks after each one are two documents. When an example fails, the next ones still
run: correct the first failure first.

**The current folder** of a notebook is `examples/` of the new folder, as in Jupyter: it names a
file as 'file1.csv', and a map as '../maps/lc_2000.tif'. All the others start at the new folder, and
name the same file as 'examples/file1.csv'.

**The files of the folder**, all small:

- `land_cover.tif`, `data.csv`, `maps/lc_2000.tif` to `maps/lc_2020.tif`;
- `examples/file1.csv`, `file2.csv`, `file3.csv` and `metadata.json`, copies of the real ones;
- `wv/description.html`, `wv/preview_long-term.png`, `wv/preview_monthly.png`,
  `wv/preview_yearly.png`, and the maps of the sets `monthly`, `long_term` and `yearly` of
  `docs/design-0.7.md`.

No other file exists: an example that reads a `dataset.json` writes it first.

**The names.** Guides, scripts and notebooks get none, but for two guides. A docstring starts with
the names of its module, as in doctest. The names below win over them.

- docstrings: `zen`, a client of the sandbox with the token; `draft`, a new draft there, with the
  fields that a publish needs and no file; `meta`, an empty `Metadata()`; `token`, the token.
- `docs/migrate.md`: `zen`.
- `docs/design-0.7.md`: `token`; `starts` and `ends`, the first and the last days of some months,
  as '20000101' and '20000131': January of 2000 to 2021, and December of 2022; `long_term` and
  `yearly`, two `FileSet` with the properties `start` and `end`.

**The services** are https://zenodo.org, https://sandbox.zenodo.org and https://rdm.example.org. A
request to another host is an error. Each one has the published records 4996812, 19341175, 123456,
1234, 8226282 and 8226283, with one file each: see `RECORDS`. The content of a file is also at
<service>/api/records/<id>/files/<name>/content. The vocabularies are the ones of `reference/`, and
a few licenses. There is no draft and no deposition before the example makes one. Records and
depositions are apart: a deposition is not found as a draft. A deposition is published only with a
file, a title, an `upload_type`, a description and creators, and then it is not deleted.

**The token** is in the variables `ZENODO_TOKEN` and `RDM_TOKEN`. The texts 'your_access_token',
'your_api_token' and 'your_token' are also taken as a good token. Any other, such as 'wrong_token',
is refused. https://zenodo.org takes no token: the examples write only in the sandbox.

**An example fails** when:

- it raises an error. An error on purpose is caught, or shown after `>>>` as doctest does, with
  "Traceback (most recent call last):" and the full name of the error;
- it gives a `UserWarning`, such as the one of `update()` about a missing field;
- it uses the old API. This is allowed in `docs/old-api.md`, after "Before:", in
  `examples/example.py` and in the docstrings of `zen/api.py`, `zen/dataset.py`, `zen/metadata.py`;
- its output is not the one written: the lines after `>>>`, or a ```text block right after a block
  of a guide. `...` stands for any text, and spaces and line breaks count alike. An output that is
  not written is not compared, nor is the one of an example that sends a request. A value of the
  service that an example before asked for is compared. A set has no order, so show `sorted(...)`;
- it is in a notebook with saved outputs or execution counts.

**Another run.** `run()` takes other services, another token and texts to replace. Only a run on a
real service replaces texts: the ids that it does not have, and https://rdm.example.org.
"""

import ast
import contextlib
import doctest
import functools
import importlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import traceback
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

import zen
from tests.fake_service import TOKEN, FakeService
from zen import FileSet, Metadata, Zenodo

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDERS = ('your_access_token', 'your_api_token', 'your_token')
SERVICES = {  # The tokens that each one takes
    Zenodo.url: (),
    Zenodo.sandbox_url: (TOKEN, *PLACEHOLDERS),
    'https://rdm.example.org': (TOKEN, *PLACEHOLDERS),
}
RECORDS = {  # The title, the DOI and the file of each one
    '4996812': (
        'Data from: Understanding patterns of land-cover change in the Brazilian Cerrado from '
        + '2000 to 2015',
        '10.5061/dryad.53h16',
        'Espírito-Santo et al (2016) - DRYAD.xlsx',
    ),
    '19341175': (
        'Annual Land Use and Land Cover maps for the Brazilian Amazon (2000 - 2024)',
        '10.5281/zenodo.19341175',
        'rp-amazon-lulc-v3.zip',
    ),
    **{
        id: ('Land cover of my region', f'10.5281/zenodo.{id}', 'land_cover.tif')
        for id in ('123456', '1234', '8226282', '8226283')
    },
}
LICENSES = {
    'cc-by-4.0': 'Creative Commons Attribution 4.0 International',
    'cc-by-nc-4.0': 'Creative Commons Attribution Non Commercial 4.0 International',
    'cc-by-nc-sa-4.0': 'Creative Commons Attribution Non Commercial Share Alike 4.0 International',
    'cc0-1.0': 'Creative Commons Zero v1.0 Universal',
    'mit': 'MIT License',
}
FIELDS = {
    'resource_type': 'dataset',
    'title': 'Land cover of my region',
    'publication_date': '2026-12-17',
    'creators': ['Silva, Ana'],
    'publisher': 'Zenodo',
}
OLD_API = (
    'docs/old-api.md',
    'examples/example.py',
    'zen/api.py',
    'zen/dataset.py',
    'zen/metadata.py',
)


@dataclass
class Example:
    source: str
    line: int  # Of its first line, in the file or in the cell
    want: str = ''  # The output that it shows
    error: str | None = None  # The error that it shows
    shown: bool = False  # Is it after `>>>`, where the value is shown?
    cell: int | None = None


@dataclass
class Document:
    path: str
    examples: list[Example]
    part: str = ''
    faults: list[str] = field(default_factory=list)  # Found when it was read

    @property
    def name(self) -> str:
        return f'{self.path} ({self.part})' if self.part else self.path

    @property
    def is_old(self) -> bool:
        return self.path in OLD_API or self.part == 'Before'


# Read the documents. Each function takes the path, from the root of the project, and the text


def read_guide(path: str, text: str) -> list[Document]:
    parts: dict[str, list[Example]] = {}
    block = r'^```python\n(.*?)^```$(?:\s*^```text\n(.*?)^```$)?'
    for found in re.finditer(block, text, re.M | re.S):
        before = re.findall(r'^(Before|After):$', text[: found.start()], re.M)
        part = before[-1] if before else ''
        line = text.count('\n', 0, found.start(1)) + 1
        parts.setdefault(part, []).append(Example(found[1], line, found[2] or ''))
    return [Document(path, examples, part) for part, examples in parts.items()]


def read_script(path: str, text: str) -> list[Document]:
    return [Document(path, [Example(text, 1)])]


def read_notebook(path: str, text: str) -> list[Document]:
    """The cells are counted from 1, the ones of text too."""
    document = Document(path, [])
    for number, cell in enumerate(json.loads(text)['cells'], start=1):
        if cell['cell_type'] != 'code':
            continue
        document.examples.append(Example(''.join(cell['source']), 1, cell=number))
        if cell.get('outputs'):
            document.faults.append(f'{path}, cell {number}: it has a saved output')
        if cell.get('execution_count') is not None:
            document.faults.append(f'{path}, cell {number}: it has an execution count')
    return [document]


def read_docstrings(path: str, text: str) -> list[Document]:
    documents = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            continue
        if ast.get_docstring(node) is None:
            continue
        start, doc = node.body[0].value.lineno, node.body[0].value.value
        document = Document(path, _blocks(doc, start), getattr(node, 'name', 'module'))
        try:
            for shown in doctest.DocTestParser().get_examples(doc):
                line = start + shown.lineno
                document.examples.append(
                    Example(shown.source, line, shown.want, shown.exc_msg, shown=True)
                )
        except ValueError as error:
            document.faults.append(f'{path}:{start}: {error}')
        document.examples.sort(key=lambda example: example.line)
        if document.examples or document.faults:
            documents.append(document)
    return documents


def _blocks(doc: str, start: int) -> list[Example]:
    """The indented blocks after `::`."""

    def indent(line):
        return len(line) - len(line.lstrip())

    examples, lines = [], doc.split('\n')
    for number, line in enumerate(lines):
        if not line.rstrip().endswith('::'):
            continue
        block = []
        for after in lines[number + 1 :]:
            if after.strip() and indent(after) <= indent(line):
                break
            block.append(after)
        source = textwrap.dedent('\n'.join(block))
        if source.strip() and not source.lstrip().startswith('>>>'):
            examples.append(Example(source, start + number + 1))
    return examples


KINDS = {
    'guides': (read_guide, ('README.md', 'docs/*.md')),
    'scripts': (read_script, ('examples/*.py',)),
    'notebooks': (read_notebook, ('examples/*.ipynb',)),
    'docstrings': (read_docstrings, ('zen/*.py',)),
}


def documents(kind: str) -> list[Document]:
    """The documents of the project of a kind, one of `KINDS`."""
    read, patterns = KINDS[kind]
    paths = [path for pattern in patterns for path in sorted(ROOT.glob(pattern))]
    return [
        document
        for path in paths
        for document in read(path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8'))
    ]


# What an example finds: the files, the names and the services

MAPS = '{var}_{procedure}_{stat}_1km_s_{start}_{end}_go_epsg.4326_v20230619.tif'
YEARS = range(2000, 2023)
STARTS = [f'{year}0101' for year in YEARS[:-1]] + ['20221201']
ENDS = [f'{year}0131' for year in YEARS[:-1]] + ['20221231']


def _maps(procedure: str, starts: list[str], ends: list[str]) -> FileSet:
    files = FileSet.from_template(MAPS, root='wv/').expand(var='wv', procedure=procedure)
    return files.expand(stat=['m', 'sd']).expand(start=starts, end=ends)


def _monthly() -> FileSet:
    return _maps('mcd19a2v061.seasconv', STARTS, ENDS)


def _long_term() -> FileSet:
    return _maps('mcd19a2v061.long-term', ['20000101'], ['20221231'])


def _yearly() -> FileSet:
    return _maps(
        'mcd19a2v061.yearly',
        [f'{year}0101' for year in YEARS],
        [f'{year}1231' for year in YEARS],
    )


def _draft(token: str) -> zen.Draft:
    draft = Zenodo(Zenodo.sandbox_url, token).create_draft(quietly=True)
    draft.metadata = Metadata(**FIELDS)
    return draft.update(quietly=True)


NAMES = {
    'zen': lambda token: Zenodo(Zenodo.sandbox_url, token),
    'draft': _draft,
    'meta': lambda token: Metadata(),
    'token': lambda token: token,
    'starts': lambda token: list(STARTS),
    'ends': lambda token: list(ENDS),
    'long_term': lambda token: _long_term(),
    'yearly': lambda token: _yearly(),
}
GIVEN = {
    'docs/migrate.md': ('zen',),
    'docs/design-0.7.md': ('token', 'starts', 'ends', 'long_term', 'yearly'),
}


def _names(document: Document, token: str) -> dict:
    """The names that a document starts with. One that it does not use is not made."""
    names, given = {'__name__': '__main__'}, GIVEN.get(document.path, ())
    if document.path.startswith('zen/'):
        module = importlib.import_module(document.path.removesuffix('.py').replace('/', '.'))
        names, given = dict(vars(module)), ('zen', 'draft', 'meta', 'token')
    source = '\n'.join(example.source for example in document.examples)
    used = [name for name in given if re.search(rf'\b{name}\b', source)]
    return {**names, **{name: NAMES[name](token) for name in used}}


@contextlib.contextmanager
def _folder(start: str = ''):
    """A new folder with the files. The current one is `start`, in it."""
    before = os.getcwd()
    with tempfile.TemporaryDirectory() as folder:
        for name in ('examples', 'maps', 'wv'):
            os.mkdir(os.path.join(folder, name))
        for path in (*ROOT.glob('examples/file*.csv'), ROOT / 'examples/metadata.json'):
            shutil.copy(path, os.path.join(folder, 'examples'))
        names = ['land_cover.tif', 'data.csv', 'wv/description.html']
        names += [f'maps/lc_{year}.tif' for year in range(2000, 2021)]
        names += [f'wv/preview_{name}.png' for name in ('long-term', 'monthly', 'yearly')]
        names += [file.source for files in (_monthly(), _long_term(), _yearly()) for file in files]
        for name in names:
            Path(folder, name).write_text(f'The content of {name}\n', encoding='utf-8')
        os.chdir(os.path.join(folder, start))
        try:
            yield
        finally:
            os.chdir(before)


class OtherHost(Exception):
    """A request to a host that is not one of the services."""


@functools.cache
def _vocabularies() -> dict[str, list]:
    paths = ROOT.glob('reference/vocabularies/*.json')
    found = {path.stem: json.loads(path.read_text(encoding='utf-8')) for path in paths}
    return {**found, 'licenses': [{'id': k, 'title': {'en': v}} for k, v in LICENSES.items()]}


@contextlib.contextmanager
def fake_services():
    """Sends the requests to the services of the examples to a fake one each, on this machine. The
    examples and zen see only the public addresses. Nothing waits between the tries."""
    services = {
        address: FakeService(address, tokens=tokens) for address, tokens in SERVICES.items()
    }
    original = requests.Session.send

    def send(session, request, **kwargs):
        public = request.url
        address = '{0.scheme}://{0.netloc}'.format(urlsplit(public))
        if address not in services:
            raise OtherHost(f'{public} is not one of the services: {", ".join(services)}')
        request.url = services[address].url + public.removeprefix(address)
        try:
            # With no proxy: the request stays on this machine
            response = original(session, request, **{**kwargs, 'proxies': {}})
        finally:
            request.url = public
        response.url = public
        return response

    try:
        for service in services.values():
            service.vocabularies = _vocabularies()
            for id, (title, doi, file) in RECORDS.items():
                metadata = dict(Metadata(**{**FIELDS, 'title': title}))
                service.add_record(id, metadata, {file: f'The content of {file}'.encode()}, doi)
        with (
            patch.object(requests.Session, 'send', send),
            patch('zen.record.sleep'),
            patch('zen.invenioRDM.sleep'),
            patch('zen.http.sleep'),
        ):
            yield services
    finally:
        for service in services.values():
            service.close()


# Run a document


def run(
    document: Document, services=fake_services, token: str = TOKEN, replace: dict | None = None
) -> list[str]:
    """Runs the examples of a document, and returns its failures: where, and what.

    Args:
        document: One of `documents()`.
        services: Makes the context in which the requests are sent. For the real services, it is
            `contextlib.nullcontext`, or one that guards the requests.
        token: The token that the examples get, in the environment and in the names.
        replace: Texts of the examples, and what to put in their place.

    """
    failures = list(document.faults)
    # NETRC: `requests` takes no password from the files of the user
    environment = {'ZENODO_TOKEN': token, 'RDM_TOKEN': token, 'NETRC': os.devnull}
    with (
        _folder('examples' if document.path.endswith('.ipynb') else ''),
        services(),
        patch.dict(os.environ, environment),
        patch.object(zen.utils, '_warned', set()),
        patch.object(zen.utils.logger, 'disabled', True),
        contextlib.redirect_stderr(io.StringIO()),  # The progress bars
    ):
        names = _names(document, token)
        for example in document.examples:
            failures += _run_example(document, example, names, replace or {})
    return failures


def _run_example(document: Document, example: Example, names: dict, replace: dict) -> list[str]:
    filename, source = f'<{document.path}>', example.source
    for old, new in replace.items():
        source = source.replace(old, new)
    output, sent, raised = io.StringIO(), [], None
    original = requests.Session.send

    def send(session, request, **kwargs):
        sent.append(request.method)
        return original(session, request, **kwargs)

    with (
        warnings.catch_warnings(record=True) as caught,
        patch.object(requests.Session, 'send', send),
        patch.object(sys, 'displayhook', sys.__displayhook__),
        contextlib.redirect_stdout(output),
    ):
        warnings.simplefilter('always')
        try:
            mode = 'single' if example.shown else 'exec'
            tree = ast.increment_lineno(ast.parse(source, filename, mode), example.line - 1)
            exec(compile(tree, filename, mode, dont_inherit=True), names)
        except (Exception, SystemExit) as error:
            raised = error

    def failure(text: str, line: int = example.line) -> str:
        where = f', cell {example.cell}, line ' if example.cell else ':'
        return f'{document.path}{where}{line}: {" ".join(text.split())}'

    failures = []
    for warning in caught:
        old = 'is of the old API' in str(warning.message) and not document.is_old
        if old or issubclass(warning.category, UserWarning):
            line = warning.lineno if warning.filename == filename else example.line
            failures.append(failure(f'{warning.category.__name__}: {warning.message}', line))
    if raised is not None and example.error is None:
        line = _line_of(raised, filename, example.line)
        # The text of a SyntaxError has a line of its own, counted from the example
        text = raised.msg if isinstance(raised, SyntaxError) else raised
        return [*failures, failure(f'{type(raised).__name__}: {text}', line)]
    if example.error is not None:
        got = 'no error'
        if raised is not None:
            got = traceback.format_exception_only(raised)[-1]
        want = example.error
        if sent:  # The text comes from the service: only the name is compared
            want, got = want.split(':')[0], got.split(':')[0]
        if not _same(want, got):
            failures.append(failure(f'it shows the error {want!r}, and gives {got!r}'))
    elif example.want and not sent:
        if _is_set(example.want):
            failures.append(failure('it shows a set, which has no order: show sorted(...)'))
        elif not _same(example.want, output.getvalue()):
            failures.append(failure(f'it shows {example.want!r}, and gives {output.getvalue()!r}'))
    return failures


def _line_of(error: BaseException, filename: str, first: int) -> int:
    """The last line of the example in the traceback of an error."""
    if isinstance(error, SyntaxError) and error.filename == filename:
        return first + (error.lineno or 1) - 1
    frames = traceback.walk_tb(error.__traceback__)
    lines = [line for frame, line in frames if frame.f_code.co_filename == filename]
    return lines[-1] if lines else first


def _same(want: str, got: str) -> bool:
    flags = doctest.ELLIPSIS | doctest.NORMALIZE_WHITESPACE
    return doctest.OutputChecker().check_output(want, got, flags)


def _is_set(text: str) -> bool:
    try:
        value = ast.literal_eval(text.strip())
    except (ValueError, SyntaxError):
        return False
    return isinstance(value, set) and len(value) > 1
