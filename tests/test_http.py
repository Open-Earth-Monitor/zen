import contextlib
import gzip
import hashlib
import inspect
import io
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import requests

import zen
import zen.http
import zen.utils
from tests.test_deposition import FIELDS, DepositTest
from tests.test_draft import ServiceTest
from tests.test_management import RecordTest
from zen import InvenioRDMError
from zen.api import APIResponseError
from zen.dataset import LocalFiles
from zen.errors import is_transient

DEFAULT_TEXT = 'The service limits the requests. Try again later: what was sent stays there.'


def waits(mock):
    return [call.args[0] for call in mock.call_args_list]


def in_time(test, function, seconds=4):
    """Runs the function in a thread. A call that does not end in time fails the test."""
    result = {}

    def run():
        try:
            result['value'] = function()
        except BaseException as error:  # It is raised again in the thread of the test
            result['error'] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        test.fail(f'The call did not end in {seconds} s.')
    if 'error' in result:
        raise result['error']
    return result.get('value')


@contextlib.contextmanager
def bars_of_upload():
    """The progress bars that the uploads make, in a list."""
    bars, real = [], zen.utils.tqdm

    def make(*args, **kwargs):
        bars.append(real(*args, **kwargs))
        return bars[-1]

    with patch('zen.utils.tqdm', make):
        yield bars


class Readable:
    """A body that has `read()` and no `__next__`."""

    def __init__(self):
        self.parts = [b'abc']

    def read(self, size=-1):
        return self.parts.pop() if self.parts else b''


class LimitTest(ServiceTest):
    """The service refuses with 429; zen has to wait the time that the service tells."""

    def done(self, method, end=''):
        """The requests that the service did, not the ones that it refused."""
        return [r for r in self.service.sent(method, end) if not r['limited']]

    def refused(self):
        return [r for r in self.service.requests if r['limited']]


class TestWaitTime(LimitTest):
    def setUp(self):
        super().setUp()
        self.id = self.draft().id

    def wait(self, **headers):
        self.service.limit(method='GET', headers=headers)
        self.zen.get_draft(self.id)
        (seconds,) = waits(self.http_sleep)
        return seconds

    def test_it_is_the_retry_after(self):
        self.assertEqual(self.wait(**{'Retry-After': '7'}), 7)

    def test_the_retry_after_wins_over_the_reset(self):
        headers = {'Retry-After': '7', 'X-RateLimit-Reset': int(time.time()) + 500}
        self.assertEqual(self.wait(**headers), 7)

    def test_it_is_the_reset_minus_the_present_time_plus_one(self):
        seconds = self.wait(**{'X-RateLimit-Reset': int(time.time()) + 100})
        self.assertTrue(100 <= seconds <= 102, seconds)

    def test_a_reset_that_is_not_a_finite_number_gives_60_seconds(self):
        for value in ('inf', '1e400', 'nan'):
            with self.subTest(reset=value):
                self.http_sleep.reset_mock()
                self.assertEqual(self.wait(**{'X-RateLimit-Reset': value}), 60)

    def test_it_is_60_seconds_without_headers(self):
        self.assertEqual(self.wait(), 60)

    def test_a_retry_after_that_is_a_date_is_not_used(self):
        date = 'Wed, 21 Oct 2037 07:28:00 GMT'
        self.assertEqual(self.wait(**{'Retry-After': date}), 60)

    def test_a_retry_after_that_is_a_date_leaves_the_reset(self):
        headers = {'Retry-After': 'Wed, 21 Oct 2037 07:28:00 GMT'}
        headers['X-RateLimit-Reset'] = int(time.time()) + 30
        self.assertTrue(30 <= self.wait(**headers) <= 32)

    def test_a_reset_in_the_past_waits_one_second(self):
        self.assertEqual(self.wait(**{'X-RateLimit-Reset': int(time.time()) - 500}), 1)

    def test_it_is_never_less_than_one_second(self):
        self.assertEqual(self.wait(**{'Retry-After': '0'}), 1)

    def test_a_200_with_a_retry_after_does_not_wait(self):
        self.service.extra_headers = {
            'Retry-After': '30',
            'X-RateLimit-Limit': '60',
            'X-RateLimit-Remaining': '0',
            'X-RateLimit-Reset': int(time.time()) + 30,
        }
        with self.assertNoLogs('zen', 'WARNING'):
            self.assertEqual(self.zen.get_draft(self.id).id, self.id)
        self.http_sleep.assert_not_called()

    def test_another_status_does_not_wait(self):
        self.service.extra_headers = {'Retry-After': '30'}
        self.service.failures = [('POST', '/records', 503)]
        with self.assertRaises(InvenioRDMError) as caught:
            self.draft()
        self.assertEqual(caught.exception.status_code, 503)
        self.http_sleep.assert_not_called()


