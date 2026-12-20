"""Runs the examples of the project on the sandbox of Zenodo, https://sandbox.zenodo.org.

    python -m tests.live

It asks for a yes and for your token of the sandbox, and takes about 20 minutes. Create the token in
*Applications > Personal access tokens* of the sandbox, with the scopes `deposit:write` and
`deposit:actions`.

- The token is not shown, and not saved. It goes only to the sandbox. The variable `ZENODO_TOKEN` of
  your shell is not used.
- Only the sandbox is written. The other addresses of the examples are only read.
- The script publishes one small record, which stands for the ids of the examples, such as '1234'.
- The published records stay: the service does not delete them. The drafts are deleted after each
  document, also after Ctrl-C or when the terminal is closed. Your own drafts are not changed.

On a terminal, a line shows the requests and the time while it runs. At the end it gives a short
report, with no token, no path of your machine and no e-mail. The documents and the files that they
find are the ones of `tests/examples.py`.
"""

import ast
import contextlib
import getpass
import os
import platform
import re
import shutil
import signal
import sys
import tempfile
import warnings
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from time import monotonic, sleep, time
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import requests

import zen
from tests.examples import FIELDS, KINDS, PLACEHOLDERS, RECORDS, ROOT, Document, documents, run
from zen import Metadata, Zenodo

SANDBOX = Zenodo.sandbox_url
PAUSE = 0.7  # Seconds between two requests to a host: under 100 in a minute
FEW = 3  # With this number of requests left, or less, the next one waits for the reset
LONGEST = 70  # The longest wait for a reset, in seconds
TIMEOUT = (30, 120)  # The most seconds to connect, and to wait for an answer. zen waits 900
SHOWN_WAIT, SAID_WAIT = 5, 30  # The waits that a terminal shows, and that another output says
MANY = 10  # The turns of a loop that cannot be counted
LEFT_OUT = 'docs/design-0.7.md'

OWN = '1234'  # The example that gives the title and the file of the record of the script
OWN_IDS = ('1234', '123456', '8226282', '8226283')


# The output

ERASE = '\r\x1b[K'  # The line that changes


class Output:
    """Prints a text with no token, no path of the machine and no e-mail. After an error, such as a
    closed terminal, it is `broken` and prints nothing."""

    def __init__(self, out):
        self.out, self.broken = out or sys.stdout, False
        self.is_terminal, self.changing = self.out.isatty(), False
        home = os.path.expanduser('~')
        folders = sorted({str(ROOT), home, os.path.realpath(home)}, key=len, reverse=True)
        self.hidden = [(re.escape(path), '<folder>') for path in folders if len(path) > 1]
        self.hidden.append((r'[\w.+-]+@[\w-]+(\.[\w-]+)+', '<e-mail>'))

    def hide(self, token):
        """Hides the token, with each character as it is or as an address has it, such as %2F."""
        form = ''.join(f'(?:{re.escape(c)}|%{ord(c):02x})' for c in token)
        self.hidden.insert(0, (form, '<token>'))

    def safe(self, text):
        for form, name in self.hidden:
            text = re.sub(form, name, text, flags=re.I)
        encoding = getattr(self.out, 'encoding', None) or 'utf-8'
        return text.encode(encoding, 'backslashreplace').decode(encoding)

    def write(self, text):
        if not self.broken:
            try:
                self.out.write(text)
                self.out.flush()
            except (OSError, ValueError):
                self.broken = True

    def say(self, text=''):
        self.write(f'{ERASE if self.changing else ""}{self.safe(text)}\n')
        self.changing = False

    def show(self, text, end):
        """Writes the line of a terminal that changes in its place. When it is too long, the text is
        cut and the end stays, if there is room for both."""
        width = max(shutil.get_terminal_size().columns - 3, 1)  # Room for the ^C of the terminal
        text, room = self.safe(text), width - len(end)
        line = text[:room] + end if room >= 8 else (text + end)[:width]
        self.changing = True
        self.write(f'{ERASE}{line}')


class Progress:
    """Shows that the run goes on: the document, its requests and the time since the start."""

    def __init__(self, output):
        self.output, self.began, self.shown = output, monotonic(), 0
        self.name, self.requests = '', 0

    def start(self, name):
        self.name, self.requests = name, 0
        self.show()

    def request(self):
        self.requests += 1
        if monotonic() - self.shown >= 1:
            self.show()

    def show(self):
        if not self.output.is_terminal:
            return
        self.shown = monotonic()
        minutes, seconds = divmod(int(self.shown - self.began), 60)
        spent = f'{minutes} min {seconds} s' if minutes else f'{seconds} s'
        many = f'{self.requests} request{"" if self.requests == 1 else "s"}'
        self.output.show(self.name, f': {many}, {spent}')

    def wait(self, seconds):
        end = f': limit reached, wait {round(seconds)} s'
        if self.output.is_terminal and seconds >= SHOWN_WAIT:
            self.shown = monotonic()
            self.output.show(self.name, end)
        elif not self.output.is_terminal and seconds >= SAID_WAIT:
            self.output.say(self.name + end)


