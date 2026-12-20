import json
import ntpath
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
from dateutil.relativedelta import relativedelta

import zen.errors
import zen.http
import zen.utils
from tests.test_http import LocalServer
from zen.api import APIResponseError
from zen.dataset import BaseFile, LocalFile, ZenodoFile
from zen.errors import InvenioRDMError


class TestBaseFile(unittest.TestCase):
    def test_remote_and_local(self):
        self.assertTrue(LocalFile('http://example.com/example.txt').is_remote)
        self.assertTrue(LocalFile('examples/file1.csv').is_local)

    def test_invalid_data(self):
        with self.assertRaises(TypeError):
            BaseFile(123)


class TestZenodoFile(unittest.TestCase):
    def test_download_returns_the_path(self):
        file = ZenodoFile(
            {'filename': 'a.txt', 'links': {'download': 'http://example.com/a.txt'}}, Mock()
        )
        with tempfile.TemporaryDirectory() as dirname:
            path = os.path.join(dirname, 'a.txt')
            with patch('zen.dataset.read_chunks', return_value=iter([b'te', b'xt'])) as read:
                self.assertEqual(file.download(dirname), path)
            self.assertEqual(read.call_args.args[0], 'http://example.com/a.txt')
            with open(path, 'rb') as saved:
                self.assertEqual(saved.read(), b'text')


def response(status, content=b'<html></html>'):
    result = requests.Response()
    result.status_code = status
    result._content = content
    return result


class TestErrors(unittest.TestCase):
    def test_a_status_out_of_the_table(self):
        self.assertIn('504 (Gateway Timeout)', str(APIResponseError(response(504))))
        self.assertIn('599', str(APIResponseError(response(599))))

    def test_the_fields_of_the_message(self):
        error = InvenioRDMError(
            response(
                400,
                b'{"message": "Validation error.", "errors": '
                b'[{"field": "a", "messages": ["Bad."]}]}',
            )
        )
        self.assertEqual(error.description, "Validation error. Field 'a'. Bad.")