class TestLog(LimitTest):
    def test_a_wait_in_seconds_is_said_in_the_log(self):
        self.service.limit(headers={'Retry-After': '42'})
        with self.assertLogs('zen', 'WARNING') as logs:
            self.draft()
        self.assertEqual(
            logs.output, ['WARNING:zen:The service limits the requests: waiting 42 s.']
        )

    def test_a_wait_of_119_seconds_is_still_in_seconds(self):
        self.service.limit(headers={'Retry-After': '119'})
        with self.assertLogs('zen', 'WARNING') as logs:
            self.draft()
        self.assertIn('waiting 119 s.', logs.output[0])

    def test_a_wait_from_120_seconds_is_in_minutes(self):
        for seconds, text in ((120, 'waiting 2 min.'), (2100, 'waiting 35 min.')):
            with self.subTest(seconds=seconds):
                self.service.limit(headers={'Retry-After': str(seconds)})
                with self.assertLogs('zen', 'WARNING') as logs:
                    self.draft()
                self.assertEqual(
                    logs.output, [f'WARNING:zen:The service limits the requests: {text}']
                )

    def test_a_wait_of_121_seconds_is_said_as_3_minutes(self):
        self.service.limit(headers={'Retry-After': '121'})
        with self.assertLogs('zen', 'WARNING') as logs:
            self.draft()
        self.assertIn('waiting 3 min.', logs.output[0])

    def test_the_refused_answer_is_closed_before_the_wait(self):
        order, close = [], requests.Response.close

        def closing(response):
            order.append('close')
            return close(response)

        self.http_sleep.side_effect = lambda seconds: order.append('sleep')
        self.service.limit(headers={'Retry-After': '3'})
        with patch.object(requests.Response, 'close', closing):
            self.draft()
        self.assertIn('close', order)
        self.assertLess(order.index('close'), order.index('sleep'))

    def test_it_is_said_also_with_quietly(self):
        self.service.limit(headers={'Retry-After': '5'})
        with self.assertLogs('zen', 'WARNING') as logs:
            self.zen.create_draft(quietly=True)
        self.assertIn('waiting 5 s.', logs.output[0])

    def test_each_wait_has_its_message_before_it(self):
        seen = []
        self.service.limit(times=2, headers={'Retry-After': '3'})
        with self.assertLogs('zen', 'WARNING') as logs:
            self.http_sleep.side_effect = lambda seconds: seen.append(len(logs.output))
            self.draft()
        self.assertEqual(seen, [1, 2])


class TestGivesUp(LimitTest):
    def test_five_waits_and_then_the_error_with_its_text(self):
        self.service.limit(times=9, method='POST', end='/records', headers={'Retry-After': '2'})
        with self.assertRaises(InvenioRDMError) as caught:
            self.draft()
        self.assertEqual(waits(self.http_sleep), [2] * 5)
        self.assertEqual(len(self.refused()), 6)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.description, DEFAULT_TEXT)
        self.assertIn(DEFAULT_TEXT, str(caught.exception))
        self.assertEqual(len(self.service.records), 0)

    def test_the_message_of_the_service_wins(self):
        self.service.limit(times=9, message='Rate limit exceeded.', headers={'Retry-After': '1'})
        with self.assertRaises(InvenioRDMError) as caught:
            self.draft()
        self.assertEqual(caught.exception.description, 'Rate limit exceeded.')
        self.assertNotIn('Try again later', str(caught.exception))

    def test_a_wait_of_3700_seconds_is_done(self):
        self.service.limit(headers={'Retry-After': '3700'})
        self.draft()
        self.assertEqual(waits(self.http_sleep), [3700])

    def test_a_wait_that_is_too_long_gives_the_error_at_once(self):
        self.service.limit(headers={'Retry-After': '3701'})
        with self.assertRaises(InvenioRDMError) as caught:
            self.draft()
        self.http_sleep.assert_not_called()
        self.assertEqual(len(self.service.sent('POST', '/records')), 1)
        self.assertEqual(caught.exception.description, DEFAULT_TEXT)

    def test_a_reset_that_is_too_far_gives_the_error_at_once(self):
        self.service.limit(headers={'X-RateLimit-Reset': int(time.time()) + 7200})
        with self.assertRaises(InvenioRDMError):
            self.draft()
        self.http_sleep.assert_not_called()

    def test_a_read_does_not_multiply_the_waits(self):
        id = self.draft().id
        self.service.requests.clear()
        self.service.limit(times=20, method='GET', headers={'Retry-After': '1'})
        with self.assertRaises(InvenioRDMError) as caught:
            self.zen.get_draft(id)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(waits(self.http_sleep), [1] * 5)
        self.assertEqual(len(self.service.sent('GET')), 6)
        self.read_sleep.assert_not_called()

    def test_the_other_failures_of_a_read_keep_their_waits(self):
        id = self.draft().id
        self.service.failures = [('GET', f'/records/{id}/draft', 503)] * 2
        self.zen.get_draft(id)
        self.assertEqual(waits(self.read_sleep), [1, 2])
        self.http_sleep.assert_not_called()