# The guard of the requests


class Refused(Exception):
    """A request that was not sent."""


def _origin(url):
    return '{0.scheme}://{0.netloc}'.format(urlsplit(url))


# The writes to the sandbox that go on, and what they do to a record. The first * is its id, and the
# one after `files` is the name of a file. Any other write is refused.
WRITES = {
    'POST records': 'create',
    'POST records/*/versions': 'new version',
    'POST records/*/draft': 'edit',
    'PUT records/*/draft': 'change',
    'DELETE records/*/draft': 'delete',
    'POST records/*/draft/actions/publish': 'publish',
    'POST records/*/draft/actions/files-import': 'change',
    'POST records/*/draft/pids/doi': 'change',
    'POST records/*/draft/files': 'change',
    'DELETE records/*/draft/files/*': 'change',
    'PUT records/*/draft/files/*/content': 'change',
    'POST records/*/draft/files/*/commit': 'change',
    'POST deposit/depositions': 'create',
    'PUT deposit/depositions/*': 'change',
    'DELETE deposit/depositions/*': 'delete',
    'PUT deposit/depositions/*/files': 'change',
    'DELETE deposit/depositions/*/files/*': 'change',
    'POST deposit/depositions/*/actions/publish': 'publish',
    'POST deposit/depositions/*/actions/edit': 'edit',
    'POST deposit/depositions/*/actions/discard': 'discard',
    'POST deposit/depositions/*/actions/newversion': 'new version',
}
ADDRESS = re.compile(r'/api/(records|deposit/depositions)(?:/([\w-]+)(/.+)?)?')
FILE = re.compile(r'(?<=/files/)[^/]+')
BUCKET = re.compile(r'/api/files/([\w-]+)/([^/]+)')  # A file of a deposition, in the old API


def is_name(text):
    """Is it the name of a file, and not a way to another address?"""
    text = unquote(text)
    return not re.search(r'[/\\]', text) and text not in ('.', '..')


