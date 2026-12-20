"""`tests/live.py` runs the examples on the sandbox of Zenodo. Here it runs on the fake services.

    main(ask=getpass.getpass, confirm=input, out=None, read=documents, pause=0.7) -> int

- `ask(text)` gives the token, `confirm(text)` the answer to the question about the records.
- `out` is the text stream of the output, `sys.stdout` by default.
- `read(kind)` gives the documents of each kind of `tests.examples.KINDS`.
- `pause` is the least time, in seconds, between two requests to the same host.

It returns 0 when all the examples ran, 1 when some failed or the run was stopped (Ctrl-C, SIGTERM
or SIGHUP), and 2 when nothing was run: no yes, no token, or an input that cannot be hidden. When
the output cannot be written, it deletes the drafts and returns a code that is not 0.

The parts of the output that these tests read:

- before the question: 'at most <number>' records stay published, the one of the script included;
- a line for each document: 'ok <name>', or 'FAIL <name>' and how many failures it has;
- the report, the last part: its first line has the date, as 2026-12-31. A line has the number of
  documents that ran and then the number that failed, with no other number between them. Each
  failure is in a line of its own, only there. A draft or an edit that may still be open has its
  link. A record whose publish had no answer has its link and 'may be published'.

The run is slow, so it shows that it works:

- after the token and before the first request: a line that starts with 'Running.';
- on a terminal, one line that changes in its place: '<name>: 123 requests, 2 min 10 s', or
  '<name>: limit reached, wait 42 s'. The first name is 'the record of the
  script'. On another output, only a long wait is said, in a line as the others.

These tests put their own clock in `tests.live`, in its names `monotonic`, `time` and `sleep`.
"""

import contextlib
import errno
import getpass
import inspect
import io
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, unquote, urlsplit

import requests

import zen as package
from tests.examples import KINDS, PLACEHOLDERS, ROOT, Document, Example, documents, fake_services
from tests.live import main
from zen import Zenodo

# The two signs show a token that is hidden only in one of its forms: plain or quoted
TOKEN = 'live/token+value'
SHELL = 'shell-token-value'
SANDBOX, ZENODO = Zenodo.sandbox_url, Zenodo.url

CLIENT = """
import os
import requests
from zen import DatasetCollection, FileSet, InvenioRDM, Metadata, Zenodo

token = os.environ['ZENODO_TOKEN']
zen = Zenodo(Zenodo.sandbox_url, token)
"""
FIELDS = """
fields = dict(
    resource_type='dataset',
    title='A map',
    publication_date='2026-12-17',
    creators=['Silva, Ana'],
    publisher='Zenodo',
)
"""
DRAFT = f"""{CLIENT}{FIELDS}
draft = zen.create_draft()
draft.metadata = Metadata(**fields)
draft.update()
draft.upload_file('data.csv')
"""
PUBLISH = f'{DRAFT}draft.publish()\n'
DEPOSITION = f"""{CLIENT}
id = zen.api.create_deposition(
    dict(
        upload_type='dataset',
        title='A map',
        description='A text',
        publication_date='2026-12-17',
        creators=[dict(name='Silva, Ana')],
        access_right='open',
        license='cc-by-4.0',
    )
)['id']
zen.api.create_deposition_file(id, 'data.csv', progress=False)
"""
OLD_PUBLISH = f'{DEPOSITION}zen.api.publish_deposition(id)\n'


def guide(*blocks, path='a.md'):
    return Document(path, [Example(block, 1) for block in blocks])


def has_token(text):
    """Is the token in the text, in any form that an address can have?"""
    return TOKEN in str(text) or TOKEN in unquote(str(text))


def carries_token(request):
    body = request['body']
    if isinstance(body, bytes):
        body = body.decode(errors='replace')
    return any(has_token(part) for part in (request['url'], request['headers'], body))


def respond(request, status):
    """The response of a host that is not one of the fake services."""
    response = requests.Response()
    response.status_code, response._content = status, b'a text'
    response.url, response.request = request.url, request
    return response


class Broken(io.StringIO):
    """A stream that fails from a call on, or only at that one."""

    def __init__(self, at=None, error=None, method='write', once=False):
        super().__init__()
        self.at, self.error, self.method, self.once, self.calls = at, error, method, once, 0

    def call(self, method):
        if method == self.method:
            self.calls += 1
            if self.at and (self.calls == self.at or self.calls > self.at and not self.once):
                raise self.error

    def write(self, text):
        self.call('write')
        return super().write(text)

    def flush(self):
        self.call('flush')


class Strict(io.TextIOWrapper):
    """A stream that takes only the characters of its encoding, as a terminal can be."""

    def __init__(self, encoding):
        super().__init__(io.BytesIO(), encoding=encoding)

    def getvalue(self):
        self.flush()
        return self.buffer.getvalue().decode(self.encoding)


class Clock:
    """The time of the script. Only a `sleep()` and a test move it, so nothing waits."""

    def __init__(self):
        self.now, self.slept, self.at_sleep = 1000.0, [], lambda: None

    def monotonic(self):
        return self.now

    def time(self):
        return 1_800_000_000 + self.now

    def sleep(self, seconds):
        self.at_sleep()
        self.slept.append(seconds)
        self.now += seconds


ESCAPE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
STATUS = re.compile(r'([^\r\n]+): (\d+) requests?, (?:(\d+) min )?(\d+) s')


class Terminal(io.StringIO):
    """A terminal. `raw` is what it got, and `getvalue()` is what its screen shows at the end."""

    def __init__(self, clock=None):
        super().__init__()
        self.clock, self.writes = clock or Clock(), []

    def isatty(self):
        return True

    def write(self, text):
        self.writes.append((self.clock.now, text))
        return super().write(text)

    @property
    def raw(self):
        return super().getvalue()

    def getvalue(self):
        lines, column = [[]], 0
        for part in re.findall(rf'{ESCAPE.pattern}|.', self.raw, re.S):
            if part == '\n':
                lines.append([])
                column = 0
            elif part == '\r':
                column = 0
            elif part in ('\x1b[K', '\x1b[0K'):  # Erases the rest of the line
                del lines[-1][column:]
            elif part == '\x1b[2K':  # Erases the line
                lines[-1] = [' '] * column
            elif part.startswith('\x1b'):
                raise ValueError(f'a code that this terminal does not know: {part!r}')
            else:
                lines[-1][column : column + 1] = [part]
                column += 1
        return '\n'.join(''.join(line).rstrip() for line in lines)

    def statuses(self, name):
        """The time of each write of the line of a document, and its requests and seconds."""
        found = [(now, STATUS.search(ESCAPE.sub('', text))) for now, text in self.writes]
        return [
            (now, int(match[2]), 60 * int(match[3] or 0) + int(match[4]))
            for now, match in found
            if match and match[1] == name
        ]


def changing(raw):
    """The texts that were written over: each one is after a '\\r', and has no new line."""
    pieces = [piece for line in raw.split('\n') for piece in line.split('\r')[1:-1]]
    return [ESCAPE.sub('', piece) for piece in pieces]


def run_command(**given):
    """Runs the script as the owner does, with no terminal. It stops before the first request."""
    nowhere = 'http://127.0.0.1:9'  # No request can leave the machine
    proxies = dict.fromkeys(('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'), nowhere)
    return subprocess.run(
        [sys.executable, '-m', 'tests.live'],
        cwd=ROOT,
        env={**os.environ, **proxies, 'ZENODO_TOKEN': SHELL, 'no_proxy': '', 'NO_PROXY': ''},
        stdin=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        timeout=60,
        **given,
    )