class TestWritesGoThrough(LimitTest):
    """A write that the limit refused was not done: it is sent again once, after the wait."""

    def setUp(self):
        super().setUp()
        self.limits = {'Retry-After': '3'}

    def test_a_read(self):
        id = self.draft().id
        self.service.limit(method='GET', headers=self.limits)
        self.assertEqual(self.zen.get_draft(id).id, id)
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(len(self.done('GET', f'/records/{id}/draft')), 1)

    def test_a_list(self):
        self.draft()
        self.service.limit(method='GET', end='/user/records', headers=self.limits)
        self.assertEqual(len(self.zen.list_drafts()['hits']['hits']), 1)
        self.assertEqual(waits(self.http_sleep), [3])

    def test_create_draft(self):
        self.service.limit(method='POST', end='/records', headers=self.limits)
        draft = self.draft()
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(list(self.service.records), [draft.id])
        self.assertEqual(len(self.done('POST', '/records')), 1)

    def test_update(self):
        draft = self.fill()
        self.service.limit(method='PUT', headers=self.limits)
        draft.update(quietly=True)
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(len(self.done('PUT')), 1)
        self.assertEqual(self.service.records[draft.id]['metadata']['title'], 'A title')

    def test_publish(self):
        draft = self.ready()
        self.service.limit(method='POST', end='/actions/publish', headers=self.limits)
        draft.publish(quietly=True)
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(len(self.done('POST', '/actions/publish')), 1)
        self.assertTrue(self.service.records[draft.id]['is_published'])

    def test_delete(self):
        draft = self.draft()
        self.service.limit(method='DELETE', headers=self.limits)
        draft.delete(quietly=True)
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(self.service.records, {})

    def test_an_upload(self):
        draft = self.draft()
        content = os.urandom(3 * 1024 * 1024 + 5)
        path = self.path('data.zip', content)
        self.service.limit(method='PUT', end='/content', headers=self.limits)
        file = in_time(self, lambda: draft.upload_file(path, quietly=True))
        self.assertEqual(waits(self.http_sleep), [3])
        self.sleep.assert_not_called()  # upload_file had no failure to try again
        self.assertEqual(len(self.done('PUT', '/content')), 1)
        self.assertEqual((file.status, file.size), ('completed', len(content)))
        self.assertEqual(file.checksum, f'md5:{hashlib.md5(content).hexdigest()}')
        stored = self.service.files[draft.id]['data.zip'][1]
        self.assertEqual(stored[0], hashlib.md5(content).hexdigest())
        self.assertEqual(stored[1], len(content))

    def test_an_upload_refused_in_each_step(self):
        draft = self.draft()
        path = self.path('data.zip', b'some content')
        for end in ('/files', '/content', '/commit'):
            self.service.limit(end=end, headers=self.limits)
        file = in_time(self, lambda: draft.upload_file(path, quietly=True))
        self.assertEqual(waits(self.http_sleep), [3, 3, 3])
        self.assertEqual(file.status, 'completed')
        self.assertEqual(draft.files.keys(), ['data.zip'])

    def test_the_progress_bar_starts_again_and_does_not_pass_100_percent(self):
        draft = self.draft()
        content = os.urandom(2 * 1024 * 1024 + 3)
        path = self.path('data.zip', content)
        bars, real = [], zen.utils.tqdm

        def make(*args, **kwargs):
            bars.append(real(*args, **kwargs))
            return bars[-1]

        self.service.limit(times=2, method='PUT', end='/content', headers=self.limits)
        with patch('zen.utils.tqdm', make):
            in_time(self, lambda: draft.upload_file(path, quietly=False))
        self.assertEqual(waits(self.http_sleep), [3, 3])
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0].n, len(content))
        self.assertEqual(bars[0].total, len(content))

    def test_a_json_body_is_sent_again_as_it_is(self):
        self.service.limit(times=2, method='POST', end='/records', headers=self.limits)
        self.draft()
        bodies = [r['json'] for r in self.service.sent('POST', '/records')]
        self.assertEqual(len(bodies), 3)
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[1], bodies[2])

    def test_a_download_by_url(self):
        self.service.public['c.txt'] = b'remote content'
        self.service.limit(method='GET', end='/public/c.txt', headers=self.limits)
        path = zen.utils.download_file(self.service.url + '/public/c.txt', self.path('copy.txt'))
        self.assertEqual(waits(self.http_sleep), [3])
        with open(path, 'rb') as file:
            self.assertEqual(file.read(), b'remote content')

    def test_the_headers_of_a_url(self):
        self.service.public['c.txt'] = b'remote content'
        self.service.limit(method='HEAD', end='/public/c.txt', headers=self.limits)
        headers = zen.http.read_headers(self.service.url + '/public/c.txt')
        self.assertEqual(waits(self.http_sleep), [3])
        self.assertEqual(headers['Content-Length'], '14')

    def test_a_download_gives_the_error_after_five_waits(self):
        self.service.public['c.txt'] = b'remote content'
        self.service.limit(times=9, end='/public/c.txt', headers=self.limits)
        with self.assertRaises(Exception) as caught:
            zen.utils.download_file(self.service.url + '/public/c.txt', self.path('copy.txt'))
        self.assertEqual(caught.exception.response.status_code, 429)
        self.assertEqual(waits(self.http_sleep), [3] * 5)