class Guard:
    """Checks each request before it is sent, and keeps what the run made.

    Args:
        token: The token of the sandbox.
        pause: The least time between two requests to the same host, in seconds.
        most: The most records that the run can publish.
        progress: Where the requests and the waits are shown.

    """

    def __init__(self, token, pause, most, progress):
        self.token, self.pause, self.most, self.progress = token, pause, most, progress
        self.next = {}  # When each host can have its next request
        self.limits = {}  # The same, as the service asks: without the pause of the script
        self.made = {}  # The API of each record of the run, by its id
        self.drafts = {}  # The drafts and the edits that are open, and why one was not deleted
        self.buckets = set()  # The ones of the depositions of the run
        self.published = []
        self.unsure = set()  # The answer of their publish was lost
        self.lost = False  # Was the answer about a new draft lost? Then its id is not known

    @contextlib.contextmanager
    def active(self):
        """Every request goes through `send()`. `requests` also sends each redirect this way."""
        original = requests.Session.send

        def send(session, request, **kwargs):
            kwargs['timeout'] = shorter(kwargs.get('timeout'))
            return self.send(request, lambda: original(session, request, **kwargs))

        # zen waits too, after a request that the service refused, and says it in its log
        shown = patch('zen.http.say_wait', self.progress.wait)
        with patch.object(requests.Session, 'send', send), shown:
            yield

    def send(self, request, send):
        host, what = _origin(request.url), (None, None, None)
        if host == SANDBOX:
            what = self.check_write(request)
        else:
            self.check_read(request)
        self.wait(host)
        try:
            response = send()
            if not response.history:  # Else it is the answer of a redirect, which is already known
                self.limits[host] = monotonic() + seconds_to_wait(response)
                self.next[host] = max(self.next[host], self.limits[host])
                self.learn(*what, response)
                if host == SANDBOX and '/api/deposit/depositions' in request.url:
                    self.learn_buckets(response)
        except Refused:  # It was a redirect
            raise
        except BaseException:  # Ctrl-C too: the service may have done the work
            self.learn(*what, None)
            raise
        return response

    # Before a request

    def check_read(self, request):
        where = f'{request.method} to {_origin(request.url)} was not sent'
        if request.method not in ('GET', 'HEAD'):
            raise Refused(f'{where}: only {SANDBOX} is written')
        parts = (request.url, dict(request.headers))
        if request.body or 'Authorization' in request.headers or any(map(self.has_token, parts)):
            raise Refused(f'{where}: a token and a body go only to {SANDBOX}')

    def has_token(self, value):
        return self.token in str(value) or self.token in unquote(str(value))

    def check_write(self, request):
        """Checks a request to the sandbox. Returns what it does, and to which record."""
        if request.headers.get('Authorization') in [f'Bearer {text}' for text in PLACEHOLDERS]:
            request.headers['Authorization'] = f'Bearer {self.token}'
        if request.method in ('GET', 'HEAD'):
            return None, None, None
        path = urlsplit(request.url).path
        where = f'{request.method} to {path} was not sent'
        upload = BUCKET.fullmatch(path)
        if request.method == 'PUT' and upload and is_name(upload[2]):
            if upload[1] not in self.buckets:
                raise Refused(f'{where}: the deposition is not of this run')
            return None, None, None
        found = ADDRESS.fullmatch(path)
        api, id, end = found.groups('') if found else ('', '', '')
        action = WRITES.get(f'{request.method} {api}{"/*" if id else ""}{FILE.sub("*", end)}')
        if action is None or not all(map(is_name, FILE.findall(end))):
            raise Refused(f'{where}: the script does not know this address')
        if id and id not in self.made:
            raise Refused(f'{where}: the record is not of this run')
        if action == 'publish' and id not in self.published:
            if len(self.published) + len(self.unsure) >= self.most:
                raise Refused(f'{where}: the run publishes at most {self.most} records')
        return action, api, id

    def wait(self, host):
        seconds = self.next.get(host, 0) - monotonic()
        if seconds > 0:
            self.progress.wait(self.limits.get(host, 0) - monotonic())
            sleep(seconds)
        self.next[host] = monotonic() + self.pause
        self.progress.request()

    # After a request

    def learn(self, action, api, id, response):
        """Keeps what a request did. Without a response, the service may have done it or not."""
        status = response.status_code if response is not None else None
        lost = status is None or status >= 500
        if action in ('discard', 'delete') and status in (404, 410):
            if id not in self.unsure:  # Else it may be published: `clean()` asks again
                self.drafts.pop(id, None)
        elif status is not None and 400 <= status < 500:
            return
        elif action in ('create', 'new version'):
            try:
                id = None if lost else new_id(action, api, response.json())
            except (ValueError, KeyError, TypeError):
                id = None
            if id is None:
                self.lost = True
            else:
                self.made[id], self.drafts[id] = api, ''
        elif action == 'edit':
            self.drafts.setdefault(id, '')
        elif action == 'publish' and lost:
            if id not in self.published:
                self.unsure.add(id)
        elif action == 'publish':
            self.learn_published(id)
        elif not lost and (action == 'delete' or action == 'discard' and id in self.published):
            self.drafts.pop(id, None)
            self.unsure.discard(id)

    def learn_published(self, id):
        self.drafts.pop(id, None)
        self.unsure.discard(id)
        if id not in self.published:
            self.published.append(id)

    def learn_buckets(self, response):
        """Keeps the buckets of the depositions of the run. An answer has one, or a list."""
        try:
            data = response.json()
        except ValueError:
            return
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and str(item.get('id')) in self.made:
                link = (item.get('links') or {}).get('bucket') or ''
                self.buckets.update(re.findall(r'/api/files/([\w-]+)$', link))

    def clean(self):
        """Deletes the drafts of the run, and discards its edits. `learn()` takes out of `drafts`
        each one that is gone. The others stay there, with the reason, for the next time."""
        for id in list(self.drafts):
            try:
                if id in self.unsure and self.is_published(id):
                    self.learn_published(id)
                else:
                    why = f'status {self.close(id).status_code}'
            except Exception as error:
                why = one_line(error)
            if id in self.drafts:
                self.drafts[id] = why

    def ask(self, method, id, end=''):
        headers = {'Authorization': f'Bearer {self.token}'}
        url = f'{SANDBOX}/api/{self.made[id]}/{id}{end}'
        return requests.request(method, url, headers=headers, timeout=60)

    def is_published(self, id):
        response = self.ask('GET', id)
        data = response.json() if response.status_code == 200 else {}
        return bool(data.get('is_published') or data.get('submitted'))

    def close(self, id):
        if self.made[id] == 'records':
            return self.ask('DELETE', id, '/draft')
        if id in self.published:
            return self.ask('POST', id, '/actions/discard')
        return self.ask('DELETE', id)