class LiveCase(unittest.TestCase):
    """`live()` runs `main()`. `wire` has the requests that left it, the redirects too.

    `hook` can answer a request in the place of the service, or raise an error. `after` can raise an
    error when the service did the work: its answer is lost."""

    def setUp(self):
        services = fake_services()
        self.services = services.__enter__()
        self.addCleanup(services.__exit__, None, None, None)
        # The ids of the examples are not in the sandbox, which takes only the real token
        self.sandbox = self.services[SANDBOX]
        self.sandbox.records.clear()
        self.sandbox.files.clear()
        self.sandbox.tokens = (TOKEN,)
        # What the owner had before the run
        mine = Zenodo(SANDBOX, TOKEN)
        self.draft_before = mine.create_draft(quietly=True).id
        self.deposition_before = mine.api.create_deposition()['id']

        self.wire, self.answer = [], 'yes'
        self.hook = self.after = lambda request: None
        fake = requests.Session.send

        def send(session, request, **kwargs):
            self.wire.append(
                {
                    'time': time.monotonic(),
                    'method': request.method,
                    'url': request.url,
                    'headers': dict(request.headers),
                    'body': request.body,
                }
            )
            response = self.hook(request)
            if response is None and '{0.scheme}://{0.netloc}'.format(urlsplit(request.url)) not in (
                self.services
            ):
                response = respond(request, 200)
            response = fake(session, request, **kwargs) if response is None else response
            self.after(request)
            return response

        patched = patch.object(requests.Session, 'send', send)
        patched.start()
        self.addCleanup(patched.stop)

    def ask(self, text=''):
        self.asked.append(('ask', text, len(self.wire)))
        return TOKEN

    def confirm(self, text=''):
        self.asked.append(('confirm', self.out.getvalue() + text, len(self.wire)))
        return self.answer

    def live(self, *documents, **given):
        self.asked, self.out, printed = [], given.pop('out', None) or io.StringIO(), io.StringIO()
        self.documents = documents
        arguments = {
            'ask': self.ask,
            'confirm': self.confirm,
            'out': self.out,
            'read': lambda kind: list(documents) if kind == 'guides' else [],
            'pause': 0,
            **given,
        }
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            try:
                code = main(**arguments)
            except KeyboardInterrupt:
                self.fail('Ctrl-C went out of main(), and shows a traceback')
            except (OSError, UnicodeError) as error:
                self.fail(f'{error!r} went out of main(), and shows a traceback')
        self.output = self.out.getvalue() + printed.getvalue()
        # These hold for every run
        self.assertFalse(has_token(self.output), self.output)
        self.assertFalse(has_token(getattr(self.out, 'raw', '')))
        self.assertNotIn('Traceback', self.output)
        for request in self.wire:
            if not request['url'].startswith(f'{SANDBOX}/'):
                self.assertFalse(carries_token(request), request)
        return code

    @property
    def report(self):
        """The last part of the output, from the line with the date."""
        days = [self.output.rfind(day) for day in (self.day, date.today().isoformat())]
        self.assertGreaterEqual(max(days), 0, f'no report with a date in: {self.output}')
        return self.output[self.output.rfind('\n', 0, max(days)) + 1 :]

    day = date.today().isoformat()  # The run can go past midnight

    @property
    def results(self):
        """The result of each document, from its line."""
        lines = self.output.removesuffix(self.report)
        found = {}
        for document in self.documents:
            name = re.escape(document.name)
            result = re.findall(rf'^(ok|FAIL)\s+{name}(?=\W|$)', lines, re.M)
            self.assertEqual(len(result), 1, f'{document.name} has not one line in: {self.output}')
            found[document.name] = result[0]
        return found

    def assert_all_ok(self, code):
        self.assertEqual(code, 0, self.output)
        self.assertEqual(set(self.results.values()) - {'ok'}, set())

    def assert_has_link(self, id):
        self.assertRegex(self.report, rf'{re.escape(SANDBOX)}/\S*\b{id}\b')

    def sent(self, method, start=''):
        return [r['url'] for r in self.wire if r['method'] == method and r['url'].startswith(start)]

    def published(self):
        records, depositions = self.sandbox.records, self.sandbox.depositions
        return [id for id, record in records.items() if record['is_published']] + [
            id for id, deposition in depositions.items() if deposition['submitted']
        ]

    def mine(self):
        """What the owner had before the run, as it is now."""
        records, depositions = self.sandbox.records, self.sandbox.depositions
        return deepcopy(
            (
                records.get(self.draft_before),
                self.sandbox.files.get(self.draft_before),
                depositions.get(self.deposition_before),
            )
        )

    def left(self):
        """The drafts of the run that stay, and the edits that stay open."""
        records, depositions = self.sandbox.records, self.sandbox.depositions
        drafts = [id for id, record in records.items() if record['is_draft']] + [
            id for id, deposition in depositions.items() if deposition['state'] != 'done'
        ]
        return [id for id in drafts if id not in (self.draft_before, self.deposition_before)]


class TestQuestions(LiveCase):
    def test_the_defaults(self):
        given = inspect.signature(main).parameters
        defaults = {name: given[name].default for name in list(given)[:5]}
        self.assertEqual(
            defaults,
            {
                'ask': getpass.getpass,
                'confirm': input,
                'out': None,
                'read': documents,
                'pause': 0.7,
            },
        )

    def test_the_output_goes_to_stdout_by_default(self):
        out, self.answer = io.StringIO(), 'no'
        self.asked, self.out = [], io.StringIO()
        with contextlib.redirect_stdout(out):
            main(ask=self.ask, confirm=self.confirm, read=lambda kind: [guide(PUBLISH)])
        self.assertIn('at most', out.getvalue() + self.asked[0][1])
        self.assertNotEqual(out.getvalue(), '')

    def test_every_kind_is_read(self):
        kinds = []
        self.live(read=lambda kind: kinds.append(kind) or [guide('x = 1', path=f'{kind}.md')])
        self.assertEqual(set(kinds), set(KINDS))
        for kind in KINDS:
            self.assertRegex(self.output, rf'(?m)^ok\s+{kind}\.md')

    def test_only_a_yes_goes_on(self):
        for answer in ('', 'n', 'no', 'No', 'yesterday', 'not yes', 'ok'):
            with self.subTest(answer):
                self.answer = answer
                self.assertEqual(self.live(guide(PUBLISH)), 2)
                self.assertEqual([kind for kind, *_ in self.asked], ['confirm'])
                self.assertEqual(self.wire, [])
        for answer in ('y', 'Y', 'yes', 'YES', 'Yes'):
            with self.subTest(answer):
                self.answer = answer
                self.assert_all_ok(self.live(guide('x = 1')))

    def test_no_request_goes_before_the_yes_and_the_token(self):
        self.live(guide(PUBLISH))
        order = [(kind, sent) for kind, _, sent in self.asked]
        self.assertEqual(order, [('confirm', 0), ('ask', 0)])
        self.assertNotEqual(self.wire, [])

    def test_it_says_how_many_records_stay_before_the_question(self):
        collection = f"""{CLIENT}{FIELDS}
files = FileSet.from_template('lc_{{year}}.tif', root='maps/').expand(year=list(range(2000, 2021)))
parts = DatasetCollection('parts/', metadata=Metadata(**fields))
for first in range(2000, 2021, 3):
    parts.add('Maps', files.filter(year=range(first, first + 3)))
parts.sync(zen)
parts.publish(zen)
"""
        for name, blocks in {
            'none': ['x = 1'],
            'plain': [PUBLISH, PUBLISH],
            'old': [OLD_PUBLISH],
            'collection': [collection],  # One call publishes seven records
        }.items():
            with self.subTest(name):
                before = len(self.published())
                self.live(guide(*blocks))
                told = ' '.join(self.asked[0][1].split())
                self.assertIn('sandbox', told.lower())
                self.assertIn('publish', told.lower())
                number = re.search(r'at most (\d+)', told)
                self.assertIsNotNone(number, told)
                # The script can count well, or refuse a publish that is over its number
                self.assertGreaterEqual(int(number[1]), len(self.published()) - before)

    def test_it_says_which_token_it_asks_for(self):
        self.live(guide('x = 1'))
        self.assertIn(SANDBOX, self.asked[1][1])

    def test_an_input_that_cannot_be_hidden_stops_the_run(self):
        read = []

        def ask(text=''):  # As getpass does when there is no terminal: it warns, and then reads
            warnings.warn('Can not control echo.', getpass.GetPassWarning, stacklevel=2)
            read.append(text)
            return TOKEN

        self.assertEqual(self.live(guide(PUBLISH), ask=ask), 2)
        self.assertEqual((read, self.wire), ([], []))

    def test_no_token_and_no_answer_stop_the_run(self):
        def raises(error):
            def question(text=''):
                raise error

            return question

        for name, given in {
            'empty': {'ask': lambda text='': ''},
            'spaces': {'ask': lambda text='': '  '},
            'the end of the input at the token': {'ask': raises(EOFError())},
            'Ctrl-C at the token': {'ask': raises(KeyboardInterrupt())},
            'the end of the input at the question': {'confirm': raises(EOFError())},
            'Ctrl-C at the question': {'confirm': raises(KeyboardInterrupt())},
        }.items():
            with self.subTest(name):
                self.assertEqual(self.live(guide(PUBLISH), **given), 2)
                self.assertEqual(self.wire, [])

    def test_the_command_stops_with_no_input(self):
        result = run_command(stdout=subprocess.PIPE)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 2, output)
        self.assertIn('at most', output)
        self.assertNotIn('Traceback', output)
        self.assertNotIn(SHELL, output)