class TestSync(RecordTest):
    def test_a_sync_that_meets_the_limit_in_several_places_ends_with_all_the_files(self):
        names = [f'lc_{year}.tif' for year in range(2000, 2005)]
        for name in names:
            self.path(name, f'content of {name}'.encode())
        headers = {'Retry-After': '2'}
        self.service.limit(method='POST', end='/records', headers=headers)
        self.service.limit(method='PUT', end='/draft', headers=headers)
        self.service.limit(times=2, method='POST', end='/files', headers=headers)
        self.service.limit(times=3, method='PUT', end='/content', headers=headers)
        self.service.limit(times=2, method='POST', end='/commit', headers=headers)
        record = self.record(files=self.files(range(2000, 2005)))
        in_time(self, lambda: record.sync(self.zen, quietly=True))
        (id,) = self.service.records
        self.assertEqual(sorted(self.service.files[id]), names)
        self.assertEqual(len(waits(self.http_sleep)), 9)
        for name in names:
            _, (md5, size, _content) = self.service.files[id][name]
            self.assertEqual(md5, hashlib.md5(f'content of {name}'.encode()).hexdigest())
        creates = [r for r in self.service.sent('POST', '/records') if not r['limited']]
        self.assertEqual(len(creates), 1)
        self.assertEqual(len(self.service.sent('PUT', '/content')), 8)
        self.assertEqual(len([r for r in self.service.sent('PUT', '/content') if r['limited']]), 3)


class TestOldApi(DepositTest):
    def setUp(self):
        super().setUp()
        self.limits = {'Retry-After': '4'}

    def test_a_list(self):
        self.service.limit(method='GET', end='/depositions', headers=self.limits)
        self.assertEqual(list(self.zen.depositions.list()), [])
        self.assertEqual(waits(self.http_sleep), [4])

    def test_a_create(self):
        self.service.limit(method='POST', end='/depositions', headers=self.limits)
        self.create()
        self.assertEqual(waits(self.http_sleep), [4])
        self.assertEqual(len(self.service.depositions), 1)

    def test_an_upload_to_a_bucket(self):
        ds = self.dataset('a.txt')
        self.service.limit(method='PUT', end='a.txt', headers=self.limits)
        in_time(self, lambda: ds.upload(progress=False))
        self.assertEqual(waits(self.http_sleep), [4])
        self.sleep.assert_not_called()  # the old retry of the dataset did not run
        self.assertEqual(self.service.depositions[1]['contents'], {'a.txt': b'content of a.txt'})
        self.assertEqual(len([r for r in self.service.sent('PUT') if not r['limited']]), 1)

    def test_the_error_after_five_waits_has_its_text(self):
        self.service.limit(times=9, method='POST', end='/depositions', headers=self.limits)
        with self.assertRaises(APIResponseError) as caught:
            self.create()
        self.assertEqual(waits(self.http_sleep), [4] * 5)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.description, DEFAULT_TEXT)

    def test_the_message_of_the_service_wins(self):
        self.service.limit(times=9, message='Rate limit exceeded.', headers={'Retry-After': '1'})
        with self.assertRaises(APIResponseError) as caught:
            self.zen.depositions.list()
        self.assertEqual(caught.exception.description, 'Rate limit exceeded.')

    def test_a_wait_that_is_too_long_gives_the_error_at_once(self):
        self.service.limit(headers={'Retry-After': '3701'})
        with self.assertRaises(APIResponseError):
            self.zen.depositions.list()
        self.http_sleep.assert_not_called()
        self.assertEqual(len(self.service.requests), 1)

    def change_during_the_wait(self, new):
        self.http_sleep.side_effect = lambda seconds: self.write('a.txt', new)
        self.service.limit(method='PUT', end='a.txt', headers=self.limits)

    def test_a_file_that_changes_during_the_wait_is_sent_whole(self):
        for size in (1500, 500):
            with self.subTest(size=size):
                self.write('a.txt', 'x' * 1000)
                ds = self.dataset('a.txt')
                self.change_during_the_wait('y' * size)
                in_time(self, lambda ds=ds: ds.upload(progress=False, force=True))
                stored = self.service.depositions[1]['contents']
                self.assertEqual(stored, {'a.txt': b'y' * size})

    def test_create_deposition_file_with_a_file_that_changes_during_the_wait(self):
        dep = self.create()
        for size in (1500, 500):
            with self.subTest(size=size):
                self.write('a.txt', 'x' * 1000)
                self.change_during_the_wait('y' * size)
                with bars_of_upload() as bars:
                    in_time(self, lambda: self.zen.api.create_deposition_file(dep.id, 'a.txt'))
                self.assertEqual(self.service.depositions[dep.id]['contents']['a.txt'], b'y' * size)
                self.assertEqual((bars[-1].total, bars[-1].n), (size, size))

    def test_after_the_waits_the_dataset_does_not_try_again(self):
        ds = self.dataset('a.txt')
        self.service.limit(times=30, method='PUT', end='a.txt', headers={'Retry-After': '1'})
        with self.assertRaises(APIResponseError) as caught:
            in_time(self, lambda: ds.upload(progress=False))
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(waits(self.http_sleep), [1] * 5)
        self.sleep.assert_not_called()  # time.sleep: the retries of the dataset

    def test_a_wait_that_is_too_long_does_not_make_the_dataset_try_again(self):
        ds = self.dataset('a.txt')
        self.service.limit(times=30, method='PUT', end='a.txt', headers={'Retry-After': '3701'})
        with self.assertRaises(APIResponseError):
            in_time(self, lambda: ds.upload(progress=False))
        self.http_sleep.assert_not_called()
        self.sleep.assert_not_called()
        self.assertEqual(len(self.service.sent('PUT', 'a.txt')), 1)

    def dataset(self, *names):
        ds = LocalFiles(list(names), dataset_path='ds.json')
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        return ds.save()