class InFolder(unittest.TestCase):
    """The test runs in an empty folder, which is its current directory."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = os.path.realpath(folder.name)
        before = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, before)

    def write(self, name, content=b'old'):
        with open(os.path.join(self.dir, name), 'wb') as file:
            file.write(content)

    def read(self, name):
        with open(os.path.join(self.dir, name), 'rb') as file:
            return file.read()

    def listing(self, folder='.'):
        return sorted(os.listdir(os.path.join(self.dir, folder)))


class TestFileName(unittest.TestCase):
    def test_the_name_of_a_path_is_its_last_part(self):
        self.assertEqual(zen.utils.file_name('maps/lc_2000.tif'), 'lc_2000.tif')
        self.assertEqual(zen.utils.file_name('lc_2000.tif'), 'lc_2000.tif')
        self.assertEqual(zen.utils.file_name('maps/lc/'), 'lc')

    def test_the_name_of_a_url_is_decoded_and_has_no_query(self):
        self.assertEqual(zen.utils.file_name('https://e.org/data/c%20d.tif?download=1'), 'c d.tif')

    def test_a_link_to_the_content_of_a_record_file_gives_the_file_name(self):
        for name in ('a.tif', 'c d.tif'):
            with self.subTest(name=name):
                url = f"https://zenodo.org/api/records/1/files/{name.replace(' ', '%20')}/content"
                self.assertEqual(zen.utils.file_name(url), name)

    def test_a_url_with_no_path_gives_the_url(self):
        self.assertEqual(zen.utils.file_name('https://example.com'), 'https://example.com')


class TestTempPath(InFolder):
    def test_the_path_is_in_the_folder_zen_of_the_current_directory(self):
        path = zen.utils.temp_path('a.tif')
        self.assertEqual(os.path.dirname(os.path.realpath(path)), os.path.join(self.dir, '.zen'))
        self.assertTrue(os.path.isdir(os.path.join(self.dir, '.zen')))

    def test_the_path_ends_in_the_base_name(self):
        for name in ('a.tif', 'maps/b.tif', '../../c.tif', '/abs/d.tif'):
            with self.subTest(name=name):
                path = zen.utils.temp_path(name)
                self.assertTrue(path.endswith(os.path.basename(name)), path)
                self.assertEqual(
                    os.path.dirname(os.path.realpath(path)), os.path.join(self.dir, '.zen')
                )

    def test_each_call_gives_another_path(self):
        paths = {zen.utils.temp_path('a.tif') for _ in range(20)}
        self.assertEqual(len(paths), 20)

    def test_the_path_is_not_taken_by_a_file_of_the_same_name(self):
        first = zen.utils.temp_path('a.tif')
        self.write(os.path.relpath(first, self.dir))
        self.assertNotEqual(zen.utils.temp_path('a.tif'), first)

    def test_the_path_is_unique_also_between_processes(self):
        code = 'import zen.utils; print(zen.utils.temp_path("a.tif"))'
        root = os.path.dirname(os.path.dirname(os.path.abspath(zen.utils.__file__)))
        env = {**os.environ, 'PYTHONPATH': root}
        paths = {zen.utils.temp_path('a.tif')}
        for _ in range(2):
            run = subprocess.run(
                [sys.executable, '-c', code], capture_output=True, text=True, env=env, check=True
            )
            paths.add(run.stdout.strip())
        self.assertEqual(len(paths), 3)


class TestCanBeDone(unittest.TestCase):
    def test_a_request_is_not_done_when_it_was_not_sent_or_was_refused(self):
        errors = requests.exceptions
        cases = (
            (errors.ConnectionError('Connection aborted.'), True),
            (errors.ReadTimeout('Read timed out.'), True),
            (errors.ConnectTimeout('timed out'), False),
            (errors.ConnectionError('NewConnectionError: refused'), False),
            (errors.ConnectionError('NameResolutionError: unknown'), False),
            (errors.ProxyError('Unable to connect to proxy'), False),
            (errors.SSLError('[SSL: CERTIFICATE_VERIFY_FAILED]'), False),
            (errors.SSLError('[SSL: WRONG_VERSION_NUMBER]'), False),
            (InvenioRDMError(response(502)), True),
            (InvenioRDMError(response(504)), True),
            (InvenioRDMError(response(500)), False),
            (InvenioRDMError(response(403)), False),
            (ValueError('x'), False),
        )
        for error, done in cases:
            with self.subTest(error=repr(error)):
                self.assertEqual(zen.errors.can_be_done(error), done)


class TestLocalName(unittest.TestCase):
    def test_a_name_stays_under_the_current_folder(self):
        cases = {
            'a.tif': 'a.tif',
            'd/a.tif': os.path.join('d', 'a.tif'),
            './d//a.tif': os.path.join('d', 'a.tif'),
            '../a.tif': 'a.tif',
            'd/../../a.tif': 'a.tif',
            '/d/a.tif': 'a.tif',
            'map_10:00.csv': 'map_10:00.csv',
            '..': 'file',
            'd/..': 'file',
            '': 'file',
        }
        for name, path in cases.items():
            with self.subTest(name=name):
                self.assertEqual(zen.utils.local_name(name), path)

    def test_a_name_stays_under_the_current_folder_on_windows(self):
        cases = {
            '..\\..\\a.exe': 'a.exe',
            'C:a.exe': 'C%3Aa.exe',
            'a/C:e.exe': 'a\\C%3Ae.exe',
            'a/C:..': 'a\\C%3A..',
            'map_10:00.csv': 'map_10%3A00.csv',
            'map_10_00.csv': 'map_10_00.csv',
            'C:\\d\\a.exe': 'C%3A\\d\\a.exe',
            '\\\\host\\share\\a.exe': 'a.exe',
            'd/a.tif': 'd\\a.tif',
            'd\\a.tif': 'd\\a.tif',
        }
        for name, path in cases.items():
            with self.subTest(name=name), patch('zen.utils.os.path', ntpath):
                self.assertEqual(zen.utils.local_name(name), path)


class TestSaveChunks(InFolder):
    def test_it_writes_the_pieces_and_gives_dest(self):
        self.assertEqual(zen.utils.save_chunks([b'ab', b'cd'], 'out.bin'), 'out.bin')
        self.assertEqual(self.read('out.bin'), b'abcd')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_it_replaces_a_file_that_was_there(self):
        self.write('out.bin')
        zen.utils.save_chunks(iter([b'new']), 'out.bin')
        self.assertEqual(self.read('out.bin'), b'new')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_no_pieces_give_an_empty_file(self):
        zen.utils.save_chunks([], 'out.bin')
        self.assertEqual(self.read('out.bin'), b'')

    def test_the_pieces_go_to_a_temporary_file_beside_dest(self):
        self.write('out.bin')
        os.mkdir(os.path.join(self.dir, 'sub'))
        self.write('sub/out.bin')
        seen = []

        def pieces():
            yield b'one'
            seen.append((self.read('sub/out.bin'), self.listing('sub')))
            yield b'two'

        zen.utils.save_chunks(pieces(), 'sub/out.bin')
        self.assertEqual(seen[0][0], b'old')
        self.assertEqual(len(seen[0][1]), 2)
        self.assertEqual(self.listing(), ['out.bin', 'sub'])
        self.assertEqual(self.read('sub/out.bin'), b'onetwo')

    def broken(self):
        yield b'one'
        raise requests.exceptions.ConnectionError('cut')

    def test_a_failure_in_the_middle_keeps_the_file_that_was_there(self):
        self.write('out.bin')
        with self.assertRaises(requests.exceptions.ConnectionError):
            zen.utils.save_chunks(self.broken(), 'out.bin')
        self.assertEqual(self.read('out.bin'), b'old')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_a_failure_in_the_middle_leaves_no_file_when_there_was_none(self):
        with self.assertRaises(requests.exceptions.ConnectionError):
            zen.utils.save_chunks(self.broken(), 'out.bin')
        self.assertEqual(self.listing(), [])

    def test_a_failure_that_is_not_an_exception_of_the_pieces_also_cleans(self):
        def pieces():
            yield b'a'
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            zen.utils.save_chunks(pieces(), 'out.bin')
        self.assertEqual(self.listing(), [])

    def test_a_check_that_refuses_the_content_keeps_the_old_file(self):
        def refuse(path):
            with open(path, 'rb') as file:
                raise ValueError(file.read())

        with open('out.bin', 'wb') as file:
            file.write(b'good')
        with self.assertRaisesRegex(ValueError, 'new'):
            zen.utils.save_chunks([b'ne', b'w'], 'out.bin', refuse)
        self.assertEqual(self.listing(), ['out.bin'])
        with open('out.bin', 'rb') as file:
            self.assertEqual(file.read(), b'good')

    def test_a_target_that_is_not_a_regular_file_is_written_and_not_replaced(self):
        os.mkfifo('pipe')
        reader = os.open('pipe', os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        zen.utils.save_chunks([b'a', b'b'], 'pipe')
        self.assertEqual(os.read(reader, 10), b'ab')
        self.assertEqual(self.listing(), ['pipe'])

    def test_a_long_name_that_is_not_ascii_is_saved(self):
        name = '地' * 80 + '.tif'
        zen.utils.save_chunks([b'a'], name)
        self.assertEqual(self.listing(), [name])
        path = zen.utils.temp_path(name)
        self.assertTrue(path.endswith('.tif'))

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'it needs a folder that refuses files')
    def test_a_file_in_a_folder_that_takes_no_new_file_is_written(self):
        os.mkdir('closed')
        for name in ('closed/a.bin', 'closed/b.bin'):
            with open(name, 'wb') as file:
                file.write(b'old')
        os.chmod('closed', 0o555)
        self.addCleanup(os.chmod, 'closed', 0o755)
        zen.utils.save_chunks([b'n', b'ew'], 'closed/a.bin')
        with self.assertRaises(requests.exceptions.ConnectionError):
            zen.utils.save_chunks(self.broken(), 'closed/b.bin')
        with self.assertRaises(PermissionError):
            zen.utils.save_chunks([b'a'], 'closed/c.bin')
        contents = []
        for name in ('closed/a.bin', 'closed/b.bin'):
            with open(name, 'rb') as file:
                contents.append(file.read())
        self.assertEqual(contents, [b'new', b'old'])
        self.assertEqual(sorted(os.listdir('closed')), ['a.bin', 'b.bin'])

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'it needs a file that refuses writes')
    def test_a_protected_file_is_refused_before_anything_is_read(self):
        with open('out.bin', 'wb') as file:
            file.write(b'old')
        os.chmod('out.bin', 0o444)
        pieces = iter([b'new'])
        with self.assertRaisesRegex(PermissionError, 'out.bin'):
            zen.utils.save_chunks(pieces, 'out.bin')
        self.assertEqual(next(pieces), b'new')
        with open('out.bin', 'rb') as file:
            self.assertEqual(file.read(), b'old')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_a_file_in_a_read_only_file_system_is_written(self):
        with open('out.bin', 'wb') as file:
            file.write(b'old')
        with patch('zen.utils._new_file', side_effect=OSError('read-only file system')):
            zen.utils.save_chunks([b'new'], 'out.bin')
            with self.assertRaisesRegex(OSError, 'read-only'):
                zen.utils.save_chunks([b'new'], 'other.bin')
        with open('out.bin', 'rb') as file:
            self.assertEqual(file.read(), b'new')

    def test_a_file_that_cannot_be_replaced_is_written_in_place(self):
        with open('out.bin', 'wb') as file:
            file.write(b'old')
        with patch('zen.utils.os.replace', side_effect=OSError('busy')):
            zen.utils.save_chunks([b'new'], 'out.bin')
            with self.assertRaisesRegex(OSError, 'busy'):
                zen.utils.save_chunks([b'new'], 'other.bin')
        with open('out.bin', 'rb') as file:
            self.assertEqual(file.read(), b'new')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_it_does_not_create_a_folder(self):
        with self.assertRaises(OSError):
            zen.utils.save_chunks([b'a'], 'missing/out.bin')
        self.assertEqual(self.listing(), [])


class TestDownload(InFolder):
    def serve(self, routes):
        server = LocalServer(routes)
        self.addCleanup(server.close)
        return server

    def routes(self):
        return {
            '/ok': {'headers': {'Content-Length': '7'}, 'body': b'content'},
            '/cut': {'headers': {'Content-Length': '100'}, 'body': b'x' * 40},
            '/gone': {'status': 404},
        }

    def test_a_download_is_saved(self):
        server = self.serve(self.routes())
        self.assertEqual(zen.utils.download_file(server.url + '/ok', 'out.bin'), 'out.bin')
        self.assertEqual(self.read('out.bin'), b'content')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_an_interrupted_download_raises_and_leaves_no_file(self):
        server = self.serve(self.routes())
        with self.assertRaises(zen.http.connection_errors):
            zen.utils.download_file(server.url + '/cut', 'out.bin')
        self.assertEqual(self.listing(), [])

    def test_an_interrupted_download_keeps_the_good_copy(self):
        self.write('out.bin', b'good copy')
        server = self.serve(self.routes())
        with self.assertRaises(zen.http.connection_errors):
            zen.utils.download_file(server.url + '/cut', 'out.bin')
        self.assertEqual(self.read('out.bin'), b'good copy')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_a_refused_download_keeps_the_good_copy(self):
        self.write('out.bin', b'good copy')
        server = self.serve(self.routes())
        with self.assertRaises(requests.HTTPError):
            zen.utils.download_file(server.url + '/gone', 'out.bin')
        self.assertEqual(self.read('out.bin'), b'good copy')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_a_file_that_was_there_is_replaced_by_a_good_download(self):
        self.write('out.bin', b'old')
        server = self.serve(self.routes())
        zen.utils.download_file(server.url + '/ok', 'out.bin')
        self.assertEqual(self.read('out.bin'), b'content')
        self.assertEqual(self.listing(), ['out.bin'])

    def test_the_checksum_of_a_url_is_not_of_a_cut_content(self):
        server = self.serve(self.routes())
        with self.assertRaises(zen.http.connection_errors):
            zen.utils.checksum(server.url + '/cut')


class TestJsonFiles(InFolder):
    def test_a_value_that_json_does_not_take_leaves_the_file_before(self):
        zen.utils.save_json({'a': 1}, 'data.json')
        with self.assertRaises(TypeError):
            zen.utils.save_json({'a': object()}, 'data.json')
        self.assertEqual(zen.utils.load_json('data.json'), {'a': 1})
        self.assertEqual(self.listing(), ['data.json'])

    def test_a_value_that_json_does_not_take_makes_no_file(self):
        with self.assertRaises(TypeError):
            zen.utils.save_json({'a': object()}, 'data.json')
        self.assertEqual(self.listing(), [])

    def test_a_failure_after_part_of_the_data_leaves_the_file_before(self):
        zen.utils.save_json({'a': 1}, 'data.json')
        with self.assertRaises(TypeError):
            zen.utils.save_json({'a': list(range(5000)), 'b': object()}, 'data.json')
        self.assertEqual(zen.utils.load_json('data.json'), {'a': 1})
        self.assertEqual(self.listing(), ['data.json'])

    def test_it_creates_all_the_missing_folders(self):
        zen.utils.save_json([1, 2], os.path.join('a', 'b', 'c', 'data.json'))
        self.assertEqual(zen.utils.load_json(os.path.join('a', 'b', 'c', 'data.json')), [1, 2])

    def test_a_name_with_no_folder_and_an_existing_folder_work(self):
        zen.utils.save_json({'a': 1}, 'data.json')
        os.mkdir('sub')
        zen.utils.save_json({'b': 2}, os.path.join('sub', 'data.json'))
        self.assertEqual(zen.utils.load_json(os.path.join('sub', 'data.json')), {'b': 2})

    def test_the_file_is_utf8_and_goes_back(self):
        zen.utils.save_json({'t': 'ação'}, 'data.json')
        self.assertEqual(json.loads(self.read('data.json').decode('utf-8')), {'t': 'ação'})
        self.assertEqual(zen.utils.load_json('data.json'), {'t': 'ação'})

    def test_a_bom_is_accepted_on_read(self):
        self.write('bom.json', b'\xef\xbb\xbf{"t": "a\xc3\xa7\xc3\xa3o"}')
        self.assertEqual(zen.utils.load_json('bom.json'), {'t': 'ação'})

    def test_a_file_in_utf8_is_read_also_when_the_locale_is_not(self):
        self.write('utf8.json', '{"t": "ação"}'.encode())
        root = os.path.dirname(os.path.dirname(os.path.abspath(zen.utils.__file__)))
        code = (
            'import zen.utils; print(zen.utils.load_json("utf8.json")["t"] == "a\\u00e7\\u00e3o")'
        )
        env = {**os.environ, 'PYTHONPATH': root, 'LC_ALL': 'C', 'LANG': 'C'}
        env.update(PYTHONUTF8='0', PYTHONCOERCECLOCALE='0')
        run = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env)
        self.assertEqual(run.stdout.strip(), 'True', run.stderr[-500:])


class TestDateSeq(unittest.TestCase):
    def days(self, start, end, feb29):
        return zen.utils.date_seq(start, end, relativedelta(days=1), feb29=feb29)

    def test_by_day_without_feb29_gives_28_february_once(self):
        self.assertEqual(
            self.days('20240226', '20240302', False),
            ['20240226', '20240227', '20240228', '20240301', '20240302'],
        )

    def test_by_day_with_feb29_keeps_it(self):
        self.assertEqual(
            self.days('20240227', '20240301', True),
            ['20240227', '20240228', '20240229', '20240301'],
        )

    def test_by_day_through_two_leap_years_gives_no_repeat(self):
        dates = self.days('20240101', '20281231', False)
        self.assertEqual(len(dates), len(set(dates)))
        self.assertNotIn('20240229', dates)
        self.assertNotIn('20280229', dates)
        self.assertEqual(len(dates), 5 * 365)

    def test_by_month_and_by_year_move_29_february_to_the_28th_as_before(self):
        months = zen.utils.date_seq('20240131', '20240331', relativedelta(months=1), feb29=False)
        self.assertEqual(months, ['20240131', '20240228', '20240331'])
        years = zen.utils.date_seq('20240229', '20260301', relativedelta(years=1), feb29=False)
        self.assertEqual(years, ['20240228', '20250228', '20260228'])


if __name__ == '__main__':
    unittest.main()