def new_id(action, api, data):
    """The id of a new draft. The old API gives a new version as a link."""
    if action == 'new version' and api != 'records':
        return re.search(r'/depositions/([^/?]+)', data['links']['latest_draft'])[1]
    return str(data['id'])


def shorter(timeout):
    """The timeout of a request, one number or two, with no more than `TIMEOUT`."""
    given = timeout if isinstance(timeout, tuple) else (timeout, timeout)
    return tuple(min(one or most, most) for one, most in zip(given, TIMEOUT, strict=True))


def seconds_to_wait(response):
    """The time that the service asks for before the next request."""

    def number(name):
        value = response.headers.get(name) or ''
        return int(value) if value.isdecimal() else None

    refused, left = response.status_code == 429, number('X-RateLimit-Remaining')
    if not refused and (left is None or left > FEW):
        return 0
    seconds, reset = number('Retry-After') if refused else None, number('X-RateLimit-Reset')
    if seconds is None and reset is not None:
        seconds = reset - time() + 1
    if seconds is None:
        seconds = LONGEST if refused else 0
    return min(max(seconds, 0), LONGEST)


# The records


def count_records(document: Document) -> int:
    """The most records that a document publishes: one for each `publish()`, or one for each part
    that was added to a collection. The turns of a loop are counted. The guard refuses more."""
    parts, total = {}, 0

    def visit(node, turns):
        nonlocal total
        if isinstance(node, ast.For):
            turns *= count_turns(node.iter)
        for child in ast.iter_child_nodes(node):
            visit(child, turns)
        if isinstance(node, ast.Assign) and 'DatasetCollection(' in ast.unparse(node.value):
            parts[ast.unparse(node.targets[0])] = 0
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name, method = ast.unparse(node.func.value), node.func.attr
            if method == 'add' and name in parts:
                parts[name] += turns
            elif method.startswith('publish'):
                total += turns * parts.get(name, 1)

    for example in document.examples:
        with contextlib.suppress(SyntaxError):  # An example that does not run
            visit(ast.parse(example.source), 1)
    return total


def count_turns(node):
    """The turns of a `for` over a range of numbers."""
    if isinstance(node, ast.Call) and ast.unparse(node.func) == 'range':
        with contextlib.suppress(ValueError, TypeError):
            return len(range(*map(ast.literal_eval, node.args)))
    return MANY


def publish_record(token):
    """Publishes the record that stands for the ids of the examples. Returns its id."""
    title, _, name = RECORDS[OWN]
    draft = Zenodo(SANDBOX, token).create_draft(quietly=True)
    draft.metadata = Metadata(**{**FIELDS, 'title': title})
    draft.update(quietly=True)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, name)  # Not the content that the examples have: they can replace it
        path.write_text('The first version of the file\n', encoding='utf-8')
        draft.upload_file(str(path), quietly=True, max_retries=3)
    return draft.publish(quietly=True).id


def replacements(own):
    """The texts of the examples that the real services do not have, and what they become."""
    return {
        **{f'{mark}{id}{mark}': f'{mark}{own}{mark}' for id in OWN_IDS for mark in '\'"'},
        f'{Zenodo.url}/api/records/123456/': f'{SANDBOX}/api/records/{own}/',
        'https://rdm.example.org': SANDBOX,
    }


# The run


@dataclass
class Result:
    ran: int = 0
    failed: int = 0
    failures: list[str] = field(default_factory=list)
    stopped: str = ''


def one_line(error):
    return ' '.join(f'{type(error).__name__}: {error}'.split())


def ask_token(ask, confirm, say):
    """Asks for a yes, and then for the token. Returns None when there is nothing to run."""
    try:
        if confirm('Go on? (yes/no) ').strip().lower() not in ('y', 'yes'):
            say('Nothing was run.')
            return None
        with warnings.catch_warnings():
            # `getpass` gives this warning before it reads a token that the screen would show
            warnings.simplefilter('error', getpass.GetPassWarning)
            token = ask(f'Token of {SANDBOX} (it is not shown): ').strip()
    except getpass.GetPassWarning:
        say('The token cannot be hidden here: use a terminal. Nothing was run.')
    except (EOFError, OSError, KeyboardInterrupt):
        say('\nNothing was run.')
    else:
        if re.fullmatch(r'[\w.~+/=-]+', token, re.ASCII):
            return token
        say('This is not a token. Nothing was run.')
    return None