class TestBodyIsSentOnce(LimitTest):
    """A body that was read cannot be sent again: the 429 is raised at once."""

    def setUp(self):
        super().setUp()
        id = self.service._new_deposition({})
        self.url = f'{self.service.url}/api/files/{id}/x.txt'
        self.file = self.path('up.txt', b'some content')

    def send(self, method, body):
        call = self.zen.http_post if method == 'POST' else self.zen.http_put
        return in_time(self, lambda: call(self.url, timeout=2, **body))

    def test_the_body_is_not_sent_again(self):
        opened = []

        def open_file():
            opened.append(open(self.file, 'rb'))
            return opened[-1]

        cases = (
            ('POST', lambda: {'files': {'file': open_file()}}),
            ('PUT', lambda: {'data': open_file()}),
            ('PUT', lambda: {'data': (part for part in (b'a', b'b'))}),
            ('PUT', lambda: {'data': Readable()}),
        )
        self.addCleanup(lambda: [file.close() for file in opened])
        for number, (method, body) in enumerate(cases):
            with self.subTest(case=number):
                self.http_sleep.reset_mock()
                self.service.requests.clear()
                self.service.limits.clear()
                self.service.limit(end='x.txt', headers={'Retry-After': '3'})
                with self.assertRaises(InvenioRDMError) as caught:
                    self.send(method, body())
                self.assertEqual(caught.exception.status_code, 429)
                self.http_sleep.assert_not_called()
                self.assertEqual(len(self.service.sent(method, 'x.txt')), 1)


class TestNoTryAfterTheWaits(LimitTest):
    def test_is_transient_is_false_for_a_429(self):
        def error(status):
            response = Mock(status_code=status)
            response.json.side_effect = ValueError
            return InvenioRDMError(response)

        self.assertFalse(is_transient(error(429)))
        self.assertTrue(is_transient(error(503)))
        self.assertTrue(is_transient(error(408)))

    def test_upload_file_raises_the_429_at_once(self):
        draft = self.draft()
        path = self.path('data.zip', b'some content')
        self.service.limit(times=40, method='PUT', end='/content', headers={'Retry-After': '1'})
        with self.assertRaises(InvenioRDMError) as caught:
            in_time(self, lambda: draft.upload_file(path, quietly=True))
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(waits(self.http_sleep), [1] * 5)
        self.sleep.assert_not_called()  # upload_file did not wait on its own
        self.assertNotIn('proxy', str(caught.exception))
        self.assertEqual(len(self.service.sent('PUT', '/content')), 6)

    def test_upload_file_raises_a_wait_that_is_too_long_at_once(self):
        draft = self.draft()
        path = self.path('data.zip', b'some content')
        self.service.limit(times=40, method='PUT', end='/content', headers={'Retry-After': '3701'})
        with self.assertRaises(InvenioRDMError) as caught:
            in_time(self, lambda: draft.upload_file(path, quietly=True))
        self.assertEqual(caught.exception.status_code, 429)
        self.http_sleep.assert_not_called()
        self.sleep.assert_not_called()
        self.assertEqual(len(self.service.sent('PUT', '/content')), 1)