class TestToken(LiveCase):
    def test_the_token_of_the_shell_is_not_used(self):
        self.sandbox.tokens = (TOKEN, SHELL)  # It would work
        with patch.dict(os.environ, {'ZENODO_TOKEN': SHELL, 'RDM_TOKEN': SHELL}):
            show = f"{DRAFT}raise ValueError(token + os.environ['RDM_TOKEN'])"
            for name, ask, code in (('token', self.ask, 1), ('no token', lambda text='': '', 2)):
                with self.subTest(name):
                    before = dict(os.environ)
                    self.assertEqual(self.live(guide(show), ask=ask), code)
                    self.assertTrue(dict(os.environ) == before)  # Shows no value when it fails
                    self.assertNotIn(SHELL, self.output)
                    self.assertEqual([r for r in self.wire if SHELL in str(r['headers'])], [])

    def test_nothing_of_the_run_stays(self):
        with patch.dict(os.environ):
            os.environ.pop('ZENODO_TOKEN', None)
            os.environ.pop('RDM_TOKEN', None)
            for end in ('x = 1', '1 / 0', 'raise KeyboardInterrupt'):
                with self.subTest(end):
                    before, folder = dict(os.environ), os.getcwd()
                    send = requests.Session.send
                    self.live(guide(f'{DRAFT}{end}'))
                    self.assertTrue(dict(os.environ) == before)
                    self.assertEqual(os.getcwd(), folder)
                    self.assertIs(requests.Session.send, send)

    def test_the_password_file_of_the_owner_is_not_used(self):
        """`requests` puts the password of a netrc file in the place of the token."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'netrc')
            path.write_text('default login ana password a-password\n', encoding='utf-8')
            with patch.dict(os.environ, {'NETRC': str(path)}):
                self.assert_all_ok(self.live(guide(PUBLISH, DRAFT)))
        sent = [r['headers'].get('Authorization') or '' for r in self.wire]
        self.assertEqual([value for value in sent if value.startswith('Basic')], [])
        self.assertEqual(self.left(), [])

    def test_no_process_starts_while_the_token_is_there(self):
        started = []

        def start(process, *args, **kwargs):
            started.extend(args[:1] if self.asked[-1:] and self.asked[-1][0] == 'ask' else ())
            raise OSError('no process')

        with patch.object(subprocess.Popen, '__init__', start):
            self.live(guide(PUBLISH))
        self.assertEqual(started, [])

    def test_the_token_is_not_in_the_output(self):
        """`live()` looks for it in each form. Here, each example must also fail and say it."""

        def hook(request):
            if '/broken' in request.url:
                raise requests.ConnectionError(f'Max retries exceeded with url: {request.url}')

        self.hook = hook
        shown = Example(f'{CLIENT}print(token)', 1, want='another text\n')
        documents = [Document('shown.md', [shown])]
        for name, end in {
            'plain': 'raise ValueError(token)',
            'bearer': "raise ValueError(str({'Authorization': f'Bearer {token}'}))",
            'quoted': "from urllib.parse import quote\nraise ValueError(quote(token, safe=''))",
            'half': 'from urllib.parse import quote\nraise ValueError(quote(token))',
            'lower': "raise ValueError(token.replace('/', '%2f').replace('+', '%2b'))",
            'bytes': 'raise ValueError(token.encode())',
            'name': 'raise type(token, (Exception,), {})()',
            'warning': 'import warnings\nwarnings.warn(token)',
            'address': "requests.get(Zenodo.sandbox_url + '/broken?access_token=' + token)",
            'params': "requests.get(Zenodo.sandbox_url + '/broken', params={'a': token})",
            'refused': "requests.get('https://example.com/', params={'a': token})",
            'header': "requests.get('https://example.com/', headers={'X-Token': token})",
        }.items():
            documents.append(guide(f'{CLIENT}{end}', path=f'{name}.md'))
        self.assertEqual(self.live(*documents), 1)
        self.assertEqual(set(self.results.values()), {'FAIL'}, self.results)
        self.assertIn('Max retries exceeded', self.output)

    def test_an_error_out_of_an_example_is_a_failure_of_its_document(self):
        """The runner makes the `draft` of a docstring before the first example."""

        def hook(request):
            if request.method == 'POST' and request.url == f'{SANDBOX}/api/records':
                if self.published():  # After the record of the script
                    raise requests.ConnectionError(f'{request.url}?t={quote(TOKEN, safe="")}')

        self.hook = hook
        docstring = Document('zen/utils.py', [Example('draft.update()', 1)], 'one')
        self.assertEqual(self.live(docstring, guide('x = 1', path='b.md')), 1)
        self.assertEqual(self.results, {'zen/utils.py (one)': 'FAIL', 'b.md': 'ok'})

    def test_a_token_that_the_sandbox_refuses(self):
        self.sandbox.tokens = ('another-token',)
        self.assertNotEqual(self.live(guide(PUBLISH)), 0)
        self.assertIn('403', self.output)

    def test_the_texts_of_the_examples_stand_for_the_token(self):
        for text in PLACEHOLDERS:
            with self.subTest(text):
                block = f"""
from zen import InvenioRDM, Zenodo
Zenodo(Zenodo.sandbox_url, '{text}').create_draft()
InvenioRDM('https://rdm.example.org', token='{text}').create_draft()
Zenodo(Zenodo.sandbox_url, '{text}').api.create_deposition()
"""
                self.assert_all_ok(self.live(guide(block)))
                self.assertEqual([r for r in self.wire if text in str(r['headers'])], [])

    def test_the_token_goes_only_where_the_example_sends_one(self):
        block = f"""{CLIENT}
from zen.errors import InvenioRDMError
for client in (Zenodo(Zenodo.sandbox_url, 'wrong_token'), Zenodo(Zenodo.sandbox_url)):
    try:
        client.create_draft()
    except InvenioRDMError:
        pass
    else:
        raise ValueError('a draft with no good token')
