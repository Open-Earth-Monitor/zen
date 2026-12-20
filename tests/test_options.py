"""How the modules use the options of `zen.settings`.

Each check writes a TOML file, gives it to `zen.configure()` and looks at what zen does: the
timeout of a request, the number of tries, the delay asked, the size of a piece, the folder used.
The module itself is in `tests/test_settings.py`.

The last part is a guard: it reads the code of `zen/` and fails when a time, a number of tries or
waits, a delay, a size of a piece, a limit or a temporary folder is fixed in the code again.
"""

import ast
import logging
import operator
import os
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import requests

import zen
import zen.http
import zen.utils
from tests.test_collection import CollectionTest
from tests.test_deposition import FIELDS, DepositTest
from tests.test_draft import ServiceTest
from tests.test_management import RecordTest
from zen import FileSet, InvenioRDM, InvenioRDMError
from zen.api import APIResponseError
from zen.dataset import LocalFiles, ZenodoFile
from zen.errors import UploadError
from zen.utils import size_text


class Isolated:
    """A mixin for the tests. The person's own configuration is out of reach, and what a test
    changes in memory is put back at its end: the settings and the level of the logger."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config_dir = os.path.realpath(folder.name)
        user_file = os.path.join(self.config_dir, 'user.toml')
        with open(user_file, 'w') as file:
            file.write('')
        variables = {
            'ZEN_CONFIG': user_file,
            'XDG_CONFIG_HOME': self.config_dir,
            'APPDATA': self.config_dir,
            'HOME': self.config_dir,
        }
        environment = patch.dict(os.environ, variables)
        environment.start()
        self.addCleanup(environment.stop)
        logger = logging.getLogger('zen')
        self.addCleanup(logger.setLevel, logger.level)
        self.addCleanup(self.forget)

    @staticmethod
    def forget():
        if hasattr(zen, 'configure'):
            zen.configure(None)

    def use(self, text, name='options.toml'):
        """Writes a file with the text and gives it to `zen.configure()`."""
        path = os.path.join(self.config_dir, name)
        with open(path, 'w') as file:
            file.write(text)
        zen.configure(path)
        return path

    def in_folder(self, folder):
        before = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, before)


def waits(mock):
    return [item.args[0] for item in mock.call_args_list]


def refused(service):
    return [r for r in service.requests if r['limited']]


def sent_with(call_):
    """The timeouts of the requests of the call, as (the request has a body, timeout)."""
    with patch('zen.http.requests.request', wraps=requests.request) as request:
        call_()
    return [
        (c.kwargs.get('data') is not None, c.kwargs.get('timeout')) for c in request.call_args_list
    ]


def by_body(sent):
    result = {True: set(), False: set()}
    for has_body, timeout in sent:
        result[has_body].add(timeout)
    return result


TIMES = '[requests]\nconnect_timeout = 11\nread_timeout = 22\nsend_timeout = 33\n'
OTHER_TIMES = '[requests]\nconnect_timeout = 44\nread_timeout = 55\nsend_timeout = 66\n'


class TestNoFixedVariables(unittest.TestCase):
    def test_zen_http_has_no_variable_for_the_options(self):
        for name in ('max_waits', 'max_wait', 'timeout'):
            with self.subTest(name=name):
                self.assertFalse(hasattr(zen.http, name))


class TestTimes(Isolated, ServiceTest):
    """`requests.connect_timeout`, `read_timeout` and `send_timeout`."""

    def setUp(self):
        super().setUp()
        self.service.public['c.txt'] = b'remote content'
        self.url = self.service.url + '/public/c.txt'

    def test_a_request_with_no_body_gets_the_connect_and_read_times(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: zen.http.send('GET', self.url)), [(False, (11, 22))])

    def test_a_request_with_a_body_gets_the_send_time_and_the_read_time(self):
        self.use(TIMES)
        for body in (b'x', b'', iter([b'x'])):
            with self.subTest(body=body):
                result = sent_with(lambda body=body: zen.http.send('PUT', self.url, data=body))
                self.assertEqual(result, [(True, (33, 22))])

    def test_the_readers_get_the_times_of_the_file(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: zen.http.read_headers(self.url)), [(False, (11, 22))])
        self.assertEqual(
            sent_with(lambda: list(zen.http.read_chunks(self.url))), [(False, (11, 22))]
        )

    def test_the_waits_after_a_429_keep_the_times(self):
        self.use(TIMES)
        self.service.limit(method='GET', end='/public/c.txt', headers={'Retry-After': '3'})
        result = sent_with(lambda: zen.http.send('GET', self.url))
        self.assertEqual(result, [(False, (11, 22))] * 2)

    def test_the_client_uses_the_same_times(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: self.zen.http_get(self.url)), [(False, (11, 22))])
        result = sent_with(lambda: self.ready())
        self.assertEqual(by_body(result), {True: {(33, 22)}, False: {(11, 22)}})

    def test_a_timeout_of_the_call_wins_over_the_file(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: zen.http.send('GET', self.url, timeout=7)), [(False, 7)])
        self.assertEqual(
            sent_with(lambda: zen.http.send('GET', self.url, timeout=(1, 2))), [(False, (1, 2))]
        )
        self.assertEqual(
            sent_with(lambda: self.zen.http_get(self.url, timeout=(1, 2))), [(False, (1, 2))]
        )

    def test_an_attribute_of_the_client_wins_over_the_file(self):
        self.use(TIMES)
        self.zen.timeout = (1, 2)
        self.zen.upload_timeout = (3, 4)
        result = sent_with(lambda: self.ready())
        self.assertEqual(by_body(result), {True: {(3, 4)}, False: {(1, 2)}})

    def test_an_attribute_of_the_class_wins_over_the_file(self):
        self.use(TIMES)
        with patch.object(InvenioRDM, 'timeout', (5, 6)):
            self.assertEqual(sent_with(lambda: self.zen.http_get(self.url)), [(False, (5, 6))])

    def test_none_in_the_attributes_is_the_options(self):
        self.use(TIMES)
        self.zen.timeout = None
        self.zen.upload_timeout = None
        result = sent_with(lambda: self.ready())
        self.assertEqual(by_body(result), {True: {(33, 22)}, False: {(11, 22)}})

    def test_the_client_has_no_time_of_its_own_by_default(self):
        self.assertIsNone(InvenioRDM.timeout)
        self.assertIsNone(InvenioRDM.upload_timeout)
        self.assertIsNone(InvenioRDM.read_tries)

    def test_a_change_by_configure_holds_for_the_next_request(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: zen.http.send('GET', self.url)), [(False, (11, 22))])
        self.assertEqual(sent_with(lambda: self.zen.http_get(self.url)), [(False, (11, 22))])
        self.use(OTHER_TIMES, 'other.toml')
        self.assertEqual(sent_with(lambda: zen.http.send('GET', self.url)), [(False, (44, 55))])
        self.assertEqual(sent_with(lambda: self.zen.http_get(self.url)), [(False, (44, 55))])
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: zen.http.send('GET', self.url)), [(False, (11, 22))])


class TestTimesOfTheOldApi(Isolated, DepositTest):
    def test_a_request_gets_the_times_of_the_file(self):
        self.use(TIMES)
        self.assertEqual(sent_with(lambda: list(self.zen.depositions.list())), [(False, (11, 22))])

    def test_a_deposit_with_a_body_gets_the_send_time(self):
        self.use(TIMES)
        ds = self.dataset('a.txt')
        result = sent_with(lambda: ds.upload(progress=False))
        self.assertEqual(by_body(result)[True], {(33, 22)})
        self.assertEqual(by_body(result)[False], {(11, 22)})

    def test_a_change_by_configure_holds_for_the_next_request(self):
        self.use(TIMES)
        sent_with(lambda: list(self.zen.depositions.list()))
        self.use(OTHER_TIMES, 'other.toml')
        self.assertEqual(sent_with(lambda: list(self.zen.depositions.list())), [(False, (44, 55))])

    def dataset(self, *names):
        ds = LocalFiles(list(names), dataset_path='ds.json')
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        return ds.save()


class TestTimeoutOfTheClient(Isolated, ServiceTest):
    def test_it_holds_for_an_upload_with_no_upload_timeout(self):
        for upload, wanted in ((None, (5, 6)), ((7, 8), (7, 8))):
            with self.subTest(upload_timeout=upload):
                self.zen.timeout, self.zen.upload_timeout = (5, 6), upload
                with patch('zen.http.requests.request', wraps=requests.request) as request:
                    self.draft().upload_file(self.path('a.csv', b'a'), quietly=True)
                times = {
                    call.kwargs['timeout']
                    for call in request.call_args_list
                    if call.kwargs.get('data') is not None
                }
                self.assertEqual(times, {wanted})


class TestReadTries(Isolated, ServiceTest):
    """`requests.read_tries`."""

    def setUp(self):
        super().setUp()
        self.id = self.draft().id
        self.service.requests.clear()

    def read(self):
        self.service.failures = [('GET', '/draft', 503)] * 9
        try:
            self.zen.get_draft(self.id)
        except InvenioRDMError:
            pass
        tries = len(self.service.sent('GET', '/draft'))
        self.service.failures = []
        self.service.requests.clear()
        return tries

    def test_a_read_is_tried_the_times_of_the_file(self):
        self.use('[requests]\nread_tries = 2\n')
        self.assertEqual(self.read(), 2)
        self.assertEqual(self.read_sleep.call_count, 1)

    def test_a_read_that_works_at_the_last_try_gives_its_answer(self):
        self.use('[requests]\nread_tries = 4\n')
        self.service.failures = [('GET', '/draft', 503)] * 3
        self.assertEqual(self.zen.get_draft(self.id).id, self.id)
        self.assertEqual(self.read_sleep.call_count, 3)

    def test_the_delay_between_the_tries_is_the_option_and_doubles(self):
        self.use('[requests]\nread_tries = 4\nread_delay = 0.5\n')
        self.read()
        self.assertEqual(waits(self.read_sleep), [0.5, 1, 2])

    def test_one_try_is_no_new_try(self):
        self.use('[requests]\nread_tries = 1\n')
        self.assertEqual(self.read(), 1)
        self.read_sleep.assert_not_called()

    def test_an_attribute_of_the_client_wins_over_the_file(self):
        self.use('[requests]\nread_tries = 2\n')
        self.zen.read_tries = 3
        self.assertEqual(self.read(), 3)

    def test_none_in_the_attribute_is_the_option(self):
        self.use('[requests]\nread_tries = 2\n')
        self.zen.read_tries = None
        self.assertEqual(self.read(), 2)

    def test_a_write_is_not_tried_again(self):
        self.use('[requests]\nread_tries = 4\n')
        self.service.failures = [('POST', '/records', 503)] * 9
        with self.assertRaises(InvenioRDMError):
            self.draft()
        self.assertEqual(len(self.service.sent('POST', '/records')), 1)

    def test_a_change_by_configure_holds_for_the_next_read(self):
        self.use('[requests]\nread_tries = 2\n')
        self.assertEqual(self.read(), 2)
        self.use('[requests]\nread_tries = 3\n', 'other.toml')
        self.assertEqual(self.read(), 3)


class TestRateLimit(Isolated, ServiceTest):
    """`rate_limit.max_waits` and `max_wait`."""

    def setUp(self):
        super().setUp()
        self.service.public['c.txt'] = b'remote content'
        self.url = self.service.url + '/public/c.txt'
        self.headers = {'Retry-After': '2'}

    def limited_create(self):
        self.service.limit(times=9, method='POST', end='/records', headers=self.headers)
        with self.assertRaises(InvenioRDMError) as caught:
            self.draft()
        self.assertEqual(caught.exception.status_code, 429)

    def test_the_client_waits_the_times_of_the_file(self):
        self.use('[rate_limit]\nmax_waits = 2\n')
        self.limited_create()
        self.assertEqual(waits(self.http_sleep), [2, 2])
        self.assertEqual(len(refused(self.service)), 3)

    def test_zen_http_waits_the_times_of_the_file(self):
        self.use('[rate_limit]\nmax_waits = 2\n')
        self.service.limit(times=9, method='GET', end='/public/c.txt', headers=self.headers)
        self.assertEqual(zen.http.send('GET', self.url).status_code, 429)
        self.assertEqual(waits(self.http_sleep), [2, 2])
        self.assertEqual(len(refused(self.service)), 3)

    def test_a_service_that_tells_no_time_gives_the_default_wait(self):
        self.use('[rate_limit]\nmax_waits = 2\ndefault_wait = 7.5\n')
        self.headers = {}
        self.limited_create()
        self.assertEqual(waits(self.http_sleep), [7.5, 7.5])

    def test_more_waits_than_five_are_possible(self):
        self.use('[rate_limit]\nmax_waits = 7\n')
        self.limited_create()
        self.assertEqual(waits(self.http_sleep), [2] * 7)

    def test_no_wait_gives_the_error_at_once(self):
        self.use('[rate_limit]\nmax_waits = 0\n')
        self.limited_create()
        self.http_sleep.assert_not_called()
        self.assertEqual(len(self.service.sent('POST', '/records')), 1)

    def test_a_read_does_not_multiply_the_waits(self):
        self.use('[rate_limit]\nmax_waits = 2\n')
        id = self.draft().id
        self.service.requests.clear()
        self.service.limit(times=20, method='GET', headers={'Retry-After': '1'})
        with self.assertRaises(InvenioRDMError):
            self.zen.get_draft(id)
        self.assertEqual(waits(self.http_sleep), [1, 1])
        self.assertEqual(len(self.service.sent('GET')), 3)

    def test_a_wait_up_to_the_option_is_done(self):
        self.use('[rate_limit]\nmax_wait = 100\n')
        self.service.limit(headers={'Retry-After': '100'})
        self.draft()
        self.assertEqual(waits(self.http_sleep), [100])

    def test_a_wait_longer_than_the_option_gives_the_error_at_once(self):
        self.use('[rate_limit]\nmax_wait = 100\n')
        self.service.limit(headers={'Retry-After': '101'})
        with self.assertRaises(InvenioRDMError):
            self.draft()
        self.http_sleep.assert_not_called()
        self.assertEqual(len(self.service.sent('POST', '/records')), 1)

    def test_zen_http_does_not_wait_longer_than_the_option(self):
        self.use('[rate_limit]\nmax_wait = 100\n')
        self.service.limit(headers={'Retry-After': '101'})
        self.assertEqual(zen.http.send('GET', self.url).status_code, 429)
        self.http_sleep.assert_not_called()

    def test_a_change_by_configure_holds_for_the_next_request(self):
        self.use('[rate_limit]\nmax_waits = 1\n')
        self.limited_create()
        self.assertEqual(waits(self.http_sleep), [2])
        self.http_sleep.reset_mock()
        self.use('[rate_limit]\nmax_waits = 3\n', 'other.toml')
        self.service.requests.clear()
        self.limited_create()
        self.assertEqual(waits(self.http_sleep), [2, 2, 2])


class TestRateLimitOfTheOldApi(Isolated, DepositTest):
    def setUp(self):
        super().setUp()
        self.headers = {'Retry-After': '4'}

    def test_it_waits_the_times_of_the_file(self):
        self.use('[rate_limit]\nmax_waits = 2\n')
        self.service.limit(times=9, method='POST', end='/depositions', headers=self.headers)
        with self.assertRaises(APIResponseError) as caught:
            self.create()
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(waits(self.http_sleep), [4, 4])

    def test_a_wait_longer_than_the_option_gives_the_error_at_once(self):
        self.use('[rate_limit]\nmax_wait = 3\n')
        self.service.limit(headers=self.headers)
        with self.assertRaises(APIResponseError):
            self.zen.depositions.list()
        self.http_sleep.assert_not_called()
        self.assertEqual(len(self.service.requests), 1)

    def test_a_wait_up_to_the_option_is_done(self):
        self.use('[rate_limit]\nmax_wait = 4\n')
        self.service.limit(method='GET', end='/depositions', headers=self.headers)
        self.assertEqual(list(self.zen.depositions.list()), [])
        self.assertEqual(waits(self.http_sleep), [4])


class UploadTest(Isolated, ServiceTest):
    content = b'x' * 3000

    def setUp(self):
        super().setUp()
        self.file = self.path('data.zip', self.content)
        self.new = self.draft()

    def upload(self, **kwargs):
        return self.new.upload_file(self.file, quietly=True, **kwargs)

    def contents_sent(self):
        return len(self.service.sent('PUT', '/content'))

    def failing(self, times, action='corrupt'):
        self.service.failures = [('PUT', '/content', action)] * times


class TestUploadTries(UploadTest):
    """`upload.max_tries`."""

    def test_an_upload_is_tried_the_times_of_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(5)
        with self.assertRaises(UploadError) as caught:
            self.upload()
        self.assertEqual(self.contents_sent(), 2)
        self.assertIn('2 tries', str(caught.exception))

    def test_more_tries_than_fifteen_are_possible(self):
        self.use('[upload]\nmax_tries = 17\n')
        self.failing(30)
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 17)

    def test_max_retries_wins_over_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(5)
        with self.assertRaises(UploadError):
            self.upload(max_retries=3)
        self.assertEqual(self.contents_sent(), 3)

    def test_none_in_max_retries_is_the_option(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(5)
        with self.assertRaises(UploadError):
            self.upload(max_retries=None)
        self.assertEqual(self.contents_sent(), 2)

    def test_a_file_set_sends_with_the_tries_of_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(5)
        with self.assertRaises(UploadError):
            FileSet([self.file]).upload(self.new, quietly=True)
        self.assertEqual(self.contents_sent(), 2)

    def test_a_file_set_passes_max_retries_on(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(5)
        with self.assertRaises(UploadError):
            FileSet([self.file]).upload(self.new, quietly=True, max_retries=3)
        self.assertEqual(self.contents_sent(), 3)

    def test_a_change_by_configure_holds_for_the_next_upload(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.failing(9)
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 2)
        self.use('[upload]\nmax_tries = 4\n', 'other.toml')
        self.service.requests.clear()
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 4)


class TestUploadDelay(UploadTest):
    """`upload.min_delay` and `max_delay`."""

    def test_the_delay_is_the_one_of_the_file_when_the_ends_are_the_same(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.failing(1, 500)
        self.upload()
        self.assertEqual(self.sleep.call_args_list, [call(7)])

    def delay_with(self, **arguments):
        self.use('[upload]\nmin_delay = 10\nmax_delay = 20\n')
        self.failing(1, 500)
        self.upload(**arguments)
        return waits(self.sleep)

    def test_a_shortest_delay_given_alone_wins_over_the_longest_of_the_options(self):
        self.assertEqual(self.delay_with(min_delay=100), [100])

    def test_a_longest_delay_given_alone_wins_over_the_shortest_of_the_options(self):
        self.assertEqual(self.delay_with(max_delay=5), [5])

    def test_the_delay_is_between_the_ends_of_the_file(self):
        self.use('[upload]\nmin_delay = 3\nmax_delay = 4\nmax_tries = 40\n')
        self.failing(45, 500)
        with self.assertRaises(UploadError):
            self.upload()
        delays = waits(self.sleep)
        self.assertEqual(len(delays), 39)
        self.assertTrue(all(3 <= delay <= 4 for delay in delays), delays)
        self.assertGreater(len(set(delays)), 1)

    def test_the_delay_can_be_a_part_of_a_second(self):
        self.use('[upload]\nmin_delay = 0.25\nmax_delay = 0.5\nmax_tries = 3\n')
        self.failing(4, 500)
        with self.assertRaises(UploadError):
            self.upload()
        self.assertTrue(all(0.25 <= delay <= 0.5 for delay in waits(self.sleep)))

    def test_the_arguments_win_over_the_file(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.failing(1, 500)
        self.upload(min_delay=1, max_delay=1)
        self.assertEqual(self.sleep.call_args_list, [call(1)])

    def test_none_in_the_arguments_is_the_options(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.failing(1, 500)
        self.upload(min_delay=None, max_delay=None)
        self.assertEqual(self.sleep.call_args_list, [call(7)])

    def test_an_argument_and_an_option_are_taken_each_for_its_own_end(self):
        self.use('[upload]\nmin_delay = 2\nmax_delay = 9\n')
        self.failing(1, 500)
        self.upload(min_delay=9)
        self.assertEqual(self.sleep.call_args_list, [call(9)])

    def test_a_change_by_configure_holds_for_the_next_upload(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.failing(1, 500)
        self.upload()
        self.use('[upload]\nmin_delay = 8\nmax_delay = 8\n', 'other.toml')
        self.sleep.reset_mock()
        self.new = self.draft()
        self.failing(1, 500)
        self.upload()
        self.assertEqual(self.sleep.call_args_list, [call(8)])


class TestUploadSameError(UploadTest):
    """`upload.same_error_tries` and `same_error_seconds`."""

    def lasting(self, *seconds):
        times = []
        for number, length in enumerate(seconds):
            times += [number * 1000, number * 1000 + length]
        return patch('zen.record.monotonic', side_effect=times)

    def test_two_tries_with_the_same_error_stop_when_the_file_says_two(self):
        self.use('[upload]\nsame_error_tries = 2\n')
        self.failing(15, 500)
        with self.lasting(*[30] * 15), self.assertRaises(UploadError) as caught:
            self.upload()
        self.assertEqual(self.contents_sent(), 2)
        self.assertIn('each try stopped after about 30 s', str(caught.exception))

    def test_four_tries_with_the_same_error_stop_when_the_file_says_four(self):
        self.use('[upload]\nsame_error_tries = 4\n')
        self.failing(15, 500)
        with self.lasting(*[30] * 15), self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 4)

    def test_tries_shorter_than_the_seconds_of_the_file_go_on(self):
        self.use('[upload]\nsame_error_seconds = 40\nmax_tries = 5\n')
        self.failing(15, 500)
        with self.lasting(*[30] * 15), self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 5)

    def test_tries_as_long_as_the_seconds_of_the_file_stop(self):
        self.use('[upload]\nsame_error_seconds = 5\n')
        self.failing(15, 500)
        with self.lasting(*[7] * 15), self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.contents_sent(), 3)


class TestUploadOfARecord(Isolated, RecordTest):
    def test_sync_sends_the_files_with_the_tries_of_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        self.service.failures = [('PUT', '/content', 'corrupt')] * 9
        with self.assertRaises(UploadError):
            self.record().sync(self.zen, quietly=True)
        self.assertEqual(len(self.service.sent('PUT', '/content')), 2)

    def test_sync_sends_the_files_with_the_delay_of_the_file(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        self.service.failures = [('PUT', '/content', 500)]
        self.record().sync(self.zen, quietly=True)
        self.assertEqual(self.sleep.call_args_list, [call(7)])


class TestUploadOfTheOldApi(Isolated, DepositTest):
    """The same options, for `LocalFile.upload()` and `LocalFiles.upload()`."""

    def dataset(self, *names):
        ds = LocalFiles(list(names), dataset_path='ds.json')
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        return ds.save()

    def puts(self):
        return len(self.service.sent('PUT', 'a.txt'))

    def test_the_tries_of_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 5
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False)
        self.assertEqual(self.puts(), 2)

    def test_the_tries_of_the_file_for_one_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 5
        with self.assertRaises(RuntimeError):
            ds[0].upload(ds.deposition, progress=False)
        self.assertEqual(self.puts(), 2)

    def test_max_retries_wins_over_the_file(self):
        self.use('[upload]\nmax_tries = 2\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 5
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False, max_retries=3)
        self.assertEqual(self.puts(), 3)

    def test_none_in_max_retries_is_the_option(self):
        self.use('[upload]\nmax_tries = 2\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 5
        with self.assertRaises(RuntimeError):
            ds[0].upload(ds.deposition, progress=False, max_retries=None)
        self.assertEqual(self.puts(), 2)

    def test_the_delay_of_the_file(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)]
        ds.upload(progress=False)
        self.assertEqual(self.sleep.call_args_list, [call(7)])

    def test_the_delay_of_the_file_for_one_file(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)]
        ds[0].upload(ds.deposition, progress=False)
        self.assertEqual(self.sleep.call_args_list, [call(7)])

    def test_the_delay_is_between_the_ends_of_the_file(self):
        self.use('[upload]\nmin_delay = 3\nmax_delay = 4\nmax_tries = 40\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 45
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False)
        delays = waits(self.sleep)
        self.assertEqual(len(delays), 39)
        self.assertTrue(all(3 <= delay <= 4 for delay in delays), delays)

    def test_the_delay_can_be_a_part_of_a_second(self):
        self.use('[upload]\nmin_delay = 0.25\nmax_delay = 0.5\nmax_tries = 3\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 4
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False)
        self.assertTrue(all(0.25 <= delay <= 0.5 for delay in waits(self.sleep)))

    def test_the_arguments_win_over_the_file(self):
        self.use('[upload]\nmin_delay = 7\nmax_delay = 7\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)]
        ds.upload(progress=False, min_delay=1, max_delay=1)
        self.assertEqual(self.sleep.call_args_list, [call(1)])

    def test_a_change_by_configure_holds_for_the_next_upload(self):
        self.use('[upload]\nmax_tries = 2\n')
        ds = self.dataset('a.txt')
        self.service.failures = [('PUT', 'a.txt', 504)] * 9
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False)
        self.use('[upload]\nmax_tries = 4\n', 'other.toml')
        self.service.requests.clear()
        with self.assertRaises(RuntimeError):
            ds.upload(progress=False)
        self.assertEqual(self.puts(), 4)


class Spy:
    """A file that tells the sizes of its reads."""

    def __init__(self, real, sizes):
        self.real, self.sizes = real, sizes

    def read(self, size=-1):
        self.sizes.append(size)
        return self.real.read(size)

    def __getattr__(self, name):
        return getattr(self.real, name)

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return self.real.__exit__(*error)


class TestChunkSize(Isolated, ServiceTest):
    """`files.chunk_size`."""

    size = 2048
    content = bytes(range(256)) * 40

    def setUp(self):
        super().setUp()
        self.use('[files]\nchunk_size = 2048\n')
        self.file = self.path('data.bin', self.content)
        self.service.public['c.bin'] = self.content
        self.url = self.service.url + '/public/c.bin'

    def sizes(self, pieces):
        return [len(piece) for piece in pieces]

    def test_a_file_reader_reads_pieces_of_the_file_size(self):
        with zen.utils.FileReader(self.file, progress=False) as reader:
            self.assertEqual(self.sizes(reader), [2048] * 5)

    def test_a_file_reader_with_a_chunk_size_of_the_call_keeps_it(self):
        with zen.utils.FileReader(self.file, 4096, progress=False) as reader:
            self.assertEqual(self.sizes(reader), [4096, 4096, 2048])

    def test_a_file_reader_with_none_reads_the_option(self):
        with zen.utils.FileReader(self.file, None, progress=False) as reader:
            self.assertEqual(self.sizes(reader), [2048] * 5)

    def test_read_chunks_gives_pieces_of_the_file_size(self):
        self.assertEqual(self.sizes(zen.http.read_chunks(self.url)), [2048] * 5)

    def test_read_chunks_with_a_chunk_size_of_the_call_keeps_it(self):
        self.assertEqual(self.sizes(zen.http.read_chunks(self.url, 4096)), [4096, 4096, 2048])

    def test_content_chunks_gives_pieces_of_the_file_size(self):
        response = requests.get(self.url, stream=True, timeout=5)
        self.assertEqual(self.sizes(zen.http.content_chunks(response)), [2048] * 5)

    def test_content_chunks_with_a_chunk_size_of_the_call_keeps_it(self):
        response = requests.get(self.url, stream=True, timeout=5)
        self.assertEqual(self.sizes(zen.http.content_chunks(response, 4096)), [4096, 4096, 2048])

    def test_a_file_of_the_old_api_is_downloaded_in_pieces_of_the_file_size(self):
        sizes = []

        def recording(url, *args):
            pieces = list(zen.http.read_chunks(url, *args))
            sizes.extend(len(piece) for piece in pieces)
            return iter(pieces)

        file = ZenodoFile({'filename': 'c.bin', 'links': {'download': self.url}}, Mock())
        with patch('zen.dataset.read_chunks', recording):
            file.download(self.dir)
        self.assertEqual(sizes, [2048] * 5)

    def test_the_checksum_of_a_file_reads_pieces_of_the_file_size(self):
        sizes = []
        real_open = open

        def spy(*args, **kwargs):
            return Spy(real_open(*args, **kwargs), sizes)

        with patch('zen.utils.open', spy, create=True):
            zen.utils.checksum(self.file)
        self.assertGreater(len(sizes), 1)
        self.assertEqual(set(sizes), {2048})

    def test_save_chunks_in_place_copies_in_pieces_of_the_file_size(self):
        dest = self.path('dest.bin', b'old')
        sizes = []
        real_open = open

        def spy(*args, **kwargs):
            return Spy(real_open(*args, **kwargs), sizes)

        with (
            patch('zen.utils.os.replace', side_effect=OSError),
            patch('zen.utils.open', spy, create=True),
        ):
            zen.utils.save_chunks([self.content], dest)
        self.assertGreater(len(sizes), 1)
        self.assertEqual(set(sizes), {2048})
        with open(dest, 'rb') as saved:
            self.assertEqual(saved.read(), self.content)

    def test_a_change_by_configure_holds_for_the_next_read(self):
        self.assertEqual(self.sizes(zen.http.read_chunks(self.url)), [2048] * 5)
        self.use('[files]\nchunk_size = 4096\n', 'other.toml')
        self.assertEqual(self.sizes(zen.http.read_chunks(self.url)), [4096, 4096, 2048])
        with zen.utils.FileReader(self.file, progress=False) as reader:
            self.assertEqual(self.sizes(reader), [4096, 4096, 2048])


class TestTempFolder(Isolated, ServiceTest):
    """`files.temp_folder`."""

    def setUp(self):
        super().setUp()
        self.in_folder(self.dir)
        self.dir = os.path.realpath(self.dir)
        self.service.public['r.tif'] = b'remote'
        self.url = self.service.url + '/public/r.tif'

    def folders(self):
        return sorted(name for name in os.listdir(self.dir) if os.path.isdir(name))

    def test_the_home_sign_is_the_home_folder(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.dict(os.environ, {'HOME': home, 'USERPROFILE': home}):
                self.use('[files]\ntemp_folder = "~/pieces"\n')
                path = zen.utils.temp_path('a.tif')
            self.assertEqual(os.path.dirname(path), os.path.join(home, 'pieces'))

    def test_a_relative_folder_is_in_the_current_directory(self):
        self.use('[files]\ntemp_folder = "scratch"\n')
        path = zen.utils.temp_path('a.tif')
        self.addCleanup(os.remove, path)
        self.assertEqual(os.path.dirname(os.path.realpath(path)), os.path.join(self.dir, 'scratch'))
        self.assertEqual(self.folders(), ['scratch'])

    def test_an_absolute_folder_is_used_as_it_is(self):
        folder = os.path.join(self.config_dir, 'outside', 'scratch')
        self.use(f"[files]\ntemp_folder = '{folder}'\n")
        path = zen.utils.temp_path('a.tif')
        self.addCleanup(os.remove, path)
        self.assertEqual(os.path.dirname(os.path.realpath(path)), folder)
        self.assertEqual(self.folders(), [])

    def test_the_path_still_ends_in_the_base_name(self):
        self.use('[files]\ntemp_folder = "scratch"\n')
        path = zen.utils.temp_path('maps/b.tif')
        self.addCleanup(os.remove, path)
        self.assertTrue(path.endswith('b.tif'), path)

    def test_the_download_of_an_upload_uses_it(self):
        self.use('[files]\ntemp_folder = "scratch"\n')
        draft = self.draft()
        placed = []
        real = zen.record.download_file

        def download(url, path):
            placed.append(os.path.dirname(os.path.realpath(path)))
            return real(url, path)

        with patch('zen.record.download_file', download):
            draft.upload_file(self.url, quietly=True)
        self.assertEqual(placed, [os.path.join(self.dir, 'scratch')])
        self.assertEqual(os.listdir('scratch'), [])
        self.assertEqual(self.folders(), ['scratch'])

    def test_the_checksum_of_a_remote_file_uses_it(self):
        self.use('[files]\ntemp_folder = "scratch"\n')
        file = zen.SourceFile({'name': 'r.tif', 'source': self.url, 'properties': {}})
        self.assertTrue(file.checksum)
        self.assertEqual(os.listdir('scratch'), [])
        self.assertEqual(self.folders(), ['scratch'])

    def test_a_change_by_configure_holds_for_the_next_path(self):
        self.use('[files]\ntemp_folder = "first"\n')
        self.addCleanup(os.remove, zen.utils.temp_path('a.tif'))
        self.use('[files]\ntemp_folder = "second"\n', 'other.toml')
        self.addCleanup(os.remove, zen.utils.temp_path('a.tif'))
        self.assertEqual(self.folders(), ['first', 'second'])


class TestTempFolderOfTheOldApi(Isolated, DepositTest):
    def test_the_download_of_a_remote_file_uses_it(self):
        self.use('[files]\ntemp_folder = "scratch"\n')
        self.service.public['r.txt'] = b'remote'
        ds = LocalFiles([self.service.url + '/public/r.txt'], dataset_path='ds.json')
        ds.set_deposition(self.zen, {'title': 'A title', **FIELDS}, create_if_not_exists=True)
        placed = []
        real = zen.utils.download_file

        def download(url, path):
            placed.append(os.path.dirname(os.path.realpath(path)))
            return real(url, path)

        with patch('zen.utils.download_file', download):
            ds.upload(progress=False)
        self.assertEqual(placed, [os.path.join(os.path.realpath(os.getcwd()), 'scratch')])
        self.assertFalse(os.path.exists('.zen'))


class TestRecordLimit(Isolated, CollectionTest):
    """`dataset.record_limit`."""

    def test_a_part_larger_than_the_option_is_refused(self):
        self.use('[dataset]\nrecord_limit = 20\n')
        with self.assertRaisesRegex(ValueError, r'Part 1 \(Early years\)'):
            self.collection().sync(self.zen, quietly=True)
        self.assertEqual(self.writes(), [])

    def test_the_limit_of_the_call_wins_over_the_file(self):
        self.use('[dataset]\nrecord_limit = 20\n')
        self.collection(limit=1000).sync(self.zen, quietly=True)
        self.assertTrue(self.writes())

    def test_none_in_the_limit_is_the_option(self):
        self.use('[dataset]\nrecord_limit = 20\n')
        with self.assertRaisesRegex(ValueError, r'Part 1 \(Early years\)'):
            self.collection(limit=None).sync(self.zen, quietly=True)

    def test_a_change_by_configure_holds_for_the_next_check(self):
        self.use('[dataset]\nrecord_limit = 20\n')
        lc = self.collection()
        with self.assertRaises(ValueError):
            lc.sync(self.zen, quietly=True)
        self.use('[dataset]\nrecord_limit = 1000\n', 'other.toml')
        lc.sync(self.zen, quietly=True)
        self.assertTrue(self.writes())

    def test_the_message_says_the_limit_of_the_option(self):
        self.use('[dataset]\nrecord_limit = 1024\n')
        self.path('lc_2000.tif', b'x' * 2000)
        with self.assertRaises(ValueError) as caught:
            self.collection().sync(self.zen, quietly=True)
        self.assertIn(size_text(1024), str(caught.exception))


class TestLogLevel(Isolated, unittest.TestCase):
    """`log.level`."""

    def setUp(self):
        super().setUp()
        self.logger = logging.getLogger('zen')

    def test_the_level_of_the_file_is_applied_when_it_is_read(self):
        self.logger.setLevel(logging.INFO)
        self.use('[log]\nlevel = "DEBUG"\n')
        self.assertEqual(self.logger.level, logging.DEBUG)
        self.use('[log]\nlevel = "ERROR"\n', 'other.toml')
        self.assertEqual(self.logger.level, logging.ERROR)

    def test_a_file_without_the_option_leaves_the_level(self):
        self.logger.setLevel(logging.WARNING)
        self.use('[upload]\nmax_tries = 3\n')
        self.assertEqual(self.logger.level, logging.WARNING)


# The guard: nothing of the options fixed in the code

NAMES = {
    'timeout',
    'timeouts',
    'tries',
    'retries',
    'delay',
    'wait',
    'waits',
    'limit',
    'chunk',
    'temp',
    'tmp',
    'cut',
}
OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Pow: operator.pow,
    ast.FloorDiv: operator.floordiv,
    ast.Div: operator.truediv,
    ast.LShift: operator.lshift,
}
READS = {'read', 'stream', 'iter_content'}
READERS = {'read_chunks', 'content_chunks'}
PIECE = 512  # A number of bytes read at once that is this or more is a size of a piece


def number(node):
    """The value of a node that is only a number, or None."""
    if isinstance(node, ast.Constant):
        value = node.value
        return value if isinstance(value, int | float) and not isinstance(value, bool) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        value = number(node.operand)
        return None if value is None else -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
        left, right = number(node.left), number(node.right)
        if left is None or right is None:
            return None
        try:
            return OPERATORS[type(node.op)](left, right)
        except (ArithmeticError, ValueError):
            return None
    return None


# Functions that take seconds
DRAWS = {'sleep', 'uniform', 'randint'}


def fixed(node):
    """Is the node a number, or a tuple or list of numbers?"""
    if isinstance(node, ast.Tuple | ast.List):
        return bool(node.elts) and all(fixed(item) for item in node.elts)
    return number(node) is not None


def says_option(name):
    """Does the name say a time, tries, waits, a delay, a size of a piece, a limit or a folder?"""
    return any(word in NAMES for word in name.lower().split('_'))


def assigned(body):
    """The variables of a module or of a class, as (name, value, line). Not the locals."""
    for node in body:
        if isinstance(node, ast.ClassDef):
            yield from assigned(node.body)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield target.id, node.value, node.lineno
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                yield node.target.id, node.value, node.lineno
        elif isinstance(node, ast.If | ast.Try | ast.With | ast.For | ast.While):
            for field in ('body', 'orelse', 'finalbody'):
                yield from assigned(getattr(node, field, []))
            for handler in getattr(node, 'handlers', []):
                yield from assigned(handler.body)


def defaults(arguments):
    """The arguments that have a default, as (name, default)."""
    positional = arguments.posonlyargs + arguments.args
    for argument, default in zip(reversed(positional), reversed(arguments.defaults), strict=False):
        yield argument.arg, default
    for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True):
        if default is not None:
            yield argument.arg, default


def called(node):
    function = node.func
    return function.id if isinstance(function, ast.Name) else getattr(function, 'attr', '')


def large(node):
    value = number(node)
    return value is not None and value >= PIECE


def scan(source, name='<source>'):
    """The places where an option is fixed in the source, as 'name:line: what'."""
    tree = ast.parse(source)
    found = []
    docstrings = set()
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
        ):
            docstrings.add(id(body[0].value))
    for variable, value, line in assigned(tree.body):
        if says_option(variable) and fixed(value):
            found.append(f'{name}:{line}: variable {variable} has a number')
    for node in ast.walk(tree):
        line = getattr(node, 'lineno', 0)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            for argument, default in defaults(node.args):
                if says_option(argument) and fixed(default):
                    found.append(f'{name}:{line}: argument {argument} has a number as default')
        elif isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg and says_option(keyword.arg) and fixed(keyword.value):
                    found.append(f'{name}:{line}: call with {keyword.arg}= and a number')
            function = called(node)
            if function in DRAWS and any(fixed(item) for item in node.args):
                found.append(f'{name}:{line}: {function}() with a number of seconds')
            if function == 'setLevel' and not isinstance(node.args[0], ast.Call | ast.Name):
                found.append(f'{name}:{line}: setLevel() with a fixed level')
            if function in READS and node.args and large(node.args[0]):
                found.append(f'{name}:{line}: {function}() with a number of bytes')
            if function in READERS and len(node.args) > 1 and large(node.args[1]):
                found.append(f'{name}:{line}: {function}() with a number of bytes')
        elif isinstance(node, ast.Assign) and fixed(node.value):
            for target in node.targets:
                key = getattr(target, 'attr', None)
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
                    key = target.slice.value
                if isinstance(key, str) and says_option(key):
                    found.append(f'{name}:{line}: {key} gets a number')
        elif isinstance(node, ast.Constant) and node.value == '.zen':
            if id(node) not in docstrings:
                found.append(f'{name}:{line}: the temporary folder .zen')
    return sorted(found, key=lambda text: (text.split(':')[0], int(text.split(':')[1])))


class TestGuardFinds(unittest.TestCase):
    """The guard finds each form of the fixed values that zen has had."""

    def test_the_forms_inside_a_function(self):
        for line in (
            'sleep(5)',
            'time.sleep(2.5)',
            'random.uniform(10, 60)',
            'self.timeout = (60, 900)',
            "kwargs['timeout'] = (60, 900)",
            'logger.setLevel(logging.INFO)',
            "logger.setLevel('INFO')",
        ):
            with self.subTest(line=line):
                self.assertEqual(len(scan(f'def f(self, kwargs):\n    {line}\n')), 1)
        for line in ('sleep(seconds)', 'self.size = 5', "logger.setLevel(default('log.level'))"):
            with self.subTest(line=line):
                self.assertEqual(scan(f'def f(self, seconds):\n    {line}\n'), [])

    def found(self, source):
        return scan(source, 'x.py')

    def test_a_variable_of_a_module(self):
        for line in (
            'max_waits = 5',
            'max_wait = 3700',
            'timeout = (30, 600)',
            'retry_delay = 10.5',
            'record_limit: int = 50 * 10**9',
            'temp_dir = -1',
        ):
            with self.subTest(line=line):
                self.assertEqual(len(self.found(line)), 1)

    def test_a_variable_of_a_class(self):
        for line in ('timeout = (60, 900)', 'upload_timeout = (600, 900)', 'read_tries = 5'):
            with self.subTest(line=line):
                self.assertEqual(len(self.found(f'class A:\n    {line}\n')), 1)

    def test_a_variable_of_a_class_in_another_block(self):
        self.assertEqual(len(self.found('if True:\n    class A:\n        chunk_size = 1024\n')), 1)

    def test_the_default_of_an_argument(self):
        for text in (
            'def f(max_retries: int = 15): pass',
            'def f(a, min_delay=10, max_delay: int = 60): pass',
            'def f(chunk_size: int = 4096): pass',
            'def f(chunk_size: int = 1024 * 1024): pass',
            'def f(limit: int = 50 * 10**9): pass',
            'def f(*, timeout=(30, 600)): pass',
            'async def f(timeout=5): pass',
            'g = lambda read_tries=5: read_tries',
            'class A:\n    def f(self, max_retries=15): pass\n',
        ):
            with self.subTest(text=text):
                self.assertGreaterEqual(len(self.found(text)), 1)

    def test_each_default_of_a_function_is_found(self):
        found = self.found('def f(a, max_retries=15, min_delay=10, max_delay=60): pass')
        self.assertEqual(len(found), 3)

    def test_a_keyword_with_a_number_in_a_call(self):
        self.assertEqual(len(self.found('send(url, timeout=(30, 600))')), 1)

    def test_a_number_of_bytes_read_at_once(self):
        for text in (
            'file.read(4096)',
            'iter(lambda: file.read(1024 * 1024), b"")',
            'response.raw.stream(65536)',
            'read_chunks(url, 1024 * 1024)',
            'content_chunks(response, 4096)',
        ):
            with self.subTest(text=text):
                self.assertEqual(len(self.found(text)), 1)

    def test_the_temporary_folder_in_the_code(self):
        self.assertEqual(len(self.found("folder = os.path.join(os.getcwd(), '.zen')")), 1)

    def test_the_text_of_a_docstring_is_not_code(self):
        self.assertEqual(self.found('""".zen"""\n'), [])
        self.assertEqual(self.found('def f():\n    """.zen"""\n'), [])


class TestGuardLetsPass(unittest.TestCase):
    """The guard does not fail for what is not an option."""

    def found(self, source):
        return scan(source, 'x.py')

    def test_the_number_of_items_in_a_page(self):
        for text in (
            'def f(size: int = 10, page: int = 1): pass',
            'size = 25',
            'class A:\n    page_size = 100\n',
            'list(size=2, page=3)',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_a_status_code(self):
        for text in (
            'limited = 429',
            'status = 503',
            'ok = (200, 201)',
            'if response.status_code == 429: pass',
            'def f(status: int = 500): pass',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_a_local_counter_and_a_small_read(self):
        for text in (
            'def f():\n    retries = 0\n    waits = 1\n',
            'data = file.read(16)',
            'data = file.read(-1)',
            'data = file.read(self.chunk_size)',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_a_default_that_is_none_or_a_name(self):
        for text in (
            'def f(timeout=None, max_retries=None, limit: int | None = None): pass',
            'chunk_size = chunk',
            'timeout = None',
            'def f(chunk_size: int = chunk_size): pass',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_a_number_for_another_thing(self):
        for text in (
            'seconds = 60',
            'width = 120',
            'def f(width: int = 80, quietly: bool = False): pass',
            'lines = 3',
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])


class TestNothingIsFixedInTheCode(unittest.TestCase):
    """The options are in `zen/defaults.toml` only."""

    def test_no_time_no_tries_no_delay_no_size_no_limit_no_folder_in_zen(self):
        folder = pathlib.Path(zen.__file__).parent
        found = []
        for path in sorted(folder.glob('*.py')):
            found += scan(path.read_text(encoding='utf-8'), f'zen/{path.name}')
        self.assertEqual(found, [], '\n' + '\n'.join(found))


if __name__ == '__main__':
    unittest.main()