class TestFileThatChanges(LimitTest):
    def upload_changing(self, size):
        draft = self.draft()
        name = f'd{size}.bin'
        path = self.path(name, os.urandom(1000))
        new = os.urandom(size)
        self.http_sleep.side_effect = lambda seconds: self.path(name, new)
        self.service.limit(method='PUT', end='/content', headers={'Retry-After': '3'})
        with bars_of_upload() as bars:
            in_time(self, lambda: draft.upload_file(path, quietly=False))
        file = self.zen.get_draft(draft.id).files[name]
        self.assertEqual(file.size, size)
        self.assertEqual(file.checksum, f'md5:{hashlib.md5(new).hexdigest()}')
        self.assertEqual((bars[-1].total, bars[-1].n), (size, size))

    def test_a_file_that_changes_during_the_wait_ends_in_the_draft(self):
        for size in (1500, 500):
            with self.subTest(size=size):
                self.upload_changing(size)


class TestGuards(LimitTest):
    """What the code of send() and its readers has to keep."""

    def test_read_chunks_asks_with_stream(self):
        self.service.public['c.txt'] = b'remote content'
        with patch('zen.http.requests.request', wraps=requests.request) as request:
            chunks = zen.http.read_chunks(self.service.url + '/public/c.txt')
        self.assertIs(request.call_args.kwargs.get('stream'), True)
        self.assertEqual(b''.join(chunks), b'remote content')

    def test_an_upload_that_is_sent_again_starts_at_the_file_start_and_does_not_hang(self):
        draft = self.draft()
        content = os.urandom(2 * 1024 * 1024 + 7)
        path = self.path('data.zip', content)
        self.service.limit(method='PUT', end='/content', headers={'Retry-After': '3'})
        file = in_time(self, lambda: draft.upload_file(path, quietly=True))
        self.assertEqual(file.size, len(content))
        self.assertEqual(file.checksum, f'md5:{hashlib.md5(content).hexdigest()}')


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *args):
        pass

    def answer(self):
        server = self.server
        server.seen.append(
            {'method': self.command, 'path': self.path, 'headers': dict(self.headers)}
        )
        route = server.routes.get(self.path.split('?')[0], {'status': 404})
        status = route.get('head_status', route.get('status', 200))
        if self.command != 'HEAD':
            status = route.get('status', 200)
        self.send_response(status)
        for name, value in route.get('headers', {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(route.get('body', b''))

    do_GET = do_HEAD = answer


class LocalServer:
    """A small server on this machine, for answers that the fake service does not give.

    `routes` maps a path to a dict with `status`, `head_status`, `headers` and `body`.
    """

    def __init__(self, routes):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self.server.routes, self.server.seen = routes, []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    @property
    def seen(self):
        return self.server.seen

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class LocalTest(unittest.TestCase):
    def serve(self, routes):
        server = LocalServer(routes)
        self.addCleanup(server.close)
        return server


def cut_route(sent=40, declared=100):
    return {'headers': {'Content-Length': str(declared)}, 'body': b'x' * sent}


class TestContentChunks(LocalTest):
    def stream(self, url):
        return requests.get(url, stream=True, timeout=5)

    def test_a_complete_content_is_given_in_pieces(self):
        server = self.serve({'/ok': {'headers': {'Content-Length': '10'}, 'body': b'0123456789'}})
        pieces = list(zen.http.content_chunks(self.stream(server.url + '/ok'), 4))
        self.assertEqual(b''.join(pieces), b'0123456789')
        self.assertTrue(all(len(piece) <= 4 for piece in pieces))

    def test_the_piece_is_the_option_by_default(self):
        chunk_size = inspect.signature(zen.http.content_chunks).parameters['chunk_size']
        self.assertIsNone(chunk_size.default)

    def test_a_cut_content_raises_an_error_of_a_connection(self):
        server = self.serve({'/cut': cut_route()})
        with self.assertRaises(zen.http.connection_errors):
            list(zen.http.content_chunks(self.stream(server.url + '/cut')))

    def test_a_stream_that_ends_early_with_no_error_raises_an_error_of_a_connection(self):
        response = requests.Response()
        response.status_code = 200
        response.headers['Content-Length'] = '10'
        response.raw = io.BytesIO(b'abcd')
        with self.assertRaises(zen.http.connection_errors) as caught:
            list(zen.http.content_chunks(response, 2))
        self.assertTrue(is_transient(caught.exception))

    def test_a_stream_with_all_its_bytes_gives_no_error(self):
        response = requests.Response()
        response.status_code = 200
        response.headers['Content-Length'] = '4'
        response.raw = io.BytesIO(b'abcd')
        self.assertEqual(b''.join(zen.http.content_chunks(response, 2)), b'abcd')

    def test_a_content_without_a_length_is_not_checked(self):
        server = self.serve({'/free': {'body': b'some content'}})
        content = b''.join(zen.http.content_chunks(self.stream(server.url + '/free')))
        self.assertEqual(content, b'some content')

    def test_a_gzip_content_with_its_length_gives_no_error(self):
        body = gzip.compress(b'some content ' * 100)
        route = {'headers': {'Content-Length': str(len(body)), 'Content-Encoding': 'gzip'}}
        server = self.serve({'/gz': {**route, 'body': body}})
        content = b''.join(zen.http.content_chunks(self.stream(server.url + '/gz')))
        self.assertEqual(content, b'some content ' * 100)

    def test_the_response_is_closed_at_the_end_and_after_an_error(self):
        for length, ok in ((4, True), (10, False)):
            with self.subTest(length=length):
                response = requests.Response()
                response.status_code = 200
                response.headers['Content-Length'] = str(length)
                response.raw = io.BytesIO(b'abcd')
                response.close = Mock()
                if ok:
                    list(zen.http.content_chunks(response))
                else:
                    with self.assertRaises(zen.http.connection_errors):
                        list(zen.http.content_chunks(response))
                response.close.assert_called()

    def test_read_chunks_gives_the_error_of_a_cut_content(self):
        server = self.serve({'/cut': cut_route()})
        with self.assertRaises(zen.http.connection_errors):
            list(zen.http.read_chunks(server.url + '/cut'))


class TestIdentityEncoding(LimitTest):
    def asked(self, method):
        return [r['headers'].get('Accept-Encoding') for r in self.service.sent(method, 'c.txt')]

    def test_the_headers_are_asked_without_encoding(self):
        self.service.public['c.txt'] = b'remote content'
        zen.http.read_headers(self.service.url + '/public/c.txt')
        self.assertEqual(self.asked('HEAD'), ['identity'])

    def test_the_content_is_asked_without_encoding(self):
        self.service.public['c.txt'] = b'remote content'
        b''.join(zen.http.read_chunks(self.service.url + '/public/c.txt'))
        self.assertEqual(self.asked('GET'), ['identity'])


class TestEncodedAnswer(LocalTest):
    """A server that answers with gzip although it was asked for the bytes as they are."""

    def setUp(self):
        self.packed = gzip.compress(b'inner content')
        route = {'headers': {'Content-Encoding': 'gzip', 'Content-Length': str(len(self.packed))}}
        route['body'] = self.packed
        self.server = self.serve(
            {
                path: route
                for path in (
                    '/data.gz',
                    '/data.tgz',
                    '/data.txt',
                    '/api/records/1/files/a.tgz/content',
                    '/api/records/1/files/b.txt/content',
                    '/api/records/1/files/c.GZ/content',
                )
            }
        )

    def read(self, path):
        return b''.join(zen.http.read_chunks(self.server.url + path))

    def test_a_gz_or_tgz_name_keeps_the_bytes(self):
        for path in ('/data.gz', '/data.tgz', '/api/records/1/files/a.tgz/content'):
            with self.subTest(path=path):
                self.assertEqual(self.read(path), self.packed)

    def test_a_gz_name_with_a_query_keeps_the_bytes(self):
        self.assertEqual(self.read('/data.gz?download=1'), self.packed)

    def test_another_name_is_unpacked(self):
        for path in ('/data.txt', '/api/records/1/files/b.txt/content'):
            with self.subTest(path=path):
                self.assertEqual(self.read(path), b'inner content')


class TestRedirects(LimitTest):
    def test_read_headers_follows_a_redirect_to_the_file(self):
        self.service.public['c.txt'] = b'remote content'
        headers = zen.http.read_headers(self.service.url + '/redirect/c.txt')
        self.assertEqual(headers['Content-Length'], '14')
        self.assertEqual(headers['Last-Modified'], 'Tue, 02 Jan 2024 03:04:05 GMT')
        self.assertNotIn('Location', headers)
        self.assertEqual(len(self.service.sent('HEAD', '/public/c.txt')), 1)

    def test_a_last_address_that_refuses_head_gives_an_empty_dict(self):
        headers = zen.http.read_headers(self.service.url + '/redirect/missing.txt')
        self.assertEqual(dict(headers), {})
        self.assertEqual(len(self.service.sent('HEAD', '/public/missing.txt')), 1)

    def test_a_status_of_400_or_above_without_a_redirect_raises(self):
        with self.assertRaises(requests.HTTPError):
            zen.http.read_headers(self.service.url + '/public/missing.txt')


class TestRedirectToAServerWithoutHead(LocalTest):
    def test_a_405_after_a_redirect_gives_an_empty_dict(self):
        server = self.serve(
            {
                '/go': {'status': 302, 'headers': {'Location': '/nohead', 'Content-Length': '0'}},
                '/nohead': {'status': 200, 'head_status': 405, 'body': b'x'},
            }
        )
        self.assertEqual(dict(zen.http.read_headers(server.url + '/go')), {})

    def test_a_405_without_a_redirect_raises(self):
        server = self.serve({'/nohead': {'status': 200, 'head_status': 405, 'body': b'x'}})
        with self.assertRaises(requests.HTTPError):
            zen.http.read_headers(server.url + '/nohead')

    def test_a_redirect_that_works_gives_the_headers_of_the_last_address(self):
        server = self.serve(
            {
                '/go': {'status': 302, 'headers': {'Location': '/file', 'Content-Length': '0'}},
                '/file': {'headers': {'Content-Length': '5', 'X-Last': 'yes'}, 'body': b'abcde'},
            }
        )
        headers = zen.http.read_headers(server.url + '/go')
        self.assertEqual((headers['Content-Length'], headers['X-Last']), ('5', 'yes'))


class TestRefusedEncoding(unittest.TestCase):
    def test_a_server_that_refuses_plain_bytes_is_asked_again_with_no_header(self):
        asked = []

        def answer(method, url, **kwargs):
            asked.append((method, (kwargs.get('headers') or {}).get('Accept-Encoding')))
            response = requests.Response()
            response.status_code = 406 if asked[-1][1] == 'identity' else 200
            response.url, response.raw = url, io.BytesIO(b'content')
            return response

        with patch('zen.http.requests.request', answer):
            zen.http.read_headers('http://x/a.tif')
            self.assertEqual(b''.join(zen.http.read_chunks('http://x/a.tif')), b'content')
            self.assertEqual(
                zen.http.send('GET', 'http://x/a', headers={'A': 'b'}).status_code, 200
            )
        self.assertEqual(
            asked,
            [
                ('HEAD', 'identity'),
                ('HEAD', None),
                ('GET', 'identity'),
                ('GET', None),
                ('GET', None),
            ],
        )

    def test_another_406_is_given_as_it_is(self):
        response = requests.Response()
        response.status_code = 406
        with patch('zen.http.requests.request', return_value=response) as request:
            self.assertEqual(zen.http.send('GET', 'http://x/a').status_code, 406)
        self.assertEqual(request.call_count, 1)


class TestTimeout(LimitTest):
    def sent_with(self, call):
        with patch('zen.http.requests.request', wraps=requests.request) as request:
            call()
        return [call.kwargs.get('timeout') for call in request.call_args_list]

    def test_send_gives_a_default_timeout(self):
        self.service.public['c.txt'] = b'remote content'
        url = self.service.url + '/public/c.txt'
        self.assertEqual(self.sent_with(lambda: zen.http.send('GET', url)), [(60, 900)])

    def test_a_request_with_a_body_has_as_long_to_send_it(self):
        url = self.service.url + '/public/c.txt'
        for body in (b'x', b'', iter([b'x'])):
            with self.subTest(body=body):
                call = self.sent_with(lambda body=body: zen.http.send('PUT', url, data=body))
                self.assertEqual(call, [(600, 900)])

    def test_a_timeout_of_the_caller_is_kept(self):
        self.service.public['c.txt'] = b'remote content'
        url = self.service.url + '/public/c.txt'
        self.assertEqual(self.sent_with(lambda: zen.http.send('GET', url, timeout=7)), [7])
        self.assertEqual(
            self.sent_with(lambda: zen.http.send('GET', url, timeout=(1, 2))), [(1, 2)]
        )

    def test_the_readers_have_the_default_timeout(self):
        self.service.public['c.txt'] = b'remote content'
        url = self.service.url + '/public/c.txt'
        self.assertEqual(self.sent_with(lambda: zen.http.read_headers(url)), [(60, 900)])
        self.assertEqual(self.sent_with(lambda: list(zen.http.read_chunks(url))), [(60, 900)])

    def test_the_waits_after_a_429_keep_the_timeout(self):
        self.service.public['c.txt'] = b'remote content'
        self.service.limit(method='GET', end='/public/c.txt', headers={'Retry-After': '3'})
        url = self.service.url + '/public/c.txt'
        self.assertEqual(self.sent_with(lambda: zen.http.send('GET', url)), [(60, 900)] * 2)