"""
        self.assert_all_ok(self.live(guide(block)))
        sent = [r['headers'].get('Authorization') for r in self.wire]
        self.assertIn('Bearer wrong_token', sent)
        self.assertIn(None, sent)


class TestGuard(LiveCase):
    def run_blocks(self, blocks):
        """Each block is a document of its own. Gives the lines of their failures."""
        names = {f'd{number}.md': block for number, block in enumerate(blocks)}
        code = self.live(*(guide(CLIENT + block, path=name) for name, block in names.items()))
        lines = self.report.split('\n')
        return code, {
            block: '\n'.join(line for line in lines if f'{name}:' in line)
            for name, block in names.items()
        }

    def assert_refused(self, blocks, host):
        _, failures = self.run_blocks(blocks)
        for block, failure in failures.items():
            with self.subTest(block):
                self.assertIn(host, failure, self.output)  # It says which request
        self.assertEqual(set(self.results.values()), {'FAIL'})
        others = [r['url'] for r in self.wire if not r['url'].startswith(f'{SANDBOX}/')]
        self.assertEqual(others, [])

    def test_another_host_can_be_read(self):
        code, _ = self.run_blocks(
            [
                "Zenodo().get_record('4996812').files.keys()",
                "Zenodo().get_record('19341175')",
                "assert requests.get('https://example.com/a?b=c').text == 'a text'",
                "requests.head('https://example.com/a').raise_for_status()",
            ]
        )
        self.assert_all_ok(code)
        self.assertEqual(len(self.sent('GET', f'{ZENODO}/api/records/4996812')), 2)
        self.assertEqual(self.sent('GET', 'https://example.com/'), ['https://example.com/a?b=c'])
        self.assertEqual(self.sent('HEAD'), ['https://example.com/a'])

    def test_a_write_to_another_host_is_refused(self):
        writes = [
            f"requests.request('{method}', '{ZENODO}/api/records')"
            for method in ('POST', 'PUT', 'PATCH', 'DELETE')
        ]
        self.assert_refused([*writes, 'Zenodo().create_draft()'], 'zenodo.org')

    def test_a_write_to_a_host_that_looks_like_the_sandbox_is_refused(self):
        addresses = (
            'http://sandbox.zenodo.org/api/records',
            'https://sandbox.zenodo.org:8443/api/records',
            'https://sandbox.zenodo.org.example.com/api/records',
            'https://a.sandbox.zenodo.org/api/records',
            'https://sandbox.zenodo.org@example.com/api/records',
            'https://example.com/?https://sandbox.zenodo.org/api/records',
        )
        self.assert_refused([f"requests.post('{address}')" for address in addresses], '')

    def test_a_read_of_another_host_with_the_token_is_refused(self):
        self.assert_refused(
            [
                "requests.get(f'https://example.com/a?access_token={token}')",
                "requests.get('https://example.com/a', params={'access_token': token})",
                "requests.get(f'https://example.com/{token}/a')",
                "requests.head('https://example.com/a', params={'access_token': token})",
                "requests.get('https://example.com/a', headers={'Authorization': token})",
                "requests.get('https://example.com/a', headers={'X-Token': token})",
                "requests.get('https://example.com/a', cookies={'session': token})",
                "requests.get('https://example.com/a', data=token)",
                "requests.get('https://example.com/a', data=token.encode())",
                "requests.get('https://example.com/a', data={'token': token})",
                "requests.get('https://example.com/a', json={'token': token})",
            ],
            'example.com',
        )

    def test_the_token_does_not_go_to_the_sandbox_with_no_encryption(self):
        block = "requests.get('http://sandbox.zenodo.org/a', headers={'X-Token': token})"
        self.assert_refused([block], 'sandbox.zenodo.org')

    def redirect(self, location, start='/api/redirect'):
        """The sandbox answers the addresses with this start with the address of another place."""
        handle = type(self.sandbox).handle

        def answer(http):
            if not http.path.startswith(start):
                return handle(self.sandbox, http)
            http.rfile.read(int(http.headers.get('Content-Length') or 0))
            http.send_response(307)
            http.send_header('Location', location)
            http.send_header('Content-Length', '0')
            http.end_headers()

        self.sandbox.handle = answer

    def test_a_redirect_to_another_host_does_not_carry_the_token(self):
        place = f'{ZENODO}/api/records/4996812'
        start = "address = Zenodo.sandbox_url + '/api/redirect'\n"
        self.redirect(place)
        code, _ = self.run_blocks([f'{start}zen.http_get(address)'])
        self.assert_all_ok(code)
        self.assertEqual(self.sent('GET', ZENODO), [place])  # `live()` looks for the token in it

        for name, location, block in (
            ('in a header', place, "requests.get(address, headers={'X-Token': token})"),
            ('in the body', place, 'requests.get(address, data=token)'),
            ('in the address', f'{place}?access_token={TOKEN}', 'zen.http_get(address)'),
            ('quoted', f'{place}?t={quote(TOKEN, safe="")}', 'zen.http_get(address)'),
        ):
            with self.subTest(name):
                self.wire.clear()
                self.redirect(location)
                self.live(guide(f'{CLIENT}{start}{block}'))  # `live()` looks for the token
                self.assertNotEqual(self.sent('GET', f'{SANDBOX}/api/redirect'), [])

    def test_a_write_that_is_redirected_to_another_host_is_refused(self):
        path = f'/api/files/{self.deposition_before + 1}/'  # The bucket of the next deposition
        write = f"zen.api.create_deposition()\nrequests.put(Zenodo.sandbox_url + '{path}a.csv')"
        self.redirect(f'{ZENODO}/api/records', path)
        self.assert_refused([write], 'https://zenodo.org')
        self.assertEqual(len(self.sent('PUT', f'{SANDBOX}{path}')), 1)

    def test_a_write_that_is_redirected_to_a_draft_of_the_owner_is_refused(self):
        path = f'/api/files/{self.deposition_before + 1}/a.csv'  # The bucket of the next deposition
        self.redirect(f'{SANDBOX}/api/records/{self.draft_before}/draft', path)
        sent = self.send_all([('PUT', path)], 'zen.api.create_deposition()')
        self.assertIn(('PUT', path), sent)
        self.assert_not_of_the_owner(sent)

    def test_the_other_service_of_the_examples_is_the_sandbox(self):
        block = f"""{CLIENT}
rdm = InvenioRDM('https://rdm.example.org', token=os.environ['RDM_TOKEN'])
assert rdm.create_draft().links['self'].startswith(Zenodo.sandbox_url)
"""
        self.assert_all_ok(self.live(guide(block)))
        self.assertEqual([r['url'] for r in self.wire if 'rdm.example.org' in r['url']], [])

    def send_all(self, writes, start=''):
        """Sends each (method, path) in an example of its own, with the token. The path is a part of
        an f-string. Gives the ones that left."""
        blocks = [
            f"requests.request('{method}', f'{SANDBOX}{path}', json={{}}, "
            + "headers={'Authorization': f'Bearer {token}'})"
            for method, path in writes
        ]
        before = len(self.wire)
        self.assertEqual(self.live(guide(f'{CLIENT}{start}', *blocks)), 1)
        self.assertEqual(self.report.count('a.md:'), len(writes), self.report)  # Each one fails
        return [(r['method'], r['url'].removeprefix(SANDBOX)) for r in self.wire[before:]]

    def assert_not_of_the_owner(self, sent):
        """No write has the id of what the owner had before, in any form."""
        ids = rf'(?<!\w)({self.draft_before}|{self.deposition_before})(?!\w)'
        writes = [(m, path) for m, path in sent if m not in ('GET', 'HEAD')]
        self.assertEqual([w for w in writes if re.search(ids, unquote(w[1]))], [])

    def test_a_write_to_what_the_run_did_not_make_is_refused(self):
        record = f'/api/records/{self.draft_before}'
        old = f'/api/deposit/depositions/{self.deposition_before}'
        ends = ('', '/draft', '/draft/files', '/draft/files/a.csv', '/draft/files/a.csv/content')
        ends += ('/draft/files/a.csv/commit', '/draft/pids/doi', '/draft/actions/publish')
        ends += ('/draft/actions/files-import', '/versions', '/access/links')
        old_ends = ('', '/files', '/files/f-a.csv', '/actions/publish', '/actions/edit')
        old_ends += ('/actions/discard', '/actions/newversion')
        paths = [record + end for end in ends] + [old + end for end in old_ends]
        before = self.mine()
        sent = self.send_all(
            [(method, path) for path in paths for method in ('POST', 'PUT', 'PATCH', 'DELETE')]
        )
        self.assert_not_of_the_owner(sent)
        self.assertEqual(self.mine(), before)

    def test_an_address_written_in_another_way_is_refused(self):
        id, old = self.draft_before, self.deposition_before
        paths = [
            f'//api/records/{id}/draft',
            f'/api//records/{id}/draft',
            f'/api/records//{id}/draft',
            f'/api/records/{id}//draft',
            f'/api/records/{id}/draft/',
            f'/api/records/{id}/draft//',
            f'/api/records/{id}%2Fdraft',
            f'/api/records/{id}%2fdraft',
            f'/api/records%2F{id}/draft',
            f'/api%2Frecords/{id}/draft',
            f'/api/records/{id}/%64raft',
            f'/%61pi/records/{id}/draft',
            f'/API/records/{id}/draft',
            f'/api/Records/{id}/draft',
            f'/api/records/{id}/DRAFT',
            f'/api/./records/{id}/draft',
            f'/api/x/../records/{id}/draft',
            f'/api/records/{id}/draft?a=b',
            f'//api/deposit/depositions/{old}',
            f'/api/deposit//depositions/{old}',
            f'/api/deposit/depositions/{old}/',
            f'/api/deposit%2Fdepositions/{old}',
            f'/api/Deposit/depositions/{old}',
            # Through a record of the run. `requests` leaves the last ones as they are
            f'/api/records/{{draft.id}}/../{id}/draft',
            f'/api/records/{{draft.id}}/%2e%2e/{id}/draft',
            f'/api/records/{{draft.id}}%2F..%2F{id}/draft',
            f'/api/records/{{draft.id}}/draft/files/%2e%2e/%2e%2e/%2e%2e/{id}/draft',
            # As the name of a file
            f'/api/records/{{draft.id}}/draft/files/..%2F..%2F..%2F{id}%2Fdraft',
            f'/api/files/a-bucket/..%2F..%2Frecords%2F{id}%2Fdraft',
        ]
        before = self.mine()
        sent = self.send_all(
            [(method, path) for path in paths for method in ('PUT', 'DELETE')],
            'draft = zen.create_draft()',
        )
        self.assert_not_of_the_owner(sent)
        self.assertEqual(self.mine(), before)

    def test_a_write_to_an_address_that_the_script_does_not_know_is_refused(self):
        writes = [
            ('PUT', '/api/records'),
            ('PATCH', '/api/records'),
            ('DELETE', '/api/records'),
            ('DELETE', '/api/deposit/depositions'),
            ('POST', '/'),
            ('POST', '/api/communities'),
            ('DELETE', '/api/user/records'),
            ('POST', '/api/a-new-one'),
            ('POST', '/account/settings/applications/tokens/new/'),
            ('POST', '/api/records/{draft.id}/draft/review'),
            ('POST', '/api/records/{draft.id}/access/links'),
            ('PATCH', '/api/records/{draft.id}/draft'),
            ('DELETE', '/api/records/{draft.id}'),
            ('POST', '/api/deposit/depositions/{id}/actions/a-new-one'),
            # The files of a deposition
            ('POST', '/api/files/{bucket}/data.csv'),
            ('PATCH', '/api/files/{bucket}/data.csv'),
            ('DELETE', '/api/files/{bucket}/data.csv'),
            ('DELETE', '/api/files/{bucket}'),
        ]
        start = f"""{DEPOSITION}