def run_documents(found, guard, output):
    """Runs the documents, with a line for each one. The drafts are deleted after each one."""
    result = Result()
    try:
        try:
            guard.progress.start('the record of the script')
            replace = replacements(publish_record(guard.token))
        except Exception as error:
            result.stopped = f'The record of the script was not published. {one_line(error)}'
            if getattr(error, 'status_code', None) in (401, 403):
                result.stopped += (
                    f'\nIs it a token of {SANDBOX}, with the scopes deposit:write and '
                    + 'deposit:actions?'
                )
            return result
        for document in found:
            guard.progress.start(document.name)
            try:
                failures = run(document, contextlib.nullcontext, guard.token, replace)
            except Exception as error:  # Out of an example, as in the draft of a docstring
                failures = [f'{document.path}: {one_line(error)}']
            result.ran += 1
            result.failed += bool(failures)
            result.failures += failures
            many = f' ({len(failures)} failure{"s" if len(failures) > 1 else ""})'
            output.say(f'FAIL {document.name}{many}' if failures else f'ok {document.name}')
            guard.clean()
            if output.broken:
                result.stopped = 'The output cannot be written.'
                break
    except KeyboardInterrupt:
        result.stopped = 'The run was stopped before its end.'
    return result


def last_clean(guard, stopped, say):
    """Each draft is tried again, also the one of a stopped document. Ctrl-C ends it."""
    with contextlib.suppress(KeyboardInterrupt):
        if stopped and guard.drafts:
            say('\nStopped. The drafts are being deleted: wait a little.')
        if guard.drafts:
            guard.progress.start('deleting the drafts')
        guard.clean()
        guard.clean()


@contextlib.contextmanager
def stop_signals():
    """SIGTERM and SIGHUP stop the run as Ctrl-C does, one time. A closed terminal can send SIGHUP
    twice: after the first, and after a call of the function that this gives, they are ignored."""
    before = {}

    def ignore():
        for number in before:
            signal.signal(number, signal.SIG_IGN)

    def stop(number, frame):
        ignore()
        raise KeyboardInterrupt

    for name in ('SIGTERM', 'SIGHUP'):
        # SIGHUP is not in Windows. Only the main thread takes a handler
        with contextlib.suppress(AttributeError, ValueError):
            number = getattr(signal, name)
            if signal.getsignal(number) != signal.SIG_IGN:  # As `nohup` does
                before[number] = signal.signal(number, stop)
    try:
        yield ignore
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def report(result, guard, say):
    say(f'\n{date.today().isoformat()}, zen {zen.__version__}, Python {platform.python_version()}')
    say(f'documents: {result.ran} ran, {result.failed} failed')
    if result.stopped:
        say(result.stopped)
    for failure in result.failures:
        say(f'    {failure}')
    say(f'published, they stay: {", ".join(guard.published) or "none"}')
    if guard.lost:
        say('The answer to a new draft was lost, and the draft may be there.')
        say(f'Look at {SANDBOX}/me/uploads')
    for id in sorted(guard.unsure):
        say(f'It may be published, its answer was lost: {SANDBOX}/uploads/{id}')
    drafts = {id: why for id, why in guard.drafts.items() if id not in guard.unsure}
    if drafts:
        say('These drafts or edits may still be open. Delete them on the website:')
    for id, why in drafts.items():
        say(f'    {SANDBOX}/uploads/{id} ({why or "not tried"})')


def main(ask=getpass.getpass, confirm=input, out=None, read=documents, pause=PAUSE):
    """Runs the examples. See `tests/test_live.py` for what it takes, shows and returns."""
    output = Output(out)
    say = output.say
    every = [document for kind in KINDS for document in read(kind)]
    found = [document for document in every if document.path != LEFT_OUT]
    most = 1 + sum(map(count_records, found))
    say(f'This runs the examples of zen on {SANDBOX}, in about 20 minutes.')
    say(f'They publish at most {most} records there, which cannot be deleted.')
    say('The drafts that they make are deleted.')
    if len(found) < len(every):
        say(f'{LEFT_OUT} is left out: it makes too many records.')
    if output.broken:  # Nobody read it
        return 2

    token = ask_token(ask, confirm, say)
    if token is None:
        return 2
    output.hide(token)
    say('Running. The first result takes about 5 minutes, and an answer can take 2.')
    guard = Guard(token, pause, most, Progress(output))
    # NETRC: `requests` takes no password from the files of the user
    environment = patch.dict(os.environ, {'NETRC': os.devnull})
    with stop_signals() as ignore_signals:
        with guard.active(), environment, warnings.catch_warnings():
            warnings.simplefilter('ignore')
            result = run_documents(found, guard, output)
            ignore_signals()
            last_clean(guard, result.stopped, say)
        report(result, guard, say)
    return 1 if result.failed or result.stopped or output.broken else 0


if __name__ == '__main__':
    sys.exit(main())