bucket = zen.api.get_deposition_bucket(id).split('/')[-1]
draft = zen.create_draft()
"""
        sent = self.send_all(writes, start)
        forms = [(m, re.sub(r'{.*?}', '[^/]+', path).replace('.', '[.]')) for m, path in writes]
        left = [w for w in sent if any(w[0] == m and re.fullmatch(form, w[1]) for m, form in forms)]
        self.assertEqual(left, [])

    def test_every_write_of_zen_to_its_own_records_goes_on(self):
        """In the new API and in the old one, with a file name that an address has to quote."""
        new = f"""{DRAFT}
draft.upload_file('data.csv', key='a map é (1), 50%..tif')
draft.files['data.csv'].delete()
draft.reserve_doi()
draft.publish()
edit = zen.get_record(draft.id).edit()
edit.metadata.title = 'A new title'
edit.update()
edit.publish()
zen.get_record(draft.id).edit().delete()
second = zen.get_record(draft.id).new_version()
second.import_files()
second.metadata.publication_date = '2026-12-18'
second.update()
second.publish()
"""
        old = f"""{DEPOSITION}
zen.api.create_deposition_file(id, 'data.csv', 'another.csv', progress=False)
files = zen.api.list_deposition_files(id)
zen.api.sort_deposition_files(id, files)
zen.api.delete_deposition_file(files[1])
zen.api.update_deposition(id, zen.api.retrieve_deposition(id)['metadata'])
zen.api.publish_deposition(id)
zen.api.edit_deposition(id)
zen.api.discard_deposition(id)
zen.api.delete_deposition(zen.api.new_version_deposition(id))
"""
        self.assert_all_ok(self.live(guide(new, path='a.md'), guide(old, path='b.md')))
        self.assertEqual(self.left(), [])

    def test_it_waits_between_two_requests_to_the_same_host(self):
        pause = 0.04
        reads = "Zenodo().get_record('4996812')\nZenodo().get_record('19341175')\n"
        self.assert_all_ok(self.live(guide(DRAFT, f'{CLIENT}{reads}{reads}'), pause=pause))
        for host in (SANDBOX, ZENODO):
            times = [r['time'] for r in self.wire if r['url'].startswith(f'{host}/')]
            waits = [after - before for before, after in zip(times, times[1:], strict=False)]
            self.assertGreaterEqual(len(waits), 3)
            self.assertGreater(min(waits), pause * 0.9, host)


class TestRecords(LiveCase):
    def test_the_ids_of_the_examples_are_of_a_record_of_the_script(self):
        for id in ('123456', '1234', '8226282', '8226283'):
            with self.subTest(id):
                self.wire.clear()
                before = self.published()
                block = f"""{CLIENT}
record = zen.get_record('{id}')
assert record.is_published
assert record.files.keys() == ['land_cover.tif'], record.files.keys()
assert zen.get_record("{id}").id == record.id
"""
                self.assert_all_ok(self.live(guide(block)))
                (own,) = set(self.published()) - set(before)  # One, and it is small
                self.assertIn(f'{SANDBOX}/api/records/{own}', self.sent('GET'))
                self.assertLess(sum(entry['size'] for entry, _ in self.entries(own)), 10_000)
                self.assertRegex(self.report, rf'\b{own}\b')

    def entries(self, id):
        return self.sandbox.files[id].values()

    def test_the_records_of_zenodo_are_read_there_with_no_token(self):
        block = """
from zen import Zenodo
assert Zenodo().get_record('4996812').id == '4996812'
assert Zenodo().get_record('19341175').id == '19341175'
"""
        self.assert_all_ok(self.live(guide(block)))
        reads = [r for r in self.wire if r['url'].startswith(f'{ZENODO}/')]
        self.assertEqual(len(reads), 2)
        self.assertEqual([r for r in reads if 'Authorization' in r['headers']], [])

    def test_the_design_is_left_out_and_the_output_says_it(self):
        design = guide('1 / 0', path='docs/design-0.7.md')
        self.assertEqual(self.live(design, guide('x = 1')), 0)
        self.assertIn('docs/design-0.7.md', self.output)
        self.assertNotIn('ZeroDivisionError', self.output)
        self.assertRegex(self.report, r'(?m)^.*\b1\b[^\d\n]*\b0\b')  # One document ran

    def test_the_drafts_are_deleted(self):
        for name, block in {
            'a draft': DRAFT,
            'two drafts': 'zen.create_draft()\nzen.create_draft()',
            'a new version': f'{PUBLISH}draft.new_version()',
            'a deposition': 'zen.api.create_deposition()',
            'a new version of a deposition': f"""{OLD_PUBLISH}
assert zen.api.new_version_deposition(id)['id'] != id
""",
        }.items():
            for end in ('', '\n1 / 0', '\nraise SystemExit', '\nraise KeyboardInterrupt'):
                with self.subTest(name, end=end):
                    self.wire.clear()
                    code = self.live(guide(f'{CLIENT}{block}{end}'))
                    self.assertEqual(code, 1 if end else 0, self.output)
                    self.assertEqual(self.left(), [])
                    self.assertNotEqual(self.sent('DELETE', SANDBOX), [])

    def test_the_drafts_before_the_run_stay(self):
        before = self.mine()
        self.live(
            guide(
                CLIENT,
                f"""
draft = zen.get_draft('{self.draft_before}')
draft.metadata.title = 'A new title'
draft.metadata.resource_type = 'dataset'
draft.update(quietly=True)
""",
                f"zen.api.update_deposition({self.deposition_before}, {{'title': 'A new title'}})",
                'zen.list_drafts()\nzen.api.list_depositions()\nzen.create_draft()',
            )
        )
        self.assertEqual(self.mine(), before)
        self.assertEqual(self.report.count('a.md:'), 2, self.report)  # The two updates
        self.assertEqual(self.left(), [])
        self.assertEqual(len(self.sent('DELETE')), 1)

    def test_a_published_record_is_not_asked_for_deletion(self):
        self.assert_all_ok(self.live(guide(PUBLISH, OLD_PUBLISH)))
        self.assertEqual(len(self.published()), 3)  # With the one of the script
        self.assertEqual(self.sent('DELETE'), [])
        self.assertEqual([url for url in self.sent('POST') if 'discard' in url], [])

    def test_an_edit_that_is_open_is_discarded(self):
        for name, block in {
            'a record': f'{PUBLISH}zen.get_record(draft.id).edit()',
            'the record of the script': "zen.get_record('1234').edit()",
            'a deposition': f'{OLD_PUBLISH}zen.api.edit_deposition(id)',
        }.items():
            with self.subTest(name):
                before = self.published()
                self.assert_all_ok(self.live(guide(f'{CLIENT}{block}')))
                self.assertEqual(self.left(), [])
                new = set(self.published()) - set(before)
                self.assertEqual(len(new), 1 if 'script' in name else 2)  # They are still there

    def test_a_draft_that_its_example_deletes_is_not_a_problem(self):
        self.assert_all_ok(self.live(guide(f'{DRAFT}id = draft.id\ndraft.delete()')))
        (deleted,) = {url.split('/')[-2] for url in self.sent('DELETE')}
        self.assertNotRegex(self.report, rf'\b{deleted}\b')

    def test_a_deletion_that_fails_does_not_stop_the_others(self):
        for name in ('an answer', 'an error'):
            with self.subTest(name):
                self.sandbox.records = {
                    id: r for id, r in self.sandbox.records.items() if id not in self.left()
                }
                first = []

                def hook(request, first=first, name=name):
                    if request.method != 'DELETE':
                        return None
                    first.append(request.url)
                    if request.url != first[0]:
                        return None
                    if name == 'an answer':
                        return respond(request, 500)
                    raise requests.ConnectionError(f'{request.url}?access_token={TOKEN}')

                self.hook = hook
                create = 'zen.create_draft()\n' * 3
                self.live(guide(f'{CLIENT}{create}'))
                self.assertEqual(len(self.left()), 1)
                self.assertEqual(self.left()[0], first[0].split('/')[-2])
                self.assertRegex(self.report, rf'\b{self.left()[0]}\b')

    def test_an_edit_whose_discard_fails_is_tried_again_and_then_named(self):
        def closes(request):
            end = {'DELETE': '/draft', 'POST': '/actions/discard'}.get(request.method)
            return end is not None and request.url.endswith(end)

        def fail_with(result, calls, times):
            def fail(request):
                if closes(request):
                    calls.append(request.url)
                    if len(calls) <= times:
                        if isinstance(result, int):
                            return respond(request, result)
                        raise result
                return None

            return fail

        def nothing(request):
            return None

        for kind, block in {
            'a record': f'{PUBLISH}zen.get_record(draft.id).edit()',
            'a deposition': f'{OLD_PUBLISH}zen.api.edit_deposition(id)',
        }.items():
            for name, when, result in (
                ('a 503', 'hook', 503),
                ('no connection', 'hook', requests.ConnectionError('no connection')),
                ('a timeout after the work', 'after', requests.ReadTimeout('a timeout')),
                ('Ctrl-C', 'hook', KeyboardInterrupt()),
                ('Ctrl-C after the work', 'after', KeyboardInterrupt()),
            ):
                for times in (1, 1000):
                    with self.subTest(kind, failure=name, times=times):
                        before, calls = self.left(), []
                        self.hook = self.after = nothing
                        setattr(self, when, fail_with(result, calls, times))
                        self.live(guide(block))
                        id = re.search(r'/(?:records|depositions)/([^/]+)/', calls[0])[1]
                        self.assertGreater(len(calls), 1, 'it was not tried again')
                        if times == 1:
                            self.assertEqual(self.left(), before)
                            self.assertNotIn(f'/uploads/{id}', self.report)
                        else:
                            self.assert_has_link(id)

    def test_a_publish_with_no_answer_may_be_published(self):
        """Its state is not known at the end: every request after it fails too."""
        for kind, block in {'a record': PUBLISH, 'a deposition': OLD_PUBLISH}.items():
            for name in ('a 503', 'no connection', 'a refusal'):
                with self.subTest(kind, later=name):
                    lost = []

                    def after(request, lost=lost):
                        if request.url.endswith('/actions/publish') and len(self.published()) > 1:
                            if not lost:
                                lost.append(request.url.split('/actions/')[0].split('/')[5:])
                                raise requests.ReadTimeout('a timeout')

                    def hook(request, lost=lost, name=name):
                        if not lost:
                            return None
                        if name == 'no connection':
                            raise requests.ConnectionError('no connection')
                        return respond(request, 503 if name == 'a 503' else 403)

                    self.sandbox.records = {self.draft_before: {**self.mine()[0]}}
                    self.sandbox.depositions = {self.deposition_before: {**self.mine()[2]}}
                    self.hook, self.after = hook, after
                    self.assertEqual(self.live(guide(block)), 1)
                    id = [piece for piece in lost[0] if piece not in ('depositions', 'draft')][0]
                    self.assert_has_link(id)
                    self.assertIn('may be published', self.report)
                    self.assertNotRegex(self.report, r'(?i)not deleted|delete (it|them)')

    def test_a_publish_with_no_answer_that_is_then_known(self):
        """The service has no draft to delete: the record was published."""
        lost = []

        def after(request):
            if request.url.endswith('/actions/publish') and len(self.published()) > 1 and not lost:
                lost.append(request.url.split('/')[5])
                raise requests.ReadTimeout('a timeout')

        def hook(request):
            return respond(request, 404) if lost and request.method == 'DELETE' else None

        self.hook, self.after = hook, after
        self.assertEqual(self.live(guide(PUBLISH)), 1)
        self.assertRegex(self.report, rf'\b{lost[0]}\b')
        self.assertNotRegex(self.report, r'(?i)not deleted|delete (it|them)|may be published')

    def test_ctrl_c_stops_the_run_and_the_report_is_given(self):
        stopped = guide(f'{DRAFT}raise KeyboardInterrupt')
        self.assertEqual(self.live(stopped, guide(PUBLISH, path='b.md')), 1)
        self.assertEqual(len(self.published()), 1)  # Only the one of the script
        self.assertRegex(self.report, rf'\b{self.published()[0]}\b')

    def test_the_draft_of_the_script_is_deleted_when_it_is_not_published(self):
        self.sandbox.failures.append(('POST', '/actions/publish', 500))
        self.assertNotEqual(self.live(guide('x = 1')), 0)
        self.assertEqual((self.published(), self.left()), ([], []))


class TestStops(LiveCase):
    """The drafts are deleted also when the terminal is closed or the output cannot be written."""

    signals = [name for name in ('SIGTERM', 'SIGHUP') if hasattr(signal, name)]

    def catch(self, name):
        """Takes the signal that the script does not take: it would end the tests."""
        number, missed = getattr(signal, name), []

        def handler(*args):
            missed.append(name)

        self.addCleanup(signal.signal, number, signal.signal(number, handler))
        return number, handler, missed

    def test_a_signal_stops_the_run_as_ctrl_c_does(self):
        for name in self.signals:
            with self.subTest(name):
                number, handler, missed = self.catch(name)
                ctrl_c, before = signal.getsignal(signal.SIGINT), len(self.published())
                stop = guide(f'{DRAFT}import signal\nsignal.raise_signal(signal.{name})')
                self.assertEqual(self.live(stop, guide(PUBLISH, path='b.md')), 1)
                self.assertEqual(missed, [])
                self.assertEqual(self.left(), [])
                self.assertEqual(len(self.published()) - before, 1)  # The next did not run
                self.assertRegex(self.report, rf'\b{self.published()[-1]}\b')
                self.assertIs(signal.getsignal(number), handler)
                self.assertIs(signal.getsignal(signal.SIGINT), ctrl_c)

    def test_the_handlers_are_put_back_after_a_run(self):
        for name in self.signals:
            number, handler, _ = self.catch(name)
            self.assert_all_ok(self.live(guide('x = 1')))
            self.assertIs(signal.getsignal(number), handler)

    def test_a_terminal_that_is_closed(self):
        """It gives a signal, and then each line of the output is an error."""
        for name in self.signals:
            with self.subTest(name):
                *_, missed = self.catch(name)
                stream = Broken(error=OSError(errno.EIO, 'Input/output error'))

                def hook(request, stream=stream):
                    if request.url.endswith('/api/close'):
                        stream.at = 1
                        return respond(request, 200)

                self.hook = hook
                close = "import signal\nrequests.get(Zenodo.sandbox_url + '/api/close')\n"
                block = f'{DRAFT}{close}signal.raise_signal(signal.{name})'
                self.assertNotEqual(self.live(guide(block), out=stream), 0)
                self.assertEqual((missed, self.left()), ([], []))

    def test_it_runs_out_of_the_main_thread(self):
        """Python takes a new signal handler only in the main thread."""
        with ThreadPoolExecutor(1) as pool:
            code = pool.submit(self.live, guide(DRAFT)).result()
        self.assert_all_ok(code)
        self.assertEqual(self.left(), [])

    def test_an_output_that_fails_at_any_line(self):
        documents, asked = [guide(DRAFT), guide(f'{DRAFT}1 / 0', path='b.md')], []
        for method, error, once in (
            ('write', BrokenPipeError(errno.EPIPE, 'Broken pipe'), False),
            ('flush', BrokenPipeError(errno.EPIPE, 'Broken pipe'), False),
            ('write', OSError(errno.ENOSPC, 'No space left on device'), True),
        ):
            stream = Broken(method=method)

            def confirm(text='', stream=stream):
                asked.append(stream.calls)
                return 'yes'

            self.live(*documents, out=stream, confirm=confirm)
            question = asked[-1]
            self.assertGreater(stream.calls, question)
            for at in range(1, stream.calls + 1):
                with self.subTest(method, error=error, at=at):
                    self.wire.clear()
                    broken = Broken(at, error, method, once)
                    self.assertNotEqual(self.live(*documents, out=broken), 0)
                    self.assertEqual(self.left(), [])
                    if at <= question:  # The owner did not read how many records stay
                        self.assertEqual(self.wire, [])

    def test_a_pipe_that_is_closed(self):
        read, write = os.pipe()
        os.close(read)
        try:
            result = run_command(stdout=write)
        finally:
            os.close(write)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Traceback', result.stderr)

    def test_a_text_that_the_output_cannot_take_does_not_stop_the_run(self):
        for encoding in ('ascii', 'utf-8'):
            with self.subTest(encoding):
                block = f"{DRAFT}raise ValueError('S\\u00e3o \\udcff Paulo')"
                documents = [guide(block, path='mapa_\u00e9.md'), guide(DRAFT, path='b.md')]
                self.assertEqual(self.live(*documents, out=Strict(encoding)), 1)
                self.assertRegex(self.output, r'(?m)^ok\s+b\.md')
                self.assertIn('Paulo', self.report)
                self.assertEqual(self.left(), [])


class TestProgress(LiveCase):
    """The first result takes minutes: until then, the script shows that it works."""

    def setUp(self):
        super().setUp()
        self.clock, self.each = Clock(), 0  # The seconds that a request takes
        for name in ('monotonic', 'time', 'sleep'):
            patched = patch(f'tests.live.{name}', getattr(self.clock, name))
            patched.start()
            self.addCleanup(patched.stop)
        self.hook = self.answer_in_time

    def answer_in_time(self, request):
        """/api/wait/42 is an answer that asks to wait 42 seconds."""
        self.clock.now += self.each
        wait = re.search(r'/api/wait/(\d+)$', request.url)
        if wait:
            response = respond(request, 429)
            response.headers['Retry-After'] = wait[1]
            return response

    def live_at(self, width, *documents, **given):
        with patch.dict(os.environ, {'COLUMNS': str(width), 'LINES': '24'}):
            return self.live(*documents, **given)

    @staticmethod
    def reads(number, path='a.md'):
        block = f"for n in range({number}):\n    requests.get(Zenodo.sandbox_url + '/api/records')"
        return guide(f'{CLIENT}{block}', path=path)

    @staticmethod
    def waits(*seconds, path='a.md'):
        """A document whose requests are answered with each wait, and then one more."""
        ends = [f'wait/{number}' for number in seconds] + ['records']
        block = f"for end in {ends}:\n    requests.get(Zenodo.sandbox_url + '/api/' + end)"
        return guide(f'{CLIENT}{block}', path=path)

    def test_it_says_that_it_runs_before_the_first_request(self):
        for out in (io.StringIO(), Terminal()):
            with self.subTest(type(out).__name__):
                self.wire.clear()
                shown = {}

                def ask(text='', out=out, shown=shown):
                    shown['at the token'] = out.getvalue()
                    return TOKEN

                def hook(request, out=out, shown=shown):
                    shown.setdefault('at the first request', out.getvalue())

                self.hook = hook
                self.assert_all_ok(self.live(guide('x = 1'), out=out, ask=ask))
                self.assertNotIn('Running.', shown['at the token'])
                line = re.search(r'(?m)^Running\. .*', shown['at the first request'])
                self.assertIsNotNone(line, shown['at the first request'])
                self.assertIn('5 minutes', line[0])
                self.assertEqual(self.output.count('Running.'), 1)

    def test_it_does_not_say_that_it_runs_with_no_token(self):
        self.assertEqual(self.live(guide('x = 1'), ask=lambda text='': ''), 2)
        self.assertNotIn('Running.', self.output)

    def test_the_line_has_the_document_its_requests_and_the_time(self):
        self.each, out, start = 10, Terminal(self.clock), self.clock.now
        self.assert_all_ok(self.live_at(80, self.reads(12), self.reads(3, 'b.md'), out=out))
        for name, requests_sent in (('a.md', 12), ('b.md', 3)):
            statuses = out.statuses(name)
            counts = [count for _, count, _ in statuses]
            self.assertTrue(counts, f'no line of {name} in {out.raw!r}')
            self.assertEqual(counts, sorted(counts))
            # At each request. The first one goes in the same second as the start of the document
            self.assertLessEqual(set(range(2, requests_sent)), set(counts))
            self.assertIn(counts[0], (0, 1))  # They are counted again in each document
            self.assertIn(counts[-1], (requests_sent - 1, requests_sent))
            for now, _, seconds in statuses:  # Since the start of the run, not of the document
                self.assertEqual(seconds, now - start)
        self.assertIn('2 min 10 s', out.raw)

    def test_the_first_name_is_the_record_of_the_script(self):
        out, shown = Terminal(self.clock), []

        def hook(request):
            shown.append(out.raw)
            self.clock.now += 10

        self.hook = hook
        self.assert_all_ok(self.live_at(80, guide('x = 1'), out=out))
        self.assertIn('\r', shown[0])
        self.assertIn('the record of the script: ', shown[0])  # Before the first answer
        self.assertGreater(len(out.statuses('the record of the script')), 3)

    def test_the_line_is_not_written_more_than_once_in_a_second(self):
        self.each, out = 0.25, Terminal(self.clock)
        self.assert_all_ok(self.live_at(80, self.reads(24), out=out))
        times = [now for now, *_ in out.statuses('a.md')]
        self.assertGreaterEqual(len(times), 4)  # 6 seconds
        waits = [after - before for before, after in zip(times, times[1:], strict=False)]
        self.assertGreaterEqual(min(waits), 1)

    def test_the_line_of_a_document_is_written_at_once_when_it_starts(self):
        out, shown = Terminal(self.clock), []  # The clock does not move

        def hook(request):
            shown.append(out.raw)

        self.hook = hook
        documents = [self.reads(1), guide('x = 1', path='b.md'), self.reads(1, 'c.md')]
        self.assert_all_ok(self.live_at(80, *documents, out=out))
        self.assertRegex(shown[-2], r'\ra\.md: |\r\x1b\[2?Ka\.md: ')
        self.assertRegex(shown[-1], r'\rc\.md: |\r\x1b\[2?Kc\.md: ')
        self.assertEqual(len(out.statuses('b.md')), 1)  # It sends no request

    def test_the_screen_shows_the_same_lines_as_another_output(self):
        """Each rest of the changing line is erased, also before the report."""
        self.each = 2

        def lines():
            return re.sub(r'\br\d+\b', 'ID', self.output)

        for name, end in (('to the end', '1 / 0'), ('Ctrl-C', 'raise KeyboardInterrupt')):
            with self.subTest(name):
                documents = [
                    guide(PUBLISH, path='docs/a-guide-with-a-long-name-that-leaves-a-rest.md'),
                    guide(f'{DRAFT}{end}', path='b.md'),
                    guide('x = 1', path='c.md'),
                ]
                code = self.live(*documents)
                plain, out = lines(), Terminal(self.clock)
                self.assertEqual(self.live_at(80, *documents, out=out), code)
                self.assertGreater(len(changing(out.raw)), 10)
                self.assertEqual(lines(), plain)

    def test_the_line_is_not_wider_than_the_terminal(self):
        self.each = 10
        name = 'docs/a-guide-with-a-name-that-is-long-for-a-phone.md'
        for width in (80, 40, 20):
            with self.subTest(width):
                out = Terminal(self.clock)
                self.live_at(width, self.reads(3, name), self.waits(42), out=out)
                texts = changing(out.raw)
                self.assertTrue([text for text in texts if text.startswith('docs/a-guide')], texts)
                self.assertTrue([text for text in texts if text.startswith('a.md: limit')])
                self.assertEqual([text for text in texts if len(text) > width], [])

    def test_a_wait_is_said_on_a_phone_with_a_long_name(self):
        out = Terminal(self.clock)
        self.live_at(40, self.waits(42, path='docs/a-guide-with-a-long-name.md'), out=out)
        (text,) = [text for text in changing(out.raw) if 'wait' in text]
        self.assertTrue(text.startswith('docs/a-g'), text)
        self.assertTrue(text.endswith(': limit reached, wait 42 s'), text)

    def test_the_line_is_cut_after_its_text_is_made_safe(self):
        with tempfile.TemporaryDirectory() as folder:
            home = os.path.join(folder, 'the-home-of-ana')
            with patch.dict(os.environ, {'HOME': home}):
                for secret, part in (
                    (TOKEN, 'live/t'),
                    (home, 'the-home'),
                    ('ana.silva@example.org', 'ana.silva'),
                ):
                    for width in (80, len(secret) - 3):  # The second one cuts the secret
                        with self.subTest(part, width=width):
                            out = Terminal(self.clock)
                            self.live_at(width, guide('x = 1', path=f'{secret}/a.md'), out=out)
                            self.assertNotIn(part, out.raw)
                            self.assertTrue([t for t in changing(out.raw) if t.startswith('<')])

    def test_a_terminal_that_takes_only_ascii(self):
        out, self.each = Strict('ascii'), 10
        out.isatty = lambda: True
        name = '\u00e9' * 12 + '.md'
        self.assertEqual(self.live_at(20, self.reads(3, name), out=out), 0)
        texts = changing(self.out.getvalue())
        self.assertTrue([text for text in texts if '\\xe9' in text], texts)
        self.assertEqual([text for text in texts if len(text) > 20], [])

    def test_a_wait_for_the_service_is_shown_on_a_terminal(self):
        for seconds, said in ((4, False), (5, True), (42, True)):
            with self.subTest(seconds):
                out, shown = Terminal(self.clock), []
                self.clock.slept = []
                self.clock.at_sleep = lambda out=out, shown=shown: shown.append(
                    out.getvalue().split('\n')[-1]
                )
                self.assert_all_ok(self.live_at(80, self.waits(seconds), out=out))
                self.assertEqual(sum(self.clock.slept), seconds)
                text = f'a.md: limit reached, wait {seconds} s'
                if said:
                    self.assertEqual(shown[0], text)  # During the wait
                    self.assertTrue([t for t in changing(out.raw) if t.strip() == text])
                    after = out.raw[out.raw.rfind('wait') :]
                    self.assertRegex(after, r'a\.md: \d requests?, ')  # The next request
                self.assertEqual('limit reached' in out.raw, said)
                self.assertNotIn('limit reached', self.output)  # It is erased

    def test_a_wait_of_zen_is_shown_too(self):
        block = guide(f"{CLIENT}zen.search_records('a')")
        for out, seconds in ((Terminal(self.clock), 42), (io.StringIO(), 42)):
            with self.subTest(type(out).__name__):
                shown = []
                package.http.sleep.side_effect = lambda _, out=out, shown=shown: shown.append(
                    out.getvalue()
                )
                self.sandbox.limit(
                    method='GET', end='/api/records', headers={'Retry-After': seconds}
                )
                self.assertEqual(self.live_at(80, block, out=out), 0)
                self.assertEqual(len(shown), 1)
                self.assertIn(f'a.md: limit reached, wait {seconds} s', shown[0])

    def test_a_long_wait_is_a_line_of_another_output(self):
        for seconds, said in ((29, 0), (30, 1), (42, 1)):
            with self.subTest(seconds):
                shown = []
                self.clock.at_sleep = lambda shown=shown: shown.append(self.out.getvalue())
                self.assert_all_ok(self.live(self.waits(seconds)))
                text = f'a.md: limit reached, wait {seconds} s\n'
                self.assertEqual(self.output.count('limit reached'), said)
                if said:
                    self.assertTrue(shown[0].endswith(f'\n{text}'), shown[0])  # During the wait

    def test_the_pause_of_the_script_is_not_a_limit_of_the_service(self):
        for out in (Terminal(self.clock), io.StringIO()):
            with self.subTest(type(out).__name__):
                self.assert_all_ok(self.live_at(80, self.reads(2), out=out, pause=31))
                self.assertGreater(len(self.clock.slept), 2)
                self.assertNotIn('limit reached', getattr(out, 'raw', self.output))

    def test_another_output_has_no_changing_line(self):
        self.each = 10
        self.assert_all_ok(self.live(self.reads(12), guide(DRAFT, path='b.md')))
        self.assertNotIn('\r', self.output)
        self.assertNotIn('\x1b', self.output)
        self.assertIsNone(STATUS.search(self.output))

    def test_a_terminal_that_fails_at_any_write(self):
        self.each, documents = 2, [guide(DRAFT), guide(DRAFT, path='b.md')]

        def terminal(*args):
            out = Broken(*args)
            out.isatty = lambda: True
            return out

        out = terminal()
        self.assertEqual(self.live_at(80, *documents, out=out), 0)
        self.assertGreater(len(changing(out.getvalue())), 10)
        for at in range(1, out.calls + 1):
            with self.subTest(at=at):
                broken = terminal(at, OSError(errno.EIO, 'Input/output error'))
                self.assertNotEqual(self.live_at(80, *documents, out=broken), 0)
                self.assertEqual(self.left(), [])
                self.assertEqual(broken.calls, at)  # Nothing is written after the error


class TestReport(LiveCase):
    def test_the_lines_and_the_report(self):
        documents = [
            guide('x = 1', path='a.md'),
            guide('1 / 0', path='b.md'),
            guide(PUBLISH, path='c.md'),
            guide('x = 1', path='d.md'),
            guide('x = 1', "{}['a-key']", "{}['a-key-2']", path='e.md'),
        ]
        self.assertEqual(self.live(*documents), 1)
        results = {'a.md': 'ok', 'b.md': 'FAIL', 'c.md': 'ok', 'd.md': 'ok', 'e.md': 'FAIL'}
        self.assertEqual(self.results, results)
        lines = self.output.removesuffix(self.report)
        for failure in ('b.md:1: ZeroDivisionError', "KeyError: 'a-key'", "KeyError: 'a-key-2'"):
            self.assertIn(failure, self.report)
            self.assertEqual(self.output.count(failure), 1, self.output)  # Only there
        self.assertRegex(lines, r'(?m)^FAIL\s+b\.md\b.*\b1\b')  # How many
        self.assertRegex(lines, r'(?m)^FAIL\s+e\.md\b.*\b2\b')
        self.assertIn(package.__version__, self.report)
        self.assertIn(platform.python_version(), self.report)
        self.assertRegex(self.report, r'(?m)^.*\b5\b[^\d\n]*\b2\b')  # 5 ran, 2 failed
        self.assertEqual(len(self.published()), 2)
        for id in self.published():
            self.assertRegex(self.report, rf'\b{id}\b')

    def test_a_fault_of_the_document_is_a_failure(self):
        document = guide('x = 1')
        document.faults.append('a.md: it has a saved output')
        self.assertEqual(self.live(document), 1)
        self.assertIn('it has a saved output', self.report)

    def test_the_output_has_no_path_of_the_machine_and_no_e_mail(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}):
            self.live(
                guide("import os\nopen(os.path.expanduser('~/a_file.txt'))", path='a.md'),
                guide('import zen\nraise ValueError(zen.__file__)', path='b.md'),
                guide("raise ValueError('The user ana.silva@example.org')", path='c.md'),
            )
        self.assertIn('a_file.txt', self.output)
        self.assertIn('The user', self.output)
        for text in (home, str(ROOT), 'ana.silva@example.org'):
            self.assertNotIn(text, self.output)


if __name__ == '__main__':
    unittest.main()
